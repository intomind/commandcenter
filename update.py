"""The Command Center's own update, run on a person's press.

    the program starts it as  python update.py,  with its own Python

The program writes its request on this process's input, one line of JSON:
the version to install in `new`, the version of the library that version
runs on in `library`, and the arguments the program was started with in
`argv`. It then lets its devices go and stops. This file waits until the
program has ended, so no file is replaced under a program that is running,
and then:

1. Before anything changes, it refuses a folder it cannot write to, a clone
   of the repository with changes of its own to the program's files or not
   on the main branch, and a version that is not newer than the one in the
   folder.
2. It fetches the new version, changing nothing. A clone fetches the tag
   `v<new>` from its origin, which is the public repository, and a plain
   copy fetches the archive of that tag into a temporary folder and unpacks
   it there.
3. It installs the library that version runs on, first, with the same
   Python, unless the library is already at that version or newer, when it
   is left alone and nothing about it is put back later.
4. It puts the new version's files in place. A clone fast-forwards to the
   tag. A plain copy has every file of the archive copied over the folder,
   each file it replaces saved first to a backup folder beside the folder,
   and every file the archive does not have, recordings, exports and a
   person's own files among them, left alone.
5. It starts the new program on trial, with the arguments the program was
   started with, and waits up to `TRIAL_S` for it to answer at its own
   address as the version asked for. Once it has, the backup folder is
   removed and the new program runs on. If it has not, it is stopped.
6. Where a step failed, it starts the program that ran before, with its
   arguments. Either way it leaves the program it starts a note saying
   what happened, which the program reads as it starts, tells the page and
   deletes.

A step that fails puts back what the steps before it changed, so the
program that ran before starts again, with the library it ran on.

From before it changes anything until it starts a program, it marks the
folder as being updated, with a file in it that this process holds locked,
and takes the mark away whichever way the update ends. A program started on
a marked folder says the update is under way and ends, as this file starts
the program itself when it is done. A mark whose updater is no longer
running, so that nothing holds it, counts as gone, and the program that
finds it removes it.

It fetches only from the public repository and from PyPI, over HTTPS with
certificates checked. Its own command line can point it at another
repository, another index and another library, which its tests do, and the
program passes it no argument. It uses Python's standard library alone and
no shell, so it runs the same on Linux, macOS and Windows.
"""
from __future__ import annotations
import argparse, importlib.metadata, json, os, pathlib, re, shutil, stat, subprocess, sys, tempfile, time, \
    traceback, urllib.request, zipfile

#: The public repository the program is installed from, the one place its
#: files are fetched from.
REPOSITORY = "https://github.com/intomind/commandcenter"
#: PyPI, the one place its library is installed from.
PYPI = "https://pypi.org/simple"
#: The library the program runs on, as PyPI names it, and the extra the
#: program needs of it.
LIBRARY = "intomind"
EXTRA = "analysis"
#: The branch a clone is on to be updated.
BRANCH = "main"
#: The folder this file is in, the program's, which it updates.
HERE = pathlib.Path(__file__).resolve().parent
#: Where it leaves its note for the program it starts, beside the note the
#: program keeps of a device's update.
NOTE = pathlib.Path.home() / ".local" / "share" / "intomind" / "commandcenter-update.json"
#: The reasons an update fails for, as the program and the page name them.
REASONS = ("fetch", "library", "files", "start", "changed", "folder")
#: Where the program answers on this machine, which the new program on
#: trial answers at with its status, and how long it has to answer there as
#: the version asked for, in seconds.
ADDRESS = "http://127.0.0.1:8080"
TRIAL_S = 30
#: The file that marks the folder as being updated.
MARK = ".update-under-way"
#: The most an archive may hold once unpacked, in bytes, and how long a
#: fetch may wait for an answer, in seconds.
ARCHIVE_MOST = 512 * 1024 ** 2
FETCH_S = 120
#: The line of the program's hub.py that states its version.
_STATED = re.compile(r'^COMMAND_CENTER_VERSION = "([^"\n]*)"', re.M)


