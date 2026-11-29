"""The Command Center's own update, in the program and in the page.

    python3 tests/test_program_update.py

The program reads what the update site names from a stand-in of each
test's own, and its updater is never started here: each test that presses
Update now stands in for the updater and for the program's end, and keeps
what the program handed over. tests/test_updater.py runs the updater
itself. The page's own script runs in tests/page_render.js. Every
sentence a person reads on the way is one of the words held in
tests/program-update-words.json.
"""
from __future__ import annotations
import asyncio, json, os, pathlib, re, subprocess, sys, tempfile, time, traceback
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import hub                                                           # noqa: E402
from test_hub import HUB_HTML, PAGE_ROUTES, ROOT, Req, attach, make_program, render_page   # noqa: E402
from tests_support import FakeDev, device_info                      # noqa: E402

#: The sentences, as tests/program-update-words.json holds them, byte
#: for byte, and SAY, the page's table, which is them without the file's
#: note.
WORDS = json.loads((ROOT / "tests" / "program-update-words.json").read_text())
SAY = {k: v for k, v in WORDS.items() if k != "about"}
#: The device update's sentences, one of which the program says of a
#: device taking an update.
UPDATE_WORDS = json.loads((ROOT / "tests" / "update-words.json").read_text())
FEEDBACK_WORDS = json.loads((ROOT / "tests" / "feedback-words.json").read_text())
MINE, NEWER = "1.4.5", "1.4.6"


def fill(text: str, **values) -> str:
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def site(**files):
    """A stand-in for the update site's fetch, answering each path given
    with its bytes, a path given as an exception by raising it, and any
    other as the site answers a file it does not have. The paths asked for
    are kept in `asked`."""
    asked = []

    async def fetch(url, timeout=None):
        path = url[len(hub.UPDATE_SOURCE.rstrip("/")) + 1:]
        asked.append(path)
        got = files.get(path)
        if isinstance(got, Exception):
            raise got
        if got is None:
            raise hub.SiteError("site.status", status=404)
        return got
    fetch.asked = asked
    return fetch


def latest(program=NEWER, library=NEWER) -> bytes:
    return json.dumps({"program": program, "library": library}).encode()


class Program:
    """The program the routes answer from, with the update site and the
    updater stood in for: the updater started is kept in `started`, the
    program's end in `ended`, and nothing is started or ended for real."""

    def __init__(self, **files):
        self.files = files
        self.started, self.ended = [], []

    def __enter__(self):
        self.saved = dict(hub=hub.hub, fetch=hub.fetch_image, start=hub.start_updater, end=hub.end_program)
        hub.hub = self.h = make_program()
        hub.fetch_image = self.fetch = site(**self.files)

        def start_updater(request):
            self.started.append(request)
            return SimpleNamespace(request=request)
        hub.start_updater = start_updater
        hub.end_program = lambda: self.ended.append(True)
        return self

    def __exit__(self, *exc):
        hub.hub, hub.fetch_image = self.saved["hub"], self.saved["fetch"]
        hub.start_updater, hub.end_program = self.saved["start"], self.saved["end"]


def run(coro):
    return asyncio.run(coro)


def refusal(coro) -> tuple:
    """The status and the words a route refused with, or None."""
    try:
        run(coro)
    except hub.web.HTTPException as e:
        return e.status, e.text
    return None


async def press_now():
    """Update now, as the page presses it, and the hand-over it starts."""
    answer = await hub.api_program_update(Req())
    if hub.hub._handing_over is not None:
        await hub.hub._handing_over
    return json.loads(answer.body)


# ------------------------------------------------------------------ the words

def test_every_sentence_is_the_file_s_word_for_word():
    """The words held in tests/program-update-words.json have these keys,
    the page's table is the file's sentences, and the program's are among
    them. The program's own refusal while a device takes an update is the
    device update's."""
    assert set(WORDS) == {"about", "available", "now", "later", "held.run", "under.way", "step", "done", "failed",
                          "reasons"}, sorted(WORDS)
    assert set(WORDS["reasons"]) == {"fetch", "library", "files", "start", "changed", "folder"}
    block = re.search(r"\nconst PROGRAM_SAY=(\{.*\});\n", HUB_HTML)
    assert block, "the page has no PROGRAM_SAY"
    assert json.loads(block.group(1)) == SAY
    assert hub.PROGRAM_SAY == {"held.run": WORDS["held.run"], "under.way": WORDS["under.way"]}
    assert set(hub.UPDATER.REASONS) == set(WORDS["reasons"])
    assert hub.UPDATE_SAY["holds"]["other"] == UPDATE_WORDS["holds"]["other"]


def said(text: str) -> bool:
    """Whether a sentence the page shows is one the word files hold, its
    placeholders filled with a version, a reason, or a device's name."""
    version, reason = r"\d+\.\d+\.\d+", "|".join(map(re.escape, WORDS["reasons"].values()))
    sentences = [v for k, v in SAY.items() if isinstance(v, str)]
    for s in sentences + [UPDATE_WORDS["holds"]["other"], FEEDBACK_WORDS["error.button"]]:
        pattern = re.escape(s).replace(r"\{new\}", version).replace(r"\{mine\}", version) \
            .replace(r"\{reason\}", f"(?:{reason})").replace(r"\{name\}", ".+")
        if re.fullmatch(pattern, text):
            return True
    return False


def shown_texts(out) -> set:
    """Every title, body, button and link the scenario's notices showed."""
    seen = set()
    for step in [out["start"], *out["steps"]]:
        for n in step["notices"]:
            seen |= {t for t in (n["title"], n["body"]) if t}
            seen |= {c["text"] for c in n["controls"]}
    return seen


# --------------------------------------------------------------- the program

def test_this_program_s_version_is_the_page_s():
    """One constant in the program, the same as the page's."""
    assert hub.COMMAND_CENTER_VERSION == MINE
    assert HUB_HTML.count(f"const COMMAND_CENTER_VERSION='{hub.COMMAND_CENTER_VERSION}';") == 1


