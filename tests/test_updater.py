"""The Command Center's own updater, update.py, against stand-ins on this
machine.

    python3 tests/test_updater.py

A local git repository with tags stands in for the public repository, with
the archive of each tag beside it, and a folder of built libraries stands in
for PyPI: two versions of a tiny library named for these tests. Each test
makes, in a temporary folder of its own, the repository, a person's copy of
the program, a clone or a plain copy unpacked from the archive of the tag
v1.4.4, and a virtual environment with the stand-in library 1.4.4 installed
in it, and runs the copy's own update.py with that environment's Python, as
the program runs it: its request on its input, which closes as the program
ends. Nothing is fetched from the network, and nothing is installed outside
that environment.

The program the stand-in repository holds is a stand-in too. Its hub.py
states its version as the program's does, runs on the stand-in library, and
answers on a port of the test's own, at the address the updater is told to
try the new program at, with its version, its library's version, the
arguments it was started with, the folder it was started in, and whether
its folder was marked as being updated when it started, so a test sees
which program the updater started, and on which library. The tag v1.4.6 can
hold a program that answers, one that exits at once, one that never
answers, or one that answers as another version.
"""
from __future__ import annotations
import base64, hashlib, json, os, pathlib, shutil, socket, stat, subprocess, sys, tempfile, threading, time, \
    traceback, urllib.request, zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import update as UPDATER                                             # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
OLD, NEW, OLDER, ABSENT = "1.4.4", "1.4.6", "1.4.3", "1.4.7"
#: The stand-in library, by the name PyPI would give it and the name it is
#: imported by.
PACKAGE, MODULE = "cc-update-stand-in", "cc_update_stand_in"
#: Who the stand-in repository's commits are made by.
GIT_AS = ["-c", "user.name=IntoMind", "-c", "user.email=support@intomind.com", "-c", "commit.gpgsign=false",
          "-c", "tag.gpgsign=false", "-c", "init.defaultBranch=main"]

#: The stand-in program. It writes its process id where the test says, so
#: the test can end it, says whether its folder was marked as it started,
#: and answers on the port its arguments name, its status saying the
#: version it answers as.
STAND_IN = '''"""A stand-in for the program, for the updater's tests."""
COMMAND_CENTER_VERSION = "{version}"
import http.server, json, os, pathlib, sys, threading, time

pathlib.Path(os.environ["CC_STAND_IN_PIDS"], str(os.getpid())).touch()
import update
MARKED = update.marked(pathlib.Path(__file__).resolve().parent)
import {module} as library

ARGV = sys.argv[1:]
PORT = int(ARGV[ARGV.index("--port") + 1])
{behavior}

class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(dict(version=COMMAND_CENTER_VERSION, program=dict(version={answers}),
                               library=library.__version__, argv=ARGV, cwd=os.getcwd(), pid=os.getpid(),
                               marked=MARKED)).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if self.path == "/stop":
            threading.Thread(target=self.server.shutdown).start()

    def log_message(self, *args):
        pass


http.server.HTTPServer(("127.0.0.1", PORT), Answer).serve_forever()
'''


#: What the stand-in program does once it has started, by the kind of new
#: version a test asks for: what it does before it serves, and the version
#: it answers as.
KINDS = {"answers": ("", "COMMAND_CENTER_VERSION"),
         "exits": ("raise SystemExit(3)", "COMMAND_CENTER_VERSION"),
         "silent": ("time.sleep(600)", "COMMAND_CENTER_VERSION"),
         "other": ("", '"9.9.9"')}


def files_of(version: str, kind: str = "answers") -> dict:
    """The program's files at `version`, as the stand-in repository holds
    them, with their modes: the stand-in hub.py, of the kind `kind` at
    1.4.6, this repository's update.py, a page, a launcher that is
    executable, and a tool that 1.4.4 has and 1.4.6 does not, and one 1.4.6
    adds."""
    update_py = (ROOT / "update.py").read_text()
    behavior, answers = KINDS[kind if version == NEW else "answers"]
    files = {"hub.py": (STAND_IN.format(version=version, module=MODULE, behavior=behavior, answers=answers), 0o644),
             "update.py": (update_py if version == OLD else update_py + f"\n# {version}\n", 0o644),
             "web/index.html": (f"<!doctype html><title>{version}</title>\n", 0o644),
             "README.md": (f"The Command Center {version}.\n", 0o644),
             "hub.sh": ("#!/bin/sh\nexec python3 hub.py\n", 0o755),
             ".gitignore": ("captures/\nexports/\n", 0o644)}
    if version == OLD:
        files["tools/old_tool.py"] = ("OLD_TOOL = 1\n", 0o644)
    else:
        files["tools/new_tool.py"] = ("NEW_TOOL = 1\n", 0o644)
    return files