class Failed(Exception):
    """An update that stops, with its reason, one of REASONS."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def version_of(text) -> tuple | None:
    """A version as three numbers, to compare, or None for anything that is
    not three numbers in the digits 0 to 9."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text, re.ASCII) if isinstance(text, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def stated_version(hub_text: str) -> tuple | None:
    """The version a program's hub.py states in its COMMAND_CENTER_VERSION
    line, as three numbers, or None when it states none."""
    m = _STATED.search(hub_text)
    return version_of(m.group(1)) if m else None


def read_request(line: bytes) -> dict | None:
    """The program's request, from the first line of this process's input:
    exactly `new` and `library`, each a version of three numbers, and
    `argv`, a list of text. None for anything else."""
    try:
        d = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(d, dict) or set(d) != {"new", "library", "argv"}:
        return None
    if version_of(d["new"]) is None or version_of(d["library"]) is None:
        return None
    if not isinstance(d["argv"], list) or not all(isinstance(a, str) for a in d["argv"]):
        return None
    return d


def argv_of(line: bytes) -> list:
    """The arguments the program was started with, from its request, even
    one that is no request, so the program starts again as it was started.
    None given, or none that can be read, is no argument."""
    try:
        d = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return []
    argv = d.get("argv") if isinstance(d, dict) else None
    return list(argv) if isinstance(argv, list) and all(isinstance(a, str) for a in argv) else []


def passed_on(data: bytes) -> None:
    """Pass what git or pip said on to this process's error output, where
    the program's own output goes. Output that cannot be written is
    dropped, so a closed terminal never stops an update."""
    if not data:
        return
    try:
        sys.stderr.buffer.write(data)
        sys.stderr.flush()
    except (AttributeError, OSError, ValueError):
        pass


def trace() -> None:
    """Pass the error being handled on to this process's error output, as
    Python writes it. Where there is no such output, as under Windows'
    pythonw, it is dropped, so saying an error never stops what puts
    things back."""
    try:
        traceback.print_exc()
    except Exception:                                     # noqa: BLE001
        pass


def quiet_env() -> dict:
    """This process's environment, with git told never to ask for a
    password: the public repository needs none."""
    return dict(os.environ, GIT_TERMINAL_PROMPT="0")