def test_the_site_s_list_is_read_as_three_numbers_for_the_program_and_its_library():
    """The site's list counts with a program and a library each of three
    numbers. Anything else is not a version, and nothing is offered."""
    assert hub.read_program_latest(latest()) == {"program": NEWER, "library": NEWER}
    assert hub.read_program_latest(b"\xef\xbb\xbf" + latest("1.4.10", "1.4.9")) == {"program": "1.4.10", "library": "1.4.9"}
    for bad in (b"", b"not json", b'{"program": "1.4.6"}', b'{"library": "1.4.6"}', b'[]', b'{"program": NaN}',
                latest("1.4"), latest("v1.4.6"), latest("1.4.6-beta"), latest("1.4.6 "), latest(library="1.5"),
                json.dumps({"program": 146, "library": "1.4.6"}).encode(), latest("１.4.6")):
        assert hub.read_program_latest(bad) is None, bad


def test_a_newer_program_is_offered_and_nothing_else_is():
    """Only a program newer by its three numbers is offered: never an older
    or equal one, one that is not three numbers, or any when the site
    cannot be read or reached, which is not said. A look that cannot read
    the site takes back an offer an earlier look made."""
    cases = [(latest(), NEWER), (latest("1.4.10"), "1.4.10"), (latest("2.0.0"), "2.0.0"), (latest(MINE), None),
             (latest("1.4.4"), None), (latest("1.3.9"), None), (latest("1.4"), None), (b"{", None),
             (hub.SiteError("site.unreachable"), None), (hub.SiteError("site.timeout", seconds=60), None), (None, None)]
    for answer, offered in cases:
        files = {} if answer is None else {hub.PROGRAM_LATEST: answer}
        with Program(**files) as p:
            run(p.h.check_program())
            assert p.fetch.asked == ["commandcenter/latest.json"]
            status = p.h.emitted[-1]
            assert status["type"] == "status" and status["program"] == dict(
                version=MINE, offer=offered, updating=None, result=None), (answer, status["program"])
            assert [m for m in p.h.emitted if m.get("type") in ("note", "error")] == []
    with Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        run(p.h.check_program())
        assert p.h.status()["program"]["offer"] == NEWER
        hub.fetch_image = site(**{hub.PROGRAM_LATEST: hub.SiteError("site.unreachable")})
        run(p.h.check_program())
        assert p.h.status()["program"]["offer"] is None


def test_the_program_looks_when_it_starts_and_when_a_page_opens_onto_it_after_six_hours():
    """It looks once it serves its page, and a page opened onto it has it
    look again only when its last look is more than six hours old."""
    with Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        async def opened():
            p.h.look_if_due()
            if p.h._looking is not None:
                await p.h._looking
            p.h._looking = None
        run(opened())
        assert p.fetch.asked == ["commandcenter/latest.json"] and p.h.program_offer() is not None
        run(opened())
        assert len(p.fetch.asked) == 1, "a page opened within six hours had it look again"
        p.h.program_looked = time.monotonic() - hub.PROGRAM_LOOK_S + 60
        run(opened())
        assert len(p.fetch.asked) == 1
        p.h.program_looked = time.monotonic() - hub.PROGRAM_LOOK_S - 1
        run(opened())
        assert len(p.fetch.asked) == 2
    assert hub.PROGRAM_LOOK_S == 6 * 3600
    import inspect
    assert "hub.look_if_due()" in inspect.getsource(hub.ws_handler)


def test_the_program_reads_its_note_as_it_starts_and_looks_once_it_serves():
    """The program reads the note an update left as it starts, and the
    status tells the page what it says. Once the page is served, the note
    is deleted, and the program looks at the site."""
    with tempfile.TemporaryDirectory(prefix="cc_note_") as tmp, Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        tmp = pathlib.Path(tmp)
        saved = hub.PROGRAM_NOTE, hub.serve_page, hub.main, hub.HERE
        hub.PROGRAM_NOTE = tmp / "note.json"
        # The program's folder here is one of the test's own, holding what
        # the program's routes serve from.
        hub.HERE = tmp / "commandcenter"
        (hub.HERE / "web" / "vendor").mkdir(parents=True)
        try:
            hub.PROGRAM_NOTE.write_text(json.dumps(dict(folder=str(hub.HERE), result="failed", reason="start")))
            seen = []

            async def main(note):
                seen.append(note)
            hub.main = main
            hub.start([])
            assert seen and seen[0]["reason"] == "start" and p.h.program_result == {"result": "failed", "reason": "start"}
            assert p.h.status()["program"] == dict(version=MINE, offer=None, updating=None,
                                                   result={"result": "failed", "reason": "start"})
            assert hub.PROGRAM_NOTE.exists(), "the note went before the page was served"

            served = []

            async def serve_page(runner, port=hub.PAGE_PORT):
                served.append((hub.PROGRAM_NOTE.exists(), list(p.fetch.asked)))
            hub.serve_page = serve_page

            async def started():
                task = asyncio.create_task(saved[2](seen[0]))
                while not p.h.emitted:
                    await asyncio.sleep(0.01)
                await p.h._looking
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            run(started())
            assert served == [(True, [])], served
            assert not hub.PROGRAM_NOTE.exists()
            assert p.fetch.asked == ["commandcenter/latest.json"] and p.h.status()["program"]["offer"] == NEWER
        finally:
            hub.PROGRAM_NOTE, hub.serve_page, hub.main, hub.HERE = saved