#: A person's own files, which no update touches.
OWN = {"captures/r1.npz": b"\x93NUMPY recorded samples", "captures/r1.meta.json": b'{"label": "r1"}',
       "exports/r1.edf": b"0       exported", "my_experiments.py": b"MINE = True\n", "notes/today.txt": b"a note\n"}


def wheel(folder: pathlib.Path, version: str) -> None:
    """Build the stand-in library at `version` into `folder` as a wheel, a
    zip pip installs as it is: its module, which states its version, and
    its metadata, with the extra the program installs."""
    dist = f"{MODULE}-{version}.dist-info"
    files = {f"{MODULE}/__init__.py": f'__version__ = "{version}"\n'.encode(),
             f"{dist}/METADATA": (f"Metadata-Version: 2.1\nName: {PACKAGE}\nVersion: {version}\n"
                                  "Provides-Extra: analysis\n").encode(),
             f"{dist}/WHEEL": b"Wheel-Version: 1.0\nGenerator: tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    digest = lambda b: base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b"=").decode()
    record = "".join(f"{p},sha256={digest(b)},{len(b)}\n" for p, b in files.items()) + f"{dist}/RECORD,,\n"
    files[f"{dist}/RECORD"] = record.encode()
    with zipfile.ZipFile(folder / f"{MODULE}-{version}-py3-none-any.whl", "w") as z:
        for p, b in files.items():
            z.writestr(p, b)


def free_port() -> int:
    """A port the system has free now, which is never 8080, 8787 or 8788."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in (8080, 8787, 8788):
            return port


def snapshot(folder: pathlib.Path, only=None, times: bool = True) -> dict:
    """Every file and folder under `folder`, but git's own and Python's
    caches, or those `only` names: each file's bytes, mode and, unless
    `times` is false, the time of its last change."""
    out = {}
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if rel.parts[0] == ".git" or "__pycache__" in rel.parts:
            continue
        if only is not None and rel.as_posix() not in only:
            continue
        s = p.lstat()
        out[rel.as_posix() + ("/" if p.is_dir() else "")] = None if p.is_dir() else (
            hashlib.sha256(p.read_bytes()).hexdigest(), stat.S_IMODE(s.st_mode), s.st_mtime_ns if times else None)
    return out


class World:
    """One test's world, in a temporary folder of its own: the stand-in
    repository and its archives, its tag v1.4.6 holding a new version of
    the kind `kind`, the folder of built libraries, a home of its own, so
    nothing is read from or written to this machine's, and a virtual
    environment with the stand-in library `library`, 1.4.4 unless given,
    and with no pip in it where `pip` is false."""

    def __init__(self, kind: str = "answers", library: str = OLD, pip: bool = True):
        self.kind, self.start_library, self.with_pip = kind, library, pip

    def __enter__(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc_updater_")).resolve()
        self.home, self.pids, self.cwd = self.tmp / "home", self.tmp / "pids", self.tmp / "elsewhere"
        for d in (self.home, self.pids, self.cwd):
            d.mkdir()
        keep = {k: v for k, v in os.environ.items()
                if not k.startswith(("PIP_", "GIT_", "PYTHON", "XDG_", "VIRTUAL_ENV", "CONDA"))}
        self.env = dict(keep, HOME=str(self.home), XDG_CACHE_HOME=str(self.home / ".cache"),
                        XDG_CONFIG_HOME=str(self.home / ".config"), XDG_DATA_HOME=str(self.home / ".local" / "share"),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                        PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1",
                        CC_STAND_IN_PIDS=str(self.pids))
        self.index = self.tmp / "index"
        self.index.mkdir()
        wheel(self.index, OLD)
        wheel(self.index, NEW)
        self._repository()
        venv = self.tmp / "venv"
        self.sh([sys.executable, "-m", "venv", str(venv)])
        self.python = str(venv / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python"))
        self.sh([self.python, "-m", "pip", "install", "--no-index", "--find-links", str(self.index),
                 f"{PACKAGE}=={self.start_library}"])
        if not self.with_pip:
            self.sh([self.python, "-m", "pip", "uninstall", "--yes", "pip"])
        self.note = self.home / ".local" / "share" / "intomind" / "commandcenter-update.json"
        return self

    def __exit__(self, *exc):
        # A stand-in program still running is ended, and only one of this
        # world's: its command line names this world's folder.
        for p in self.pids.iterdir():
            try:
                pid = int(p.name)
                if str(self.tmp) in pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace"):
                    os.kill(pid, 9)
            except (OSError, ValueError):
                pass
        for p in self.tmp.rglob("*"):
            if p.is_dir() and not p.is_symlink():
                try:
                    p.chmod(0o755)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sh(self, cmd, cwd=None) -> str:
        r = subprocess.run(cmd, cwd=cwd, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=300)
        assert r.returncode == 0, (cmd, r.stdout, r.stderr)
        return r.stdout

    def git(self, *args, at=None) -> str:
        return self.sh(["git", *GIT_AS, *args], cwd=at)

    def _commit(self, work: pathlib.Path, version: str) -> None:
        for rel in [p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file() and ".git" not in p.parts]:
            (work / rel).unlink()
        for rel, (text, mode) in files_of(version, self.kind).items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
            (work / rel).chmod(mode)
        self.git("add", "-A", at=work)
        self.git("commit", "-q", "-m", f"the Command Center {version}", at=work)
        self.git("tag", "-a", f"v{version}", "-m", version, at=work)

    def _repository(self) -> None:
        """The stand-in repository, with the tags v1.4.4 and v1.4.6 on its
        main branch, and the archive of each beside it where the public
        repository serves one."""
        self.origin = self.tmp / "commandcenter.git"
        self.git("init", "-q", "--bare", str(self.origin))
        self.url = self.origin.as_uri()
        self.work = self.tmp / "work"
        self.git("init", "-q", str(self.work))
        self.git("remote", "add", "origin", self.url, at=self.work)
        self._commit(self.work, OLD)
        self.git("push", "-q", "origin", "main", "--tags", at=self.work)
        self.old_archive = self.archive(OLD)
        self.person_clone_at_old = self.tmp / "clone-template"
        self.git("clone", "-q", self.url, str(self.person_clone_at_old))
        self._commit(self.work, NEW)
        self.git("push", "-q", "origin", "main", "--tags", at=self.work)
        self.archive(NEW)

    def archive(self, version: str, tag: str | None = None) -> pathlib.Path:
        """The archive of the tag of `version`, as the public repository
        serves one: a zip whose one top folder holds the program. `tag`
        names another tag whose files it holds."""
        where = self.origin / "archive" / "refs" / "tags" / f"v{version}.zip"
        where.parent.mkdir(parents=True, exist_ok=True)
        self.git("archive", "--format=zip", f"--prefix=commandcenter-{version}/", "-o", str(where),
                 f"v{tag or version}", at=self.origin)
        return where

    def clone(self) -> pathlib.Path:
        """A person's clone of the repository at 1.4.4, on its main branch,
        with their own files."""
        folder = self.tmp / "person" / "commandcenter"
        folder.parent.mkdir()
        shutil.copytree(self.person_clone_at_old, folder, symlinks=True)
        self._own(folder)
        return folder

    def copy(self) -> pathlib.Path:
        """A person's plain copy of the program at 1.4.4, unpacked from the
        archive of its tag, modes and all, with their own files."""
        folder = self.tmp / "person" / f"commandcenter-{OLD}"
        with zipfile.ZipFile(self.old_archive) as z:
            for info in z.infolist():
                dest = self.tmp / "person" / info.filename
                if info.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(z.read(info))
                mode = stat.S_IMODE(info.external_attr >> 16)
                if mode:
                    dest.chmod(mode)
        self._own(folder)
        return folder

    @staticmethod
    def _own(folder: pathlib.Path) -> None:
        for rel, data in OWN.items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_bytes(data)

    def library(self) -> str:
        """The stand-in library's version the virtual environment runs."""
        return self.sh([self.python, "-c", f"import importlib.metadata as m; print(m.version('{PACKAGE}'))"]).strip()

    def update(self, folder: pathlib.Path, new: str = NEW, library: str = NEW, held=None) -> dict:
        """Run the copy's own update.py as the program does, pointed at the
        stand-ins, and give back what the program it started answers, with
        the note it left, whether the folder was seen marked as being
        updated while it ran, and what it wrote. With `held`, the program
        stays running for that long once its request is written, and `held`
        is called then."""
        port = free_port()
        request = dict(new=new, library=library, argv=["--port", str(port), "--load", "mine.py"])
        log_path = self.tmp / "update.log"
        log_path.unlink(missing_ok=True)
        with open(log_path, "ab") as log:
            proc = subprocess.Popen([self.python, str(folder / "update.py"), "--repository", self.url,
                                     "--index", str(self.index), "--package", PACKAGE,
                                     "--address", f"http://127.0.0.1:{port}"],
                                    stdin=subprocess.PIPE, stdout=log, stderr=log, env=self.env, cwd=self.cwd)
        proc.stdin.write(json.dumps(request).encode() + b"\n")
        proc.stdin.flush()
        if held is not None:
            time.sleep(held[0])
            held[1]()
        seen = []

        def watch():
            while proc.poll() is None:
                if UPDATER.marked(folder):
                    seen.append(True)
                time.sleep(0.01)
        watcher = threading.Thread(target=watch)
        watcher.start()
        # The program has ended, so the updater's input closes.
        proc.stdin.close()
        try:
            assert proc.wait(timeout=300) == 0, log_path.read_text()
        finally:
            watcher.join()
        answer = self.answer(port)
        note = json.loads(self.note.read_text()) if self.note.exists() else None
        assert not (folder / UPDATER.MARK).exists() and not UPDATER.marked(folder), "the mark was left"
        assert answer["marked"] is False, "a program started on a folder marked as being updated"
        return dict(answer=answer, note=note, port=port, marked=bool(seen), said=log_path.read_text())

    def answer(self, port: int) -> dict:
        """What the program started answers, once it answers, after which
        it is stopped."""
        url, end = f"http://127.0.0.1:{port}/", time.monotonic() + 60
        while True:
            try:
                with urllib.request.urlopen(url, timeout=5) as r:
                    got = json.loads(r.read())
                break
            except OSError:
                if time.monotonic() > end:
                    raise AssertionError("the program was not started again: " + (self.tmp / "update.log").read_text())
                time.sleep(0.05)
        try:
            urllib.request.urlopen(url + "stop", timeout=5).read()
        except OSError:
            pass
        until = time.monotonic() + 10
        while (self.pids / str(got["pid"])).exists():
            try:
                os.kill(got["pid"], 0)
            except OSError:
                (self.pids / str(got["pid"])).unlink(missing_ok=True)
                break
            if time.monotonic() > until:
                os.kill(got["pid"], 9)
            time.sleep(0.05)
        return got

    def program(self, answer: dict, version: str, library: str, port: int) -> None:
        """The program started is `version`, on the stand-in library
        `library`, with the arguments it was started with, in the folder it
        was started in."""
        assert answer["version"] == version and answer["library"] == library, answer
        assert answer["argv"] == ["--port", str(port), "--load", "mine.py"], answer
        assert pathlib.Path(answer["cwd"]).resolve() == self.cwd.resolve(), answer


def backups(folder: pathlib.Path) -> list:
    """The backup folders beside `folder`."""
    return sorted(p for p in folder.parent.iterdir() if p.name.startswith(folder.name + ".update-backup-"))


def the_page_is_told(note: dict, folder: pathlib.Path, home: pathlib.Path) -> dict:
    """What the program, started in `folder` with `note` beside it, tells
    the page in its status, read as hub.py reads its note as it starts,
    whether the note is left once it serves its page, and the backup
    folders left beside it."""
    import hub
    saved = hub.PROGRAM_NOTE
    hub.PROGRAM_NOTE = home / ".local" / "share" / "intomind" / "commandcenter-update.json"
    try:
        read = hub.read_program_note(folder)
        h = hub.Hub()
        h.program_result = hub.note_result(read)
        told = h.program_status()
        hub.program_started(read, folder)
        return dict(told=told, note_left=hub.PROGRAM_NOTE.exists(), backups=backups(folder))
    finally:
        hub.PROGRAM_NOTE = saved


# ------------------------------------------------------------------ whole updates

def test_a_clone_updates_whole_once_the_program_has_ended():
    """A clone on main with no changes of its own: nothing changes while the
    program runs; once it ends, the tag is fetched and fast-forwarded to,
    so the new version's files are in place and the file it no longer has
    is gone, the new library is installed, and the new program starts with
    the arguments and in the folder the program was started with, and
    answers. The folder is marked while it changes, and not once a program
    starts. The note says done, which the program tells the page, and a
    person's own files are untouched."""
    with World() as w:
        folder = w.clone()
        own, before = snapshot(folder, OWN), snapshot(folder)
        seen = {}

        def while_it_runs():
            seen["files"], seen["note"], seen["library"] = snapshot(folder), w.note.exists(), w.library()
        got = w.update(folder, held=(1.0, while_it_runs))
        assert seen == dict(files=before, note=False, library=OLD), "the updater changed something while the program ran"
        w.program(got["answer"], NEW, NEW, got["port"])
        assert UPDATER.stated_version((folder / "hub.py").read_text()) == (1, 4, 6)
        assert (folder / "tools" / "new_tool.py").exists() and not (folder / "tools" / "old_tool.py").exists()
        assert (folder / "update.py").read_text().endswith(f"\n# {NEW}\n")
        assert w.git("status", "--porcelain", "--untracked-files=no", at=folder) == ""
        assert w.git("rev-parse", "HEAD", at=folder) == w.git("rev-parse", f"v{NEW}^{{commit}}", at=folder)
        assert w.library() == NEW and snapshot(folder, OWN) == own and len(own) == len(OWN)
        assert got["note"] == dict(folder=str(folder), result="done", reason=None), got["note"]
        assert got["marked"], "the folder was not marked while it changed"
        told = the_page_is_told(got["note"], folder, w.home)
        assert told["told"]["result"] == {"result": "done"} and not told["note_left"], told


def test_a_plain_copy_updates_whole_with_a_backup_removed_once_the_new_program_answers():
    """A plain copy: the archive of the tag is fetched and unpacked in a
    temporary folder, the new library installed, and every file of the
    archive copied over the folder, each replaced file saved first to a
    backup folder beside it. A file the archive does not have is left
    alone, a launcher stays executable, and a person's own files are
    untouched. The new program starts with its arguments and answers, the
    backup folder is removed once it has, and the note says done."""
    with World() as w:
        folder = w.copy()
        own = snapshot(folder, OWN)
        old_hub = (folder / "hub.py").read_bytes()
        # A note an update before this one left is not this one's.
        w.note.parent.mkdir(parents=True)
        w.note.write_text(json.dumps(dict(folder=str(folder), result="failed", reason="fetch")))
        got = w.update(folder)
        w.program(got["answer"], NEW, NEW, got["port"])
        assert UPDATER.stated_version((folder / "hub.py").read_text()) == (1, 4, 6)
        assert (folder / "tools" / "new_tool.py").read_text() == "NEW_TOOL = 1\n"
        assert (folder / "tools" / "old_tool.py").read_text() == "OLD_TOOL = 1\n"
        assert (folder / "update.py").read_text().endswith(f"\n# {NEW}\n")
        assert stat.S_IMODE((folder / "hub.sh").stat().st_mode) & 0o111 == 0o111
        assert w.library() == NEW and snapshot(folder, OWN) == own and len(own) == len(OWN)
        assert backups(folder) == [], "the backup folder outlived the update"
        assert old_hub != (folder / "hub.py").read_bytes()
        assert got["note"] == dict(folder=str(folder), result="done", reason=None), got["note"]
        assert got["marked"], "the folder was not marked while it changed"
        told = the_page_is_told(got["note"], folder, w.home)
        assert told == dict(told=dict(version="1.4.5", offer=None, updating=None, result={"result": "done"}),
                            note_left=False, backups=[]), told


# -------------------------------------------------------- each refusal, and each failure

def failed(w: World, folder: pathlib.Path, reason: str, runs_on: str = OLD, times: bool = True, **update) -> dict:
    """Update `folder` where it fails for `reason`: the files are as they
    were, with the times they were last changed unless `times` is false,
    the library is the one it ran on, `runs_on`, the program that ran
    before starts with its arguments and answers, no backup folder is
    left, and the note says why, which the program tells the page."""
    before = snapshot(folder, times=times)
    got = w.update(folder, **update)
    assert snapshot(folder, times=times) == before, "the folder changed"
    assert w.library() == runs_on
    w.program(got["answer"], OLD, runs_on, got["port"])
    assert backups(folder) == [], backups(folder)
    assert got["note"]["folder"] == str(folder) and got["note"]["result"] == "failed" \
        and got["note"]["reason"] == reason, got["note"]
    told = the_page_is_told(got["note"], folder, w.home)
    assert told["told"]["result"] == {"result": "failed", "reason": reason} and not told["note_left"], told
    assert told["backups"] == [], told["backups"]
    return got


def test_a_folder_that_cannot_be_written_to_is_refused_before_anything_changes():
    with World() as w:
        folder = w.copy()
        folder.chmod(0o555)
        try:
            failed(w, folder, "folder")
        finally:
            folder.chmod(0o755)


def test_a_clone_with_changes_of_its_own_or_not_on_main_or_of_another_origin_is_refused():
    """A clone whose program's files have changes of its own, one on
    another branch, one whose origin is not the repository, and one with a
    commit of its own are each refused, and nothing of the program or the
    library changes. A file of a person's own, which git does not track, is
    no change of the program's."""
    with World() as w:
        folder = w.clone()
        (folder / "README.md").write_text("changed by its owner\n")
        failed(w, folder, "changed")
    with World() as w:
        folder = w.clone()
        w.git("checkout", "-q", "-b", "mine", at=folder)
        failed(w, folder, "changed")
    with World() as w:
        folder = w.clone()
        w.git("remote", "set-url", "origin", (w.tmp / "another.git").as_uri(), at=folder)
        failed(w, folder, "changed")
    with World() as w:
        folder = w.clone()
        (folder / "web" / "mine.js").write_text("// mine\n")
        w.git("add", "web/mine.js", at=folder)
        w.git("commit", "-q", "-m", "mine", at=folder)
        failed(w, folder, "changed")
        assert w.git("tag", "-l", f"v{NEW}", at=folder).strip() == f"v{NEW}"


def test_an_older_or_equal_version_is_never_fetched_or_installed():
    """Asked for the version the folder holds, or an older one, the updater
    fetches nothing and installs nothing, and the program the folder holds
    starts, its note saying it runs the version it states."""
    for make in ("clone", "copy"):
        for asked in (OLD, OLDER):
            with World() as w:
                folder = getattr(w, make)()
                before = snapshot(folder)
                got = w.update(folder, new=asked, library=NEW)
                assert snapshot(folder) == before and w.library() == OLD and backups(folder) == []
                w.program(got["answer"], OLD, OLD, got["port"])
                assert got["note"]["result"] == "done", got["note"]
                if make == "clone":
                    assert w.git("tag", "-l", at=folder).split() == [f"v{OLD}"], "a tag was fetched"


def test_a_version_that_is_not_three_numbers_is_never_fetched_or_installed():
    """Asked for a program or a library that is not three numbers, the
    updater changes nothing, leaves no note, so nothing is said, and the
    program the folder holds starts with its arguments."""
    for new, library in (("1.4", NEW), ("v1.4.6", NEW), ("1.4.6-beta", NEW), (NEW, "1.4.6.1")):
        with World() as w:
            folder = w.copy()
            before = snapshot(folder)
            got = w.update(folder, new=new, library=library)
            assert snapshot(folder) == before and w.library() == OLD and backups(folder) == []
            w.program(got["answer"], OLD, OLD, got["port"])
            assert got["note"] is None, got["note"]


def test_a_fetch_that_fails_changes_nothing():
    """A tag the repository does not have, an archive it does not serve,
    and an archive or a tag whose hub.py states another version each fail
    the fetch, with nothing changed."""
    with World() as w:
        failed(w, w.clone(), "fetch", new=ABSENT)
    with World() as w:
        failed(w, w.copy(), "fetch", new=ABSENT)
    with World() as w:
        w.archive(ABSENT, tag=NEW)
        failed(w, w.copy(), "fetch", new=ABSENT)
    with World() as w:
        w.git("tag", f"v{ABSENT}", f"v{NEW}^{{commit}}", at=w.origin)
        failed(w, w.clone(), "fetch", new=ABSENT)


def test_a_library_that_fails_to_install_changes_nothing():
    """A library version the index does not have fails, and the library the
    program ran on stays, as do its files."""
    with World() as w:
        failed(w, w.clone(), "library", library=ABSENT)
    with World() as w:
        failed(w, w.copy(), "library", library=ABSENT)


def test_files_that_fail_to_be_replaced_are_put_back_with_the_library():
    """A plain copy with a folder of the program's that cannot be written
    to: the files replaced before it are put back as they were, the files
    made are removed, the library it ran on is installed again, and the
    backup folder, whose files are all back, is removed. A clone in which a
    file of a person's own stands where the new version puts one: git
    changes nothing, the library is installed again, and the person's file
    is untouched."""
    with World() as w:
        folder = w.copy()
        (folder / "web").chmod(0o555)
        try:
            got = failed(w, folder, "files")
        finally:
            (folder / "web").chmod(0o755)
        assert got["marked"] and not (folder / "tools" / "new_tool.py").exists()
    with World() as w:
        folder = w.clone()
        (folder / "tools" / "new_tool.py").write_text("MY_OWN = 1\n")
        failed(w, folder, "files")
        assert (folder / "tools" / "new_tool.py").read_text() == "MY_OWN = 1\n"


def test_a_new_version_that_does_not_start_is_taken_back():
    """The new program on trial: one that exits at once, one that starts and
    never answers within 30 seconds, and one that answers as another
    version are each stopped, the files put back, the library it ran on
    installed again, and the program that ran before started, answering as
    before, with the note saying the new version did not start. A clone's
    files are put back by git, which writes them anew, so their times are
    not compared."""
    assert UPDATER.TRIAL_S == 30
    for kind, make in (("exits", "copy"), ("exits", "clone"), ("other", "clone"), ("other", "copy"),
                       ("silent", "copy")):
        with World(kind=kind) as w:
            folder = getattr(w, make)()
            head = w.git("rev-parse", "HEAD", at=folder) if make == "clone" else None
            started = time.monotonic()
            got = failed(w, folder, "start", times=make == "copy")
            took = time.monotonic() - started
            assert got["marked"], (kind, make)
            if make == "clone":
                assert w.git("rev-parse", "HEAD", at=folder) == head and w.git("status", "--porcelain",
                                                                                "--untracked-files=no", at=folder) == ""
            assert UPDATER.stated_version((folder / "hub.py").read_text()) == (1, 4, 4), (kind, make)
            assert (took >= UPDATER.TRIAL_S) == (kind == "silent"), (kind, make, took)


def test_a_library_already_at_the_version_or_newer_is_left_alone():
    """A library already at the version named, or newer, is left alone: pip
    is not run, which the environments here, which have no pip, show, and
    nothing about the library is put back when a later step fails. Where
    the library does need installing, the same environment fails it, and
    says why on the updater's output."""
    with World(pip=False) as w:
        got = w.update(w.copy(), library=OLD)
        w.program(got["answer"], NEW, OLD, got["port"])
        assert got["note"]["result"] == "done" and w.library() == OLD
        assert "No module named pip" not in got["said"], got["said"]
    with World(library=NEW, pip=False) as w:
        got = w.update(w.clone(), library=OLD)
        w.program(got["answer"], NEW, NEW, got["port"])
        assert got["note"]["result"] == "done" and w.library() == NEW
        assert "No module named pip" not in got["said"], got["said"]
    with World(library=NEW, pip=False) as w:
        folder = w.copy()
        (folder / "web").chmod(0o555)
        try:
            got = failed(w, folder, "files", runs_on=NEW, library=OLD)
        finally:
            (folder / "web").chmod(0o755)
        assert "No module named pip" not in got["said"], got["said"]
    with World(pip=False) as w:
        got = failed(w, w.copy(), "library")
        assert "No module named pip" in got["said"], got["said"]


# ------------------------------------------------------------------ the parts

def test_the_library_s_version_is_compared_by_its_numbers():
    """Whether the library is already at the version named or newer is
    judged by its numbers, as the program's own check of the library judges
    it: one whose numbers are above the named ones is newer whatever
    follows them, as 1.4.5rc1 is newer than 1.4.4, so it is left alone and
    never replaced by the release named; one whose numbers equal them and
    that marks a release before them, as 1.4.4rc1, is older; and one that
    states no numbers is older."""
    for older in ("1.4.3", "1.3.9", "0.9.12", "1.4", "1.4.4rc1", "1.4.4a1", "1.4.4b2", "1.4.4.dev0",
                  "1.4.3.post1", "unknown", "", None):
        assert not UPDATER.at_least(older, "1.4.4"), older
    for fine in ("1.4.4", "1.4.10", "1.10.0", "2.0.0", "1.4.5rc1", "1.4.5.dev1", "1.5", "1.4.4.post1"):
        assert UPDATER.at_least(fine, "1.4.4"), fine


def test_the_updater_fetches_only_from_the_public_repository_and_pypi():
    """Where it fetches from is fixed in update.py: the public repository's
    address and PyPI, pip's own settings unread, and only its command line,
    which the program never gives, points it elsewhere."""
    assert UPDATER.REPOSITORY == "https://github.com/intomind/commandcenter"
    assert UPDATER.install_args("intomind[analysis]==1.4.6") == [
        "install", "--isolated", "--disable-pip-version-check", "--no-input",
        "--index-url", "https://pypi.org/simple", "intomind[analysis]==1.4.6"]
    defaults = UPDATER.parse_args([])
    assert (defaults.repository, defaults.index, defaults.package, defaults.address) == \
        (UPDATER.REPOSITORY, None, "intomind", "http://127.0.0.1:8080")
    assert UPDATER.parse_args(["--elsewhere", "x"]) is None
    for same in ("https://github.com/intomind/commandcenter.git", "https://github.com/intomind/commandcenter/",
                 "https://github.com/IntoMind/commandcenter"):
        assert UPDATER.same_repository(same, UPDATER.REPOSITORY), same
    for other in ("https://github.com/someone/commandcenter", "git@github.com:intomind/commandcenter.git",
                  "http://github.com/intomind/commandcenter", "https://github.com/intomind/commandcenter-fork"):
        assert not UPDATER.same_repository(other, UPDATER.REPOSITORY), other


def test_the_request_is_new_library_and_argv_and_nothing_else():
    """The program's request is three things: two versions of three numbers
    and its arguments. Anything else is no request, and nothing is fetched."""
    good = dict(new="1.4.6", library="1.4.6", argv=["--load", "x.py"])
    assert UPDATER.read_request(json.dumps(good).encode()) == good
    for bad in ({**good, "repository": "https://example.org/x"}, {**good, "new": "1.4"}, {**good, "new": "v1.4.6"},
                {**good, "library": "1.4.6rc1"}, {**good, "argv": "--load x.py"}, {**good, "argv": [1]},
                {"new": "1.4.6", "library": "1.4.6"}, [good]):
        assert UPDATER.read_request(json.dumps(bad).encode()) is None, bad
    assert UPDATER.read_request(b"not json") is None and UPDATER.read_request(b"\xff") is None
    # The program starts again with its arguments, even from a request that
    # is no request.
    assert UPDATER.argv_of(json.dumps({**good, "new": "1.4"}).encode()) == ["--load", "x.py"]
    assert UPDATER.argv_of(b"not json") == [] and UPDATER.argv_of(json.dumps({**good, "argv": [1]}).encode()) == []


def test_an_archive_that_could_reach_outside_its_folder_is_refused():
    """An archive holding a path that climbs out, an absolute path, a path
    of Windows, or a link, fails the fetch, and nothing is written outside
    the folder it is unpacked in."""
    with tempfile.TemporaryDirectory(prefix="cc_unpack_") as tmp:
        tmp = pathlib.Path(tmp)
        for name, link in (("c-1/../../escaped.txt", False), ("/escaped.txt", False), ("c-1\\..\\escaped.txt", False),
                           ("C:/escaped.txt", False), ("c-1/link", True)):
            archive, into = tmp / "a.zip", tmp / "into"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("c-1/hub.py", 'COMMAND_CENTER_VERSION = "1.4.6"\n')
                info = zipfile.ZipInfo(name)
                if link:
                    info.create_system, info.external_attr = 3, (stat.S_IFLNK | 0o777) << 16
                z.writestr(info, "../../escaped.txt")
            try:
                UPDATER.unpack(archive, into)
                raise AssertionError(f"{name} was unpacked")
            except UPDATER.Failed as e:
                assert e.reason == "fetch", name
            assert not (tmp / "escaped.txt").exists() and not (tmp.parent / "escaped.txt").exists(), name
            shutil.rmtree(into, ignore_errors=True)
        archive = tmp / "b.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("commandcenter-1.4.6/hub.py", "x")
            z.writestr("commandcenter-1.4.6/web/index.html", "y")
        root, _ = UPDATER.unpack(archive, tmp / "b")
        assert root == tmp / "b" / "commandcenter-1.4.6" and (root / "web" / "index.html").read_text() == "y"


def test_the_updater_is_python_s_standard_library_alone_and_runs_no_shell():
    """update.py imports Python's standard library alone, so it runs on any
    Python the program runs on before the library is installed, and starts
    every command as a list, with no shell."""
    import ast
    tree = ast.parse((ROOT / "update.py").read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert imported and imported <= set(sys.stdlib_module_names), imported - set(sys.stdlib_module_names)
    text = (ROOT / "update.py").read_text()
    assert "shell=" not in text and "os.system" not in text and "os.popen" not in text


def test_the_program_states_its_version_on_the_line_the_updater_reads():
    """The program's hub.py states its version on one line the updater
    reads, the same as the page's."""
    import re
    hub_py = (ROOT / "hub.py").read_text()
    page = (ROOT / "web" / "index.html").read_text()
    [line] = re.findall(r'(?m)^COMMAND_CENTER_VERSION = .*$', hub_py)
    [page_version] = re.findall(r"const COMMAND_CENTER_VERSION='([^']*)';", page)
    assert UPDATER.stated_version(hub_py) == UPDATER.version_of(page_version) is not None, (line, page_version)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed_ = []
    started = time.monotonic()
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except Exception as e:
            failed_.append(t.__name__)
            print(f"  FAIL  {t.__name__}: {e}")
            if "-v" in sys.argv:
                traceback.print_exc()
    print(f"\n{len(tests) - len(failed_)}/{len(tests)} passed in {time.monotonic() - started:.0f} s")
    if failed_:
        print("failed:", ", ".join(failed_))
    return 1 if failed_ else 0


if __name__ == "__main__":
    sys.exit(main())