def git(folder: pathlib.Path, *args) -> tuple[int, str]:
    """Run git in `folder` with `args`, and give back how it ended and what
    it wrote on its output. A computer with no git fails the fetch."""
    try:
        r = subprocess.run(["git", "-C", str(folder), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=quiet_env())
    except OSError:
        raise Failed("fetch") from None
    passed_on(r.stderr)
    return r.returncode, r.stdout.decode("utf-8", "replace")


def pip(*args) -> bool:
    """Run pip with this Python and `args`, and say whether it succeeded."""
    try:
        r = subprocess.run([sys.executable, "-m", "pip", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, env=quiet_env())
    except OSError:
        return False
    passed_on(r.stdout)
    return r.returncode == 0


def install_args(spec: str, index: str | None = None) -> list:
    """pip's arguments to install `spec`: from PyPI alone, or, for the
    tests, from the folder of built libraries `index` alone. pip's own
    settings, which could name another index, are not read."""
    where = ["--no-index", "--find-links", str(index)] if index else ["--index-url", PYPI]
    return ["install", "--isolated", "--disable-pip-version-check", "--no-input", *where, spec]


def installed(package: str) -> str | None:
    """The version of `package` this Python runs, or None with none."""
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def writable(folder: pathlib.Path) -> bool:
    """Whether a file can be made in `folder`, which is tried, the same way
    on every system."""
    try:
        fd, path = tempfile.mkstemp(dir=folder, prefix=".update-")
    except OSError:
        return False
    os.close(fd)
    try:
        os.unlink(path)
    except OSError:
        pass
    return True


def same_repository(a: str, b: str) -> bool:
    """Whether two addresses name the same repository, with or without a
    trailing slash or `.git`."""
    def plain(url):
        url = url.strip().rstrip("/")
        return (url[:-4] if url.endswith(".git") else url).rstrip("/").casefold()
    return plain(a) == plain(b)


def clone_refusal(folder: pathlib.Path, repository: str) -> str | None:
    """Why a clone is not updated, before anything changes: "changed" when
    its origin is not the repository, it is not on the main branch, or the
    program's files in it have changes of its own. None otherwise."""
    code, url = git(folder, "config", "--get", "remote.origin.url")
    if code != 0 or not same_repository(url, repository):
        return "changed"
    code, branch = git(folder, "symbolic-ref", "--quiet", "--short", "HEAD")
    if code != 0 or branch.strip() != BRANCH:
        return "changed"
    code, changes = git(folder, "status", "--porcelain", "--untracked-files=no")
    if code != 0 or changes.strip():
        return "changed"
    return None


def fetch_tag(folder: pathlib.Path, new: str) -> str:
    """Fetch the tag of `new` from the clone's origin, changing nothing but
    the tag, and give back its commit. The tag holds hub.py and
    web/index.html, and its hub.py states `new`. A clone whose own commits
    the tag does not hold has changes of its own."""
    tag = f"v{new}"
    code, _ = git(folder, "fetch", "origin", "tag", tag)
    if code != 0:
        raise Failed("fetch")
    code, commit = git(folder, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    commit = commit.strip()
    if code != 0 or not commit:
        raise Failed("fetch")
    code, text = git(folder, "show", f"{commit}:hub.py")
    if code != 0 or stated_version(text) != version_of(new):
        raise Failed("fetch")
    code, _ = git(folder, "cat-file", "-e", f"{commit}:web/index.html")
    if code != 0:
        raise Failed("fetch")
    code, _ = git(folder, "merge-base", "--is-ancestor", "HEAD", commit)
    if code == 1:
        raise Failed("changed")
    if code != 0:
        raise Failed("fetch")
    return commit


class Moved:
    """A clone moved on to the new version's commit, from the commit it was
    at, which it can be put back to."""

    def __init__(self, folder: pathlib.Path, was: str):
        self.folder, self.was = folder, was

    def put_back(self) -> bool:
        """Put the program's files back as they were at the commit the clone
        was at, which held no changes of its own to them, and say whether
        that was done."""
        code, _ = git(self.folder, "reset", "--hard", self.was)
        return code == 0

    def done(self) -> None:
        """A clone keeps nothing to remove."""


def fast_forward(folder: pathlib.Path, commit: str) -> Moved:
    """Move the clone on to `commit`, and give back how to put it back.
    When git cannot, what it changed of the program's files is put back,
    as the clone had no changes of its own to them, and the files fail."""
    code, head = git(folder, "rev-parse", "HEAD")
    was = head.strip()
    if code != 0 or not was:
        raise Failed("files")
    moved = Moved(folder, was)
    code, _ = git(folder, "merge", "--ff-only", commit)
    if code == 0:
        return moved
    _, now = git(folder, "rev-parse", "HEAD")
    _, changes = git(folder, "status", "--porcelain", "--untracked-files=no")
    if now.strip() != was or changes.strip():
        moved.put_back()
    raise Failed("files")


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """Follows a redirect from an address on HTTPS only to another on
    HTTPS."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url.lower().startswith("https:") and not newurl.lower().startswith("https:"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _parts(name: str) -> tuple:
    """The parts of a path an archive holds, or a failed fetch for one that
    could reach outside the folder it is unpacked in."""
    if not name or "\\" in name or ":" in name or name.startswith("/"):
        raise Failed("fetch")
    parts = tuple(p for p in name.split("/") if p not in ("", "."))
    if not parts or ".." in parts:
        raise Failed("fetch")
    return parts


def unpack(archive: pathlib.Path, into: pathlib.Path) -> tuple:
    """Unpack the archive into `into`, and give back the folder that holds
    the program, the archive's one top folder or else its top, with each
    file's mode as the archive states it, by its path in that folder. An
    archive that is not a zip, holds a link, a path that could reach
    outside `into`, or more than ARCHIVE_MOST unpacked fails the fetch."""
    modes = {}
    try:
        with zipfile.ZipFile(archive) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if not infos or sum(i.file_size for i in infos) > ARCHIVE_MOST:
                raise Failed("fetch")
            names = [_parts(i.filename) for i in infos]
            tops = {p[0] for p in names}
            strip = 1 if len(tops) == 1 and all(len(p) > 1 for p in names) else 0
            for info, parts in zip(infos, names):
                mode = info.external_attr >> 16 if info.create_system == 3 else 0
                if stat.S_ISLNK(mode):
                    raise Failed("fetch")
                dest = into.joinpath(*parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                if stat.S_IMODE(mode):
                    modes["/".join(parts[strip:])] = stat.S_IMODE(mode)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, ValueError, RuntimeError):
        raise Failed("fetch") from None
    root = into / next(iter(tops)) if strip else into
    return root, modes


def fetch_archive(repository: str, new: str, scratch: pathlib.Path) -> tuple:
    """Fetch the archive of the tag of `new` from the repository into
    `scratch`, unpacked there, and give back the folder that holds the
    program and each file's mode, as `unpack` gives them. It holds hub.py
    and web/index.html, and its hub.py states `new`."""
    url = f"{repository.rstrip('/')}/archive/refs/tags/v{new}.zip"
    archive = scratch / "archive.zip"
    try:
        with urllib.request.build_opener(_HttpsOnly).open(url, timeout=FETCH_S) as r, open(archive, "wb") as out:
            got = 0
            while chunk := r.read(1 << 16):
                got += len(chunk)
                if got > ARCHIVE_MOST:
                    raise Failed("fetch")
                out.write(chunk)
    except Failed:
        raise
    except Exception:                                     # noqa: BLE001
        raise Failed("fetch") from None
    root, modes = unpack(archive, scratch / "unpacked")
    hub_py, page = root / "hub.py", root / "web" / "index.html"
    try:
        states = stated_version(hub_py.read_text(encoding="utf-8")) if hub_py.is_file() else None
    except (OSError, UnicodeDecodeError):
        states = None
    if states != version_of(new) or not page.is_file():
        raise Failed("fetch")
    return root, modes


def _place(source: pathlib.Path, dest: pathlib.Path, mode: int) -> None:
    """Put a copy of `source` at `dest` with `mode`, written beside it first
    and then moved into its place, so `dest` is never half written."""
    fd, temp = tempfile.mkstemp(dir=dest.parent, prefix=".update-")
    try:
        with os.fdopen(fd, "wb") as out, open(source, "rb") as src:
            shutil.copyfileobj(src, out)
        os.chmod(temp, mode)
        os.replace(temp, dest)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


class Placed:
    """The files a plain copy's update put in place: the backup folder,
    beside the program's, that holds each file it replaced, those files,
    and the files and folders it made."""

    def __init__(self, folder: pathlib.Path, backup: pathlib.Path):
        self.folder, self.backup = folder, backup
        self.replaced, self.made, self.folders = [], [], []

    def put_back(self) -> bool:
        """Put every file replaced back from the backup, as it was, remove
        every file and folder made, and say whether all of it was put back.
        The backup folder is removed once it was, and kept where it holds a
        file that could not be put back."""
        whole = True
        for rel in reversed(self.replaced):
            saved, dest = self.backup / rel, self.folder / rel
            try:
                _place(saved, dest, stat.S_IMODE(saved.stat().st_mode))
                shutil.copystat(saved, dest)
            except OSError:
                trace()
                whole = False
        for rel in reversed(self.made):
            try:
                (self.folder / rel).unlink(missing_ok=True)
            except OSError:
                whole = False
        for where in reversed(self.folders):
            try:
                where.rmdir()
            except OSError:
                pass
        if whole:
            self.done()
        return whole

    def done(self) -> None:
        """Remove the backup folder, once nothing in it is needed."""
        shutil.rmtree(self.backup, ignore_errors=True)


def copy_over(root: pathlib.Path, modes: dict, folder: pathlib.Path) -> Placed:
    """Copy every file under `root` over `folder`, and give back what was
    put in place. Each file replaced is saved first to the backup folder,
    made beside `folder`, keeps its own mode unless the archive states one,
    and a file the archive does not have is left alone. When a file cannot
    be put in place, what was put in place is put back, and the files
    fail."""
    try:
        placed = Placed(folder, pathlib.Path(tempfile.mkdtemp(prefix=f"{folder.name}.update-backup-",
                                                              dir=folder.parent)))
    except OSError:
        raise Failed("files") from None
    backup, replaced, made, folders = placed.backup, placed.replaced, placed.made, placed.folders
    try:
        for source in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = source.relative_to(root)
            dest = folder / rel
            for parent in reversed(rel.parents[:-1]):
                where = folder / parent
                if not where.exists():
                    where.mkdir()
                    folders.append(where)
            mode = modes.get(rel.as_posix())
            # A file counts as replaced or made once it is in place: one
            # that could not be put there is as it was.
            if dest.exists() or dest.is_symlink():
                if not dest.is_file() or dest.is_symlink():
                    raise Failed("files")
                saved = backup / rel
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, saved)
                _place(source, dest, mode or stat.S_IMODE(dest.stat().st_mode))
                replaced.append(rel)
            else:
                _place(source, dest, mode or 0o644)
                made.append(rel)
    except Exception:                                     # noqa: BLE001
        trace()
        placed.put_back()
        raise Failed("files") from None
    return placed


def restore_library(was: str | None, package: str, index: str | None) -> None:
    """Install again the library version this Python ran before, or, where
    it ran none, uninstall the one installed."""
    if was is not None:
        pip(*install_args(f"{package}[{EXTRA}]=={was}", index))
    else:
        pip("uninstall", "--isolated", "--disable-pip-version-check", "--no-input", "--yes", package)


#: What follows a version's numbers when it is a release before them, as
#: Python's packaging spells one: an alpha, a beta, a release candidate or
#: a development release, as in 1.4.4rc1 or 1.4.4.dev1.
_PRE_RELEASE = re.compile(r"[-_.]?(?:a|b|c|rc|alpha|beta|pre|preview|dev)(?![a-z])", re.IGNORECASE)


def at_least(installed_version: str | None, wanted: str) -> bool:
    """Whether the library this Python runs is at the version wanted or
    newer, by its numbers, as the program's own check of the library
    compares them: one whose numbers are above the wanted ones is newer
    whatever follows them, and one whose numbers equal them is older where
    what follows marks a release before them, as in 1.4.4rc1. One that
    states no numbers is not."""
    m = re.match(r"(\d+(?:\.\d+)*)(.*)$", installed_version, re.ASCII | re.DOTALL) \
        if isinstance(installed_version, str) else None
    if not m:
        return False
    mine, want = [int(x) for x in m.group(1).split(".")], [int(x) for x in wanted.split(".")]
    width = max(len(mine), len(want))
    mine, want = mine + [0] * (width - len(mine)), want + [0] * (width - len(want))
    return mine > want or mine == want and not _PRE_RELEASE.match(m.group(2))


def _lock(fd: int) -> bool:
    """Take the lock on the open file `fd` without waiting, and say whether
    it was taken: the system's own lock, which goes with the process that
    holds it however that process ends."""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fd: int) -> None:
    """Let go of the lock `_lock` took on `fd`."""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def mark(folder: pathlib.Path) -> int:
    """Mark `folder` as being updated: the file MARK in it, holding this
    process's id, locked by this process, and give back the file, held
    open. A folder whose mark cannot be made or is held by another updater
    cannot be written to."""
    try:
        fd = os.open(folder / MARK, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    except OSError:
        raise Failed("folder") from None
    if not _lock(fd):
        os.close(fd)
        raise Failed("folder")
    try:
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
    except OSError:
        pass
    return fd


def unmark(folder: pathlib.Path, fd: int) -> None:
    """Take the mark `mark` made away: let go of its lock and remove it."""
    _unlock(fd)
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        (folder / MARK).unlink()
    except OSError:
        pass


def marked(folder: pathlib.Path) -> bool:
    """Whether `folder` is being updated: its mark is there and a running
    updater holds it. A mark nothing holds, left by an updater that is no
    longer running, counts as gone."""
    try:
        fd = os.open(folder / MARK, os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        if _lock(fd):
            _unlock(fd)
            return False
        return True
    finally:
        os.close(fd)


def under_way(folder: pathlib.Path) -> bool:
    """Whether `folder` is being updated now: its mark is held by a running
    updater. A mark nothing holds, left by an updater that is no longer
    running, is removed, under its own lock where the system allows a file
    held open to be removed, so a mark an updater has just made is never
    taken for it."""
    path = folder / MARK
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        if not _lock(fd):
            return True
        if os.name != "nt":
            try:
                path.unlink()
            except OSError:
                pass
        _unlock(fd)
    finally:
        os.close(fd)
    if os.name == "nt":
        try:
            path.unlink()
        except OSError:
            pass
    return False


def answers(address: str, new: str, proc, seconds: float = TRIAL_S) -> bool:
    """Whether the program `proc` answers at `address` within `seconds`,
    with its status, as the version `new`. A program that ends, or that
    answers as another version, does not. The question goes straight to
    the address, never through a proxy."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if proc.poll() is not None:
            return False
        try:
            with opener.open(address.rstrip("/") + "/api/status", timeout=2) as r:
                status = json.loads(r.read().decode("utf-8"))
            program = status.get("program") if isinstance(status, dict) else None
            return isinstance(program, dict) and program.get("version") == new
        except Exception:                                 # noqa: BLE001
            time.sleep(0.25)
    return False


def stop(proc) -> None:
    """Stop the program `proc`, and wait until it has ended."""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(10)
    except Exception:                                     # noqa: BLE001
        try:
            proc.kill()
            proc.wait(10)
        except Exception:                                 # noqa: BLE001
            trace()


def update(folder: pathlib.Path, request: dict, repository: str = REPOSITORY, index: str | None = None,
           package: str = LIBRARY, address: str = ADDRESS) -> bool:
    """Update the program in `folder` to the version `request` names, leave
    the program a note of what happened, and say whether a program it
    started runs: the new one, which answered on trial. Where none does,
    the program that ran before is to be started."""
    new, library, argv = request["new"], request["library"], request["argv"]

    def end(result, reason=None):
        leave_note(folder, dict(result=result, reason=reason))
        return False

    # 1. Before anything changes.
    if not writable(folder):
        return end("failed", "folder")
    clone = (folder / ".git").exists()
    try:
        if clone and (why := clone_refusal(folder, repository)):
            return end("failed", why)
    except Failed as e:
        return end("failed", e.reason)
    try:
        mine = stated_version((folder / "hub.py").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        mine = None
    if mine is None:
        return end("failed", "changed")
    if version_of(new) <= mine:
        # Nothing is fetched or installed: the program that starts is the
        # one the folder holds, which is the version it states.
        return end("done")
    try:
        held = mark(folder)
    except Failed as e:
        return end("failed", e.reason)

    scratch = None
    try:
        # 2. Fetch, changing nothing.
        try:
            if clone:
                commit = fetch_tag(folder, new)
            else:
                scratch = pathlib.Path(tempfile.mkdtemp(prefix="commandcenter-update-"))
                root, modes = fetch_archive(repository, new, scratch)
        except Failed as e:
            return end("failed", e.reason)
        except Exception:                                 # noqa: BLE001
            trace()
            return end("failed", "fetch")
        # 3. The library first, unless it is already at the version named
        # or newer. pip puts back the version it replaces when it cannot
        # install the new one.
        was = installed(package)
        changed_library = not at_least(was, library)
        if changed_library:
            try:
                if not pip(*install_args(f"{package}[{EXTRA}]=={library}", index)):
                    return end("failed", "library")
            except Exception:                             # noqa: BLE001
                trace()
                restore_library(was, package, index)
                return end("failed", "library")
        # 4. Then the program's files.
        try:
            placed = fast_forward(folder, commit) if clone else copy_over(root, modes, folder)
        except Exception as e:                            # noqa: BLE001
            if not isinstance(e, Failed):
                trace()
            if changed_library:
                restore_library(was, package, index)
            return end("failed", "files")
        # 5. The new program on trial, with the mark taken away first, and
        # the note it reads as it starts.
        unmark(folder, held)
        held = None
        leave_note(folder, dict(result="done"))
        try:
            proc = subprocess.Popen([sys.executable, str(folder / "hub.py"), *argv], stdin=subprocess.DEVNULL)
        except OSError:
            trace()
            proc = None
        try:
            answered = proc is not None and answers(address, new, proc)
        except Exception:                                 # noqa: BLE001
            trace()
            answered = False
        if answered:
            placed.done()
            return True
        stop(proc)
        try:
            held = mark(folder)
        except Failed:
            held = None
        placed.put_back()
        if changed_library:
            restore_library(was, package, index)
        return end("failed", "start")
    finally:
        if held is not None:
            unmark(folder, held)
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


def leave_note(folder: pathlib.Path, outcome: dict) -> None:
    """Leave the program in `folder` its note, written whole or not at all.
    Where it cannot be written, the program starts with none."""
    note = dict(folder=str(folder), result=outcome["result"], reason=outcome.get("reason"))
    try:
        NOTE.parent.mkdir(parents=True, exist_ok=True)
        temp = NOTE.with_name(NOTE.name + ".new")
        temp.write_text(json.dumps(note), encoding="utf-8")
        os.replace(temp, NOTE)
    except OSError:
        trace()


def forget_note(folder: pathlib.Path) -> None:
    """Remove a note left for the program in `folder` before, so the
    program starts with this update's note or none."""
    try:
        if json.loads(NOTE.read_text(encoding="utf-8")).get("folder") == str(folder):
            NOTE.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def start_program(folder: pathlib.Path, argv: list) -> None:
    """Start the program in `folder` with this Python and the arguments it
    was started with, in the folder it was started in, and leave it
    running."""
    try:
        subprocess.Popen([sys.executable, str(folder / "hub.py"), *argv], stdin=subprocess.DEVNULL)
    except OSError:
        trace()


def parse_args(argv=None):
    """The command line, which only the tests give: another repository,
    another index of built libraries, another library, and the address the
    new program answers at on trial. None when it cannot be read, and then
    nothing is fetched."""
    p = argparse.ArgumentParser(prog="update.py", add_help=False)
    p.add_argument("--repository", default=REPOSITORY)
    p.add_argument("--index", default=None)
    p.add_argument("--package", default=LIBRARY)
    p.add_argument("--address", default=ADDRESS)
    try:
        return p.parse_args(argv)
    except SystemExit:
        return None


def main(argv=None) -> int:
    """Read the program's request, wait for the program to end, update, and
    start the program that ran before again where no new one runs."""
    args = parse_args(argv)
    source = sys.stdin.buffer
    line = source.readline()
    request = read_request(line)
    # The program keeps this process's input open until it has ended.
    while source.read(1 << 16):
        pass
    # A note left for this folder before is of an update before this one.
    forget_note(HERE)
    running = False
    if request is not None and args is not None:
        # Each step says why it failed. What no step foresaw leaves no
        # note, as its reason is not known, and the program starts all the
        # same.
        try:
            running = update(HERE, request, args.repository, args.index, args.package, args.address)
        except Exception:                                 # noqa: BLE001
            trace()
    if not running:
        start_program(HERE, argv_of(line))
    return 0


if __name__ == "__main__":
    sys.exit(main())