def test_a_note_counts_only_for_its_own_folder_and_removes_nothing_else():
    """A note for another folder, of another result, a reason that is not
    one of the update's, or one that cannot be read, tells the page nothing
    and is left alone. A note that counts is deleted once the program
    serves, and nothing it names is removed: update.py removes its own
    backup folder."""
    with tempfile.TemporaryDirectory(prefix="cc_note_") as tmp:
        tmp = pathlib.Path(tmp)
        saved = hub.PROGRAM_NOTE
        hub.PROGRAM_NOTE = tmp / "note.json"
        folder = tmp / "commandcenter"
        folder.mkdir()
        try:
            for note in (dict(folder=str(tmp / "other"), result="done"), dict(folder=str(folder), result="maybe"),
                         dict(folder=str(folder), result="failed", reason="weather"), [str(folder)], "x"):
                hub.PROGRAM_NOTE.write_text(json.dumps(note))
                assert hub.read_program_note(folder) is None, note
                hub.program_started(hub.read_program_note(folder), folder)
                assert hub.PROGRAM_NOTE.exists(), note
            hub.PROGRAM_NOTE.write_bytes(b"\xff")
            assert hub.read_program_note(folder) is None
            for name in ("commandcenter.update-backup-x", "elsewhere"):
                kept = tmp / name
                kept.mkdir()
                note = dict(folder=str(folder), result="done", backup=str(kept))
                hub.PROGRAM_NOTE.write_text(json.dumps(note))
                hub.program_started(hub.read_program_note(folder), folder)
                assert kept.exists() and not hub.PROGRAM_NOTE.exists(), name
            assert hub.note_result(dict(result="done", reason="x")) == {"result": "done"}
            assert hub.note_result(dict(result="failed", reason="files")) == {"result": "failed", "reason": "files"}
        finally:
            hub.PROGRAM_NOTE = saved


#: A process that marks a folder as being updated, as update.py does, says
#: so, and holds the mark until its input closes, or until it is killed.
HOLDER = ("import pathlib, sys\n"
          "sys.path.insert(0, sys.argv[1])\n"
          "import update\n"
          "folder = pathlib.Path(sys.argv[1])\n"
          "held = update.mark(folder)\n"
          "print('held', flush=True)\n"
          "sys.stdin.read()\n"
          "update.unmark(folder, held)\n")


#: A stand-in for hub.py, for the launcher's tests: it answers the status
#: at the port the launcher is told to use, as the program answers it.
SERVER = ("import http.server, json, os\n"
          "class Answer(http.server.BaseHTTPRequestHandler):\n"
          "    def do_GET(self):\n"
          "        body = json.dumps({'running': None}).encode()\n"
          "        self.send_response(200)\n"
          "        self.send_header('Content-Length', str(len(body)))\n"
          "        self.end_headers()\n"
          "        self.wfile.write(body)\n"
          "    def log_message(self, *a):\n"
          "        pass\n"
          "http.server.HTTPServer(('127.0.0.1', int(os.environ['COMMAND_CENTER_PORT'])), Answer).serve_forever()\n")
#: A stand-in for a browser, a dialog and a desktop notice: it keeps what it
#: was asked, and shows nothing.
SEEN = '#!/bin/sh\necho "$(basename "$0") $*" >> "$CC_SEEN"\n'


class Marked:
    """A folder of the test's own holding the program's hub.py, update.py
    and context.py, or, for the launcher, hub.sh with a stand-in for hub.py,
    and a process of the test's own that marks it as being updated, as
    update.py does."""

    def __init__(self, launcher: bool = False):
        self.launcher = launcher

    def __enter__(self):
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix="cc_marked_")).resolve()
        for name in ("hub.sh", "update.py") if self.launcher else ("hub.py", "update.py", "context.py"):
            (self.folder / name).write_bytes((ROOT / name).read_bytes())
        if self.launcher:
            (self.folder / "hub.py").write_text(SERVER)
        self.holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.folder)], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE)
        assert self.holder.stdout.readline().strip() == b"held"
        assert hub.UPDATER.marked(self.folder)
        self.servers = []
        return self

    def program(self):
        """The program in the folder, started as a person starts it, asked
        only for its help, so it serves nothing."""
        return subprocess.Popen([sys.executable, str(self.folder / "hub.py"), "--help"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.folder)

    def died(self):
        """The updater holding the mark ends without taking it away."""
        self.holder.kill()
        self.holder.wait()
        assert (self.folder / hub.UPDATER.MARK).exists() and not hub.UPDATER.marked(self.folder)

    def icon(self):
        """The launcher in the folder, as the desktop icon runs it, its
        stand-in program on a port of the test's own, its log and process
        id file in the folder, and a browser, dialogs and notices that only
        keep what they are asked. It gives back the launcher's process."""
        import shutil
        self.port = free_port()
        bin_ = self.folder / "bin"
        bin_.mkdir()
        for name in ("google-chrome", "zenity", "notify-send", "xdg-open"):
            (bin_ / name).write_text(SEEN)
            (bin_ / name).chmod(0o755)
        self.seen = self.folder / "seen"
        self.env = dict(os.environ, PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}", COMMAND_CENTER_PORT=str(self.port),
                        COMMAND_CENTER_PYTHON=sys.executable, XDG_CACHE_HOME=str(self.folder / "cache"),
                        XDG_RUNTIME_DIR=str(self.folder / "run"), CC_SEEN=str(self.seen))
        (self.folder / "run").mkdir()
        return subprocess.Popen([shutil.which("bash"), str(self.folder / "hub.sh")], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env)

    def log(self) -> str:
        path = self.folder / "cache" / "command-center.log"
        return path.read_text() if path.exists() else ""

    def windows(self) -> list:
        """What the stand-in browser was asked, once it has been: the
        launcher starts it in the background and ends."""
        end = time.monotonic() + 30
        while not (self.seen.exists() and self.seen.read_text().endswith("\n")):
            assert time.monotonic() < end, "no window was opened: " + self.log()
            time.sleep(0.05)
        return self.seen.read_text().splitlines()

    def serve(self):
        """The stand-in program, started as the updater starts the program."""
        self.servers.append(subprocess.Popen([sys.executable, str(self.folder / "hub.py")], env=self.env,
                                             stdin=subprocess.DEVNULL))

    def __exit__(self, *exc):
        if self.holder.poll() is None:
            self.holder.kill()
        self.holder.wait()
        for stream in (self.holder.stdin, self.holder.stdout):
            stream.close()
        pidfile = self.folder / "run" / "command-center.pid"
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), 9)
            except (OSError, ValueError):
                pass
        for server in self.servers:
            server.kill()
            server.wait()
        import shutil
        shutil.rmtree(self.folder, ignore_errors=True)


def free_port() -> int:
    """A port the system has free now, which is never 8080, 8787 or 8788."""
    import socket
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in (8080, 8787, 8788):
            return port


def test_a_program_started_while_its_folder_is_updated_says_so_and_ends():
    """The program, started on a folder marked as being updated, says the
    update is under way, in the words of tests/program-update-words.json,
    and ends at once with a status that is not zero, before it imports the
    library or reads a file of its own. The mark stays the updater's."""
    with Marked() as m:
        began = time.monotonic()
        program = m.program()
        out, err = program.communicate(timeout=60)
        assert program.returncode != 0 and out == b"", (program.returncode, out)
        assert err.decode() == WORDS["under.way"] + "\n", err
        assert time.monotonic() - began < 10 and hub.UPDATER.marked(m.folder)
    source = (ROOT / "hub.py").read_text()
    assert source.index("UPDATER.under_way(") < source.index("import numpy") < source.index("import context")
    assert hub.UNDER_WAY == WORDS["under.way"]


def test_a_mark_left_by_an_updater_that_died_is_removed_and_the_program_starts():
    """A mark whose updater is no longer running counts as gone: the program
    that finds it removes it and starts as usual."""
    with Marked() as m:
        m.died()
        program = m.program()
        out, err = program.communicate(timeout=60)
        assert program.returncode == 0 and out.startswith(b"usage: hub.py"), (out, err)
        assert not (m.folder / hub.UPDATER.MARK).exists()


def test_the_icon_starts_no_program_during_an_update_and_opens_a_window_onto_the_one_it_starts():
    """The desktop icon, pressed while the folder is marked, starts no
    program, and waits for the one the updater starts. Once that one
    answers, it opens its window onto it, as onto a program already
    running, with no dialog."""
    with Marked(launcher=True) as m:
        icon = m.icon()
        time.sleep(3)
        assert icon.poll() is None, "the icon did not wait for the update: " + m.log()
        assert "started pid" not in m.log() and not (m.folder / "run" / "command-center.pid").exists()
        assert WORDS["under.way"] in m.log(), m.log()
        m.holder.stdin.close()
        m.holder.wait()
        m.serve()
        assert icon.wait(timeout=60) == 0, m.log()
        assert "started pid" not in m.log(), m.log()
        assert m.windows() == [
            f"google-chrome --app=http://127.0.0.1:{m.port} --class=command-center --name=command-center"], m.log()
    launcher = (ROOT / "hub.sh").read_text()
    assert f'UNDER_WAY="{WORDS["under.way"]}"' in launcher
    assert f'MARK="$HERE/{hub.UPDATER.MARK}"' in launcher and "UPDATE_WAIT_S=300" in launcher
    assert 'fail "The server did not come up on $URL within $UPDATE_WAIT_S s."' in launcher
    assert "for _ in $(seq 1 75); do" in launcher and 'fail "The server did not come up on $URL within 15 s."' in launcher


def test_the_icon_starts_the_program_where_no_running_updater_holds_the_mark():
    """A mark left by an updater that died holds the icon back no more than
    the program: it starts the program as usual and opens its window."""
    with Marked(launcher=True) as m:
        m.died()
        icon = m.icon()
        assert icon.wait(timeout=60) == 0, m.log()
        assert "started pid" in m.log() and WORDS["under.way"] not in m.log(), m.log()
        assert m.windows() == [
            f"google-chrome --app=http://127.0.0.1:{m.port} --class=command-center --name=command-center"], m.log()


#: What the program says when it stops as it starts, for the launcher's
#: tests: a stand-in for a program that cannot serve.
STOPS = "import sys\nprint('the stand-in program stopped as it started')\nsys.exit(1)\n"


class Icon:
    """A folder of the test's own holding the launcher and the program's own
    hub.py, which the launcher reads its rule of the library from, and
    stand-in interpreters the launcher may find, each the real one finding
    a stand-in intomind library of its own first. Asked to run hub.py, a
    stand-in keeps its name in the folder's `started` and runs a stand-in
    for the program in its place, so nothing here serves on the program's
    own port. The launcher runs as the desktop icon runs it, its log and
    process id file in the folder, and a browser, dialogs and notices that
    only keep what they are asked, with or without a dialog to show."""

    def __enter__(self):
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix="cc_icon_")).resolve()
        for name in ("hub.sh", "hub.py"):
            (self.folder / name).write_bytes((ROOT / name).read_bytes())
        (self.folder / "serves.py").write_text(SERVER)
        (self.folder / "stops.py").write_text(STOPS)
        self.bin = self.folder / "bin"
        self.home = self.folder / "home"
        self.dialogs = self.folder / "dialogs"
        for d in (self.bin, self.dialogs, self.home, self.folder / "run"):
            d.mkdir()
        for name, where in (("google-chrome", self.bin), ("zenity", self.dialogs), ("notify-send", self.bin),
                            ("xdg-open", self.bin)):
            (where / name).write_text(SEEN)
            (where / name).chmod(0o755)
        # Every tool the system has but a dialog, for an icon that can only
        # show a notification.
        self.tools = self.folder / "tools"
        self.tools.mkdir()
        for p in pathlib.Path("/usr/bin").iterdir():
            if p.name != "zenity" and not (self.tools / p.name).exists():
                (self.tools / p.name).symlink_to(p)
        self.seen = self.folder / "seen"
        self.port = free_port()
        self.env = {k: v for k, v in os.environ.items() if k not in ("CONDA_PREFIX", "PYTHONPATH")}
        self.env.update(HOME=str(self.home), COMMAND_CENTER_PORT=str(self.port),
                        XDG_CACHE_HOME=str(self.folder / "cache"), XDG_RUNTIME_DIR=str(self.folder / "run"),
                        CC_SEEN=str(self.seen))
        return self

    def interpreter(self, where: str, version, *, program: str = "serves.py", bare: bool = False) -> str:
        """A stand-in interpreter at `where` in the folder, whose intomind
        library states `version`, or no version where it is None. Asked to
        run hub.py, it runs `program` in its place. A `bare` one finds no
        module the system installed, so it has no aiohttp, bleak or numpy.
        Each finds what this one finds, whatever the launcher's home."""
        import site
        path = self.folder / where
        path.parent.mkdir(parents=True, exist_ok=True)
        library = self.folder / f"library-{where.replace('/', '-')}" / "intomind"
        library.mkdir(parents=True)
        (library / "__init__.py").write_text("" if version is None else f'__version__ = "{version}"\n')
        path.write_text(f'#!/bin/sh\n'
                        f'if [ "$1" = "{self.folder}/hub.py" ]; then\n'
                        f'  echo "{path}" >> "{self.folder}/started"\n'
                        f'  exec "{sys.executable}" "{self.folder / program}"\n'
                        f'fi\n'
                        f'PYTHONUSERBASE="{site.getuserbase()}" PYTHONPATH="{library.parent}" '
                        f'exec "{sys.executable}"{" -S" if bare else ""} "$@"\n')
        path.chmod(0o755)
        return str(path)

    def icon(self, *, dialog: bool = True, **env) -> int:
        """The launcher, as the desktop icon runs it, to its end: what it
        ended with. Without `dialog`, the system has no dialog to show and
        only notifications."""
        import shutil
        path = os.pathsep.join([str(self.bin), str(self.dialogs), os.environ["PATH"]] if dialog
                               else [str(self.bin), str(self.tools)])
        r = subprocess.run([shutil.which("bash"), str(self.folder / "hub.sh")], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**self.env, "PATH": path, **env},
                           timeout=60)
        return r.returncode

    def started(self) -> list:
        path = self.folder / "started"
        return path.read_text().splitlines() if path.exists() else []

    def shown(self) -> str:
        """What the dialogs, notices and browser were asked, once each
        stand-in has written it."""
        end = time.monotonic() + 30
        while not (self.seen.exists() and self.seen.read_text().endswith("\n")):
            assert time.monotonic() < end, "nothing was shown: " + self.log()
            time.sleep(0.05)
        return self.seen.read_text()

    def log(self) -> str:
        path = self.folder / "cache" / "command-center.log"
        return path.read_text() if path.exists() else ""

    def __exit__(self, *exc):
        import shutil
        pidfile = self.folder / "run" / "command-center.pid"
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), 9)
            except (OSError, ValueError):
                pass
        shutil.rmtree(self.folder, ignore_errors=True)


#: The rule's library, and one older.
OLDER = "1.4.3"


def test_the_icon_starts_the_program_on_the_first_python_whose_library_is_new_enough():
    """The launcher takes the first interpreter that has every module the
    program needs and an intomind library the program does not refuse, by
    the program's own rule, read from its hub.py: an interpreter whose
    library is older is passed over for a later one whose library is new
    enough, the program starts on that one, and its window opens, with no
    dialog."""
    assert hub.library_too_old(OLDER) is not None and hub.library_too_old(hub.LIBRARY_NEEDED) is None
    with Icon() as i:
        old = i.interpreter("old/python3", OLDER, program="stops.py")
        new = i.interpreter("bin/python3", hub.LIBRARY_NEEDED)
        assert i.icon(COMMAND_CENTER_PYTHON=old) == 0, i.log()
        assert f"    interpreter: {new}\n" in i.log(), i.log()
        assert i.started() == [new], i.started()
        assert i.shown() == (f"google-chrome --app=http://127.0.0.1:{i.port} --class=command-center "
                             "--name=command-center\n"), i.shown()


def test_an_icon_whose_pythons_have_only_older_libraries_says_so_in_the_program_s_words():
    """Where interpreters have every module the program needs and none has
    a library new enough, the launcher starts nothing and says so: the
    program's own sentence of the first such library, what each interpreter
    tried has or lacks, and how to choose one, in the dialog and, where no
    dialog can be shown, in a notification naming the log, alike."""
    needed = hub.LIBRARY_NEEDED
    with Icon() as i:
        old = i.interpreter("old/python3", OLDER, program="stops.py")
        bare = i.interpreter("conda/bin/python3", needed, bare=True)
        unstated = i.interpreter("bin/python3", None, program="stops.py")
        older = i.interpreter("home/.venv/bin/python3", "1.4.2", program="stops.py")
        tried = [f"  {old} — intomind {OLDER}", f"  {bare} — missing: aiohttp bleak numpy",
                 f"  {unstated} — an intomind library that states no version", f"  {older} — intomind 1.4.2"]
        said = "\n".join([hub.library_too_old(OLDER), "Tried:", *tried, "",
                          f"Install the intomind library {needed} or later, or set COMMAND_CENTER_PYTHON to an "
                          "interpreter that has it."])
        log = i.folder / "cache" / "command-center.log"

        def plain(text):
            # The system's own interpreter, which the launcher always tries
            # last, is this machine's and not the test's.
            return "\n".join(l for l in text.split("\n") if not l.startswith("  /usr/bin/python3 — "))
        for dialog in (True, False):
            i.seen.unlink(missing_ok=True)
            assert i.icon(dialog=dialog, COMMAND_CENTER_PYTHON=old, CONDA_PREFIX=str(i.folder / "conda")) == 1, i.log()
            assert i.started() == [] and not (i.folder / "run" / "command-center.pid").exists(), i.started()
            shown = i.shown()
            if dialog:
                assert shown.startswith("zenity --error --no-wrap --title=Command Center --text="), shown
                text = shown[len("zenity --error --no-wrap --title=Command Center --text="):]
                assert plain(text).startswith(said + "\n\n"), text
            else:
                assert shown.startswith("notify-send -u critical Command Center "), shown
                text = shown[len("notify-send -u critical Command Center "):]
                assert plain(text) == f"{said} — see {log}\n", text


def test_a_program_that_stops_as_it_starts_is_said_below_in_a_dialog_and_never_in_a_notification():
    """A program that stops as it starts is said so: in the dialog, with
    what it said below, and in a notification, which shows nothing below,
    with the log's file named in its place."""
    with Icon() as i:
        stops = i.interpreter("bin/python3", hub.LIBRARY_NEEDED, program="stops.py")
        log = i.folder / "cache" / "command-center.log"
        assert i.icon(dialog=False) == 1, i.log()
        assert i.started() == [stops], i.started()
        assert i.shown() == f"notify-send -u critical Command Center The server stopped as it started. — see {log}\n", \
            i.shown()
        i.seen.unlink()
        assert i.icon() == 1, i.log()
        shown = i.shown()
        assert shown.startswith("zenity --error --no-wrap --title=Command Center --text=The server stopped as it "
                                "started. What it said is below.\n\n"), shown
        assert "the stand-in program stopped as it started" in shown.split("What it said is below.", 1)[1], shown


def test_the_new_program_is_tried_at_the_address_the_program_answers_at():
    """update.py tries the new program at the address the program serves
    its page at, on this machine, which the program answers there."""
    assert hub.UPDATER.ADDRESS == f"http://127.0.0.1:{hub.PAGE_PORT}"
    assert f"127.0.0.1:{hub.PAGE_PORT}" in hub.LOCAL
    assert hub.UPDATER.REASONS == ("fetch", "library", "files", "start", "changed", "folder")


def test_later_puts_the_offer_away_until_the_program_is_next_started():
    with Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        run(p.h.check_program())
        answer = json.loads(run(hub.api_program_later(Req())).body)
        assert answer["offer"] is None and p.h.emitted[-1]["program"]["offer"] is None
        run(p.h.check_program())
        assert p.h.status()["program"]["offer"] is None, "a look brought back what Later put away"
        assert refusal(hub.api_program_update(Req())) == (409, "") and p.started == []
    with Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        run(p.h.check_program())
        assert p.h.status()["program"]["offer"] == NEWER, "the program started again offers it again"


def test_update_now_is_refused_while_a_run_records_or_a_device_takes_an_update():
    """Refused in the words of tests/program-update-words.json while a run
    records, in the device update's words while a device takes an update,
    and with none while nothing is offered. Nothing is handed over and no
    device is let go."""
    with Program() as p:
        assert refusal(hub.api_program_update(Req())) == (409, "")
    with Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        run(p.h.check_program())
        u = attach(p.h, FakeDev(info=device_info(capabilities=("update",))))
        p.h.runs["r1"] = SimpleNamespace(task=None, name="berger", id="r1")
        assert refusal(hub.api_program_update(Req())) == (409, WORDS["held.run"])
        del p.h.runs["r1"]
        p.h.updates[u.id] = SimpleNamespace(running=True, phase="updating")
        name = u.dev.name
        assert refusal(hub.api_program_update(Req())) == (409, fill(UPDATE_WORDS["holds"]["other"], name=name))
        assert p.started == [] and p.ended == [] and list(p.h.units.values()) == [u]
        assert p.h.program_status()["updating"] is None and p.h.program_status()["offer"] == NEWER
        del p.h.updates[u.id]
        answer = run(press_now())
        assert answer["updating"] == NEWER and len(p.started) == 1


def test_update_now_hands_over_to_the_updater_with_no_argument():
    """Update now: from the press the status says the version being
    installed, and the program hands its updater the version, the library
    it runs on and its own arguments, and nothing else, starts it with no
    argument, lets every device go, and ends."""
    with Program(**{hub.PROGRAM_LATEST: latest(NEWER, "1.4.9")}) as p:
        run(p.h.check_program())
        p.h.argv = ["--load", "mine.py"]
        u = attach(p.h, FakeDev())
        answer = run(press_now())
        assert answer == dict(version=MINE, offer=None, updating=NEWER, result=None), answer
        assert p.started == [dict(new=NEWER, library="1.4.9", argv=["--load", "mine.py"])], p.started
        assert p.h.units == {} and u.released and p.ended == [True]
        said = [m["program"] for m in p.h.emitted if m.get("type") == "status"]
        assert said[-1] == dict(version=MINE, offer=None, updating=NEWER, result=None), said[-1]
    assert hub.updater_command() == [sys.executable, str(ROOT / "update.py")]


def test_the_updater_is_its_own_process_handed_the_request_and_held_until_the_program_ends():
    """The updater starts with the program's Python, in a session of its
    own, gets the request as one line on its input, and that input stays
    open until the program lets it go, which it does as it ends."""
    with tempfile.TemporaryDirectory(prefix="cc_hand_over_") as tmp:
        kept = pathlib.Path(tmp) / "kept.txt"
        listener = ("import pathlib, sys\n"
                    f"kept = pathlib.Path({str(kept)!r})\n"
                    "kept.write_bytes(sys.stdin.buffer.readline())\n"
                    "sys.stdin.buffer.read()\n"
                    "kept.write_bytes(kept.read_bytes() + b'ended')\n")
        saved = hub.updater_command
        hub.updater_command = lambda: [sys.executable, "-c", listener]
        try:
            proc = hub.start_updater(dict(new=NEWER, library=NEWER, argv=[]))
            end = time.monotonic() + 30
            while not (kept.exists() and kept.read_bytes()):
                assert time.monotonic() < end, "the updater was not handed its request"
                time.sleep(0.02)
            time.sleep(0.3)
            assert json.loads(kept.read_bytes()) == dict(new=NEWER, library=NEWER, argv=[])
            assert proc.poll() is None, "the updater went on before the program ended"
            if hasattr(os, "getsid"):
                assert os.getsid(proc.pid) != os.getsid(0)
            proc.stdin.close()
            assert proc.wait(timeout=30) == 0 and kept.read_bytes().endswith(b"ended")
        finally:
            hub.updater_command = saved


def test_an_updater_that_cannot_start_leaves_the_program_as_it_was_and_says_why():
    with Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        run(p.h.check_program())
        u = attach(p.h, FakeDev())

        def cannot(request):
            raise OSError("no such file")
        hub.start_updater = cannot
        run(press_now())
        assert list(p.h.units.values()) == [u] and p.ended == []
        assert p.h.status()["program"] == dict(version=MINE, offer=NEWER, updating=None,
                                               result={"result": "failed", "reason": "fetch"})


def test_nothing_is_installed_without_the_press():
    """Looking, every status, Later and a page opening start no updater: the
    one place that starts it is the hand-over, and the one place that hands
    over is Update now."""
    with Program(**{hub.PROGRAM_LATEST: latest()}) as p:
        run(p.h.check_program())
        p.h.status()
        p.h.program_looked = None

        async def opened():
            p.h.look_if_due()
            await p.h._looking
        run(opened())
        run(hub.api_program_later(Req()))
        assert p.started == [] and p.ended == []
    source = (ROOT / "hub.py").read_text()
    assert source.count("start_updater(") == 2 and "self.updater = start_updater(request)" in source
    assert source.count(".hand_over(") == 1 and "hub.hand_over(newest)" in source


# ------------------------------------------------------------------ the page

def program(**values) -> dict:
    return {"version": MINE, "offer": None, "updating": None, "result": None, **values}


def status(p: dict | None) -> dict:
    s = {"type": "status", "linked": [], "runs": [], "devices": [], "loaded": [], "load_errors": []}
    return {**s, "program": p} if p is not None else s


def page(steps, **more) -> dict:
    """The page served by the program, taken through `steps`."""
    routes = {**PAGE_ROUTES, "/api/program/update": program(updating=NEWER),
              "/api/program/later": program()}
    return render_page({"scenario": "program_update", "routes": routes, "steps": list(steps), **more})


def offered(n) -> bool:
    return [c["name"] for c in n["controls"]] == ["now", "later"]


def test_the_notice_offers_a_newer_command_center_with_update_now_and_later():
    """A status naming a newer program shows a notice that stays, saying it
    with this one's version, with Update now and Later, and none while
    nothing is offered. A status that no longer offers it takes it away,
    and statuses that offer the same leave one notice."""
    out = page([{"status": status(program(offer=NEWER))}, {"status": status(program(offer=NEWER))},
                {"status": status(program())}, {"status": status(None)}])
    assert out["start"]["notices"] == []
    shown = out["steps"][0]["notices"]
    assert len(shown) == 1 and offered(shown[0]) and shown[0]["className"] == "toast offer", shown
    assert shown[0]["title"] == fill(WORDS["available"], new=NEWER, mine=MINE) and shown[0]["body"] is None
    assert [c["text"] for c in shown[0]["controls"]] == [WORDS["now"], WORDS["later"]]
    assert out["steps"][1]["notices"] == shown
    assert out["steps"][2]["notices"] == [] and out["steps"][3]["notices"] == []
    assert all(s["asked"] == [] and s["reloads"] == 0 for s in out["steps"])
    assert shown_texts(out) and all(said(t) for t in shown_texts(out)), shown_texts(out)


def test_later_and_the_close_mark_put_the_notice_away():
    """Later, and the notice's close mark, take the notice away at once and
    ask the program to put the offer away. A status still offering it,
    before the program has, does not bring it back."""
    for press in ("later", "close"):
        out = page([{"status": status(program(offer=NEWER))}, {"press": press},
                    {"status": status(program(offer=NEWER))}, {"status": status(program())},
                    {"status": status(program(offer=NEWER))}])
        assert out["steps"][1]["notices"] == [] and out["steps"][1]["asked"] == ["/api/program/later"], press
        assert out["steps"][2]["notices"] == [] and out["steps"][3]["notices"] == []
        assert len(out["steps"][4]["notices"]) == 1, "the program started again offers it again"


def test_update_now_refused_says_why_in_the_notice():
    """A refusal is said in the notice, in the program's words, under the
    offer, with Update now working again. One with no words says nothing."""
    for words in (WORDS["held.run"], fill(UPDATE_WORDS["holds"]["other"], name="Ada's Blue IntoMind One"), ""):
        out = page([{"status": status(program(offer=NEWER))}, {"press": "now"}],
                   refused={"/api/program/update": words})
        [n] = out["steps"][1]["notices"]
        assert offered(n) and n["body"] == (words or None) and not n["controls"][0]["disabled"], n
        assert out["steps"][1]["asked"] == ["/api/program/update"] and out["steps"][1]["tab"] == {}
        assert all(said(t) for t in shown_texts(out)), shown_texts(out)


def test_update_now_says_the_step_finds_the_program_again_and_says_done():
    """Update now: the notice gives way to the step, which stays while the
    program is gone. The page opens the program's socket again by itself,
    after waits doubling from half a second to four. The program back with
    the new version serves a new page, which the page loads, once; there,
    the status says done."""
    out = page([{"status": status(program(offer=NEWER))}, {"press": "now"}, {"status": status(program(updating=NEWER))},
                {"socket": "close"}, {"elapse": True}, {"socket": "close"}, {"elapse": True},
                {"status": status(program(version=NEWER, result={"result": "done"}))},
                {"status": status(program(version=NEWER, result={"result": "done"}))}])
    step = fill(WORDS["step"], new=NEWER)
    after_press = out["steps"][1]
    assert [n["title"] for n in after_press["notices"]] == [step] and after_press["notices"][0]["controls"] == []
    assert after_press["asked"] == ["/api/program/update"] and after_press["tab"] == {"ncc.program.waiting": NEWER}
    assert out["steps"][2]["notices"] == after_press["notices"]
    assert [s["sockets"] for s in out["steps"][3:7]] == [1, 2, 2, 3]
    back = out["steps"][7]
    assert back["reloads"] == 1 and back["tab"] == {"ncc.program.waiting": NEWER, "ncc.program.loaded": NEWER}
    assert out["steps"][8]["reloads"] == 1, "the page was loaded again more than once for one version"
    loaded = page([{"status": status(program(version=NEWER, result={"result": "done"}))},
                   {"status": status(program(version=NEWER, result={"result": "done"}))}],
                  tab={"ncc.program.waiting": NEWER, "ncc.program.loaded": NEWER})
    [n] = loaded["steps"][0]["notices"]
    assert n["title"] == fill(WORDS["done"], new=NEWER) and n["className"] == "toast offer" and n["controls"] == []
    assert loaded["steps"][0]["tab"] == {"ncc.program.loaded": NEWER} and loaded["steps"][1]["notices"] == [n]
    assert loaded["steps"][0]["reloads"] == 0
    assert all(said(t) for t in shown_texts(out) | shown_texts(loaded))


def test_a_failed_update_says_why_and_that_this_one_runs_as_before():
    """The program that ran before, back with its note, has the page say
    the update failed, with its reason, as an error notice that can be
    reported. Its version is the page's, so the page stays."""
    for reason, words in WORDS["reasons"].items():
        out = page([{"status": status(program(updating=NEWER))}, {"socket": "close"}, {"elapse": True},
                    {"status": status(program(offer=NEWER, result={"result": "failed", "reason": reason}))}])
        notices = out["steps"][-1]["notices"]
        failed = [n for n in notices if n["className"] == "toast err"]
        assert len(failed) == 1 and failed[0]["title"] == fill(WORDS["failed"], reason=words, mine=MINE), notices
        assert [c["name"] for c in failed[0]["controls"]] == ["report"]
        assert sum(offered(n) for n in notices) == 1 and out["steps"][-1]["reloads"] == 0
        assert out["steps"][-1]["tab"] == {}
        assert all(said(t) for t in shown_texts(out)), shown_texts(out)


def test_a_result_is_said_only_to_a_page_that_waited_for_it():
    """A page opened after the update, or one that did not wait for it,
    says nothing of how the update before went, and a result it cannot say
    in the words of tests/program-update-words.json is not said."""
    out = page([{"status": status(program(result={"result": "done"}))},
                {"status": status(program(result={"result": "failed", "reason": "files"}))}])
    assert all(s["notices"] == [] for s in out["steps"])
    for reason in ("weather", "toString", "constructor", None):
        out = page([{"status": status(program(result={"result": "failed", "reason": reason}))}],
                   tab={"ncc.program.waiting": NEWER})
        assert out["steps"][0]["notices"] == [] and out["steps"][0]["tab"] == {}, reason


def test_a_press_in_another_page_is_said_in_this_one():
    """A status saying a version is being installed, from a press in
    another page, shows the step here too, in place of the offer."""
    out = page([{"status": status(program(offer=NEWER))}, {"status": status(program(updating=NEWER))}])
    assert [n["title"] for n in out["steps"][1]["notices"]] == [fill(WORDS["step"], new=NEWER)]
    assert out["steps"][1]["asked"] == [] and out["steps"][1]["tab"] == {"ncc.program.waiting": NEWER}


def test_a_page_with_no_program_behind_it_shows_nothing_of_the_program_s_update():
    out = page([{"status": status(program(offer=NEWER))}, {"status": status(program(updating=NEWER))}], link="browser")
    assert all(s["notices"] == [] and s["tab"] == {} for s in out["steps"])


def test_the_page_finds_the_program_again_by_itself_with_waits_doubling_to_four_seconds():
    """Each time the program's socket closes, the page opens it again after
    a wait, half a second, then doubling to four seconds, and back to half
    a second once one has opened."""
    out = page([step for _ in range(6) for step in ({"socket": "close"}, {"elapse": True})] + [{"socket": "open"},
               {"socket": "close"}, {"elapse": True}])
    closed, opened = out["steps"][0:12:2], out["steps"][1:12:2]
    assert [s["waits"] for s in closed] == [[500], [1000], [2000], [4000], [4000], [4000]], [s["waits"] for s in closed]
    assert [s["sockets"] for s in opened] == [2, 3, 4, 5, 6, 7] and all(s["waits"] == [] for s in opened)
    assert out["steps"][13]["waits"] == [500] and out["steps"][14]["sockets"] == 8


def test_the_page_s_policy_gains_nothing():
    """The page reaches no address it did not reach before: the program
    fetches what the program installs."""
    policy = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', HUB_HTML).group(1)
    assert policy == ("default-src 'self'; script-src 'unsafe-inline' 'self' blob:; style-src 'unsafe-inline' 'self'; "
                      "connect-src 'self' https://download.intomind.com https://feedback.intomind.com; "
                      "img-src 'self' data:"), policy
    assert "github.com" not in HUB_HTML and "pypi.org" not in HUB_HTML


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = []
    started = time.monotonic()
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except Exception as e:
            failed.append(t.__name__)
            print(f"  FAIL  {t.__name__}: {e}")
            if "-v" in sys.argv:
                traceback.print_exc()
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed in {time.monotonic() - started:.0f} s")
    if failed:
        print("failed:", ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
