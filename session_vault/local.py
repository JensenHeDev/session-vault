"""The only persistent writes: private application state and explicitly saved reports."""
from datetime import datetime
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
from threading import Lock

from .projects import digest
from .snapshot import check_parents, linked


def local_path(path):
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("\\\\", "//")):
        raise ValueError("invalid local path")
    if os.name == "nt":
        import ctypes
        if (len(path.drive) != 2 or ":" in str(path)[2:]
                or any(part.endswith((" ", ".")) or Path(part).is_reserved() for part in path.parts[1:])
                or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3):
            raise ValueError("not a fixed local disk")
    return path


def directory(value):
    """Accept an existing local directory, never a URL, file, share, device or link."""
    if not value or "\x00" in value or value.startswith(("\\\\", "//")):
        raise ValueError("invalid folder")
    path = local_path(Path(value))
    check_parents(path)
    info = path.lstat()
    if linked(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("not a local directory")
    return path


def reveal(value):
    path = directory(value)
    if os.name == "nt":
        os.startfile(str(path), "explore")
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def incident(row, revision):
    fields = ("id", "state", "last", "turns", "calls", "errors", "used", "compactions")
    return digest("|".join([*(str(row[k]) for k in fields), revision]))


def app_home():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "SessionVault"
    return Path.home() / ".local" / "state" / "session-vault"


def marker_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if linked(info) or not stat.S_ISREG(info.st_mode) or info.st_size or info.st_nlink != 1:
        raise ValueError("invalid marker")
    return True


class LocalState:
    def __init__(self, roots, home=None, demo=False):
        self.home = home or app_home()
        self.demo = demo
        self.guard = Lock()
        self.roots = roots
        self.ignored = set()
        self.unavailable = False
        self.reload()

    def reload(self):
        if self.demo:
            return
        with self.guard:
            ignored = set()
            self.unavailable = False
            try:
                folder = self.folder("reviewed", create=False)
                for path in folder.iterdir():
                    if re.fullmatch(r"[0-9a-f]{20}\.ack", path.name):
                        try:
                            if marker_file(path):
                                ignored.add(path.stem)
                        except (OSError, ValueError):
                            self.unavailable = True
            except FileNotFoundError:
                pass
            except (OSError, RuntimeError, ValueError):
                self.unavailable = True
            self.ignored = ignored

    def isolated(self, path):
        # Compare both lexical and resolved paths (including short names on Windows).
        # Never resolve a network/device root or create a component to test access.
        local_path(path)
        try:
            targets = {path, path.resolve()}
            for source in self.roots:
                base = local_path(Path(os.path.abspath(source.root)).parent)
                for blocked in {base, base.resolve(), source.root.resolve()}:
                    if any(t.is_relative_to(blocked) or blocked.is_relative_to(t) for t in targets):
                        raise ValueError("unsafe state folder")
        except RuntimeError:
            raise ValueError("invalid state path") from None

    def folder(self, name, create=True):
        if name not in ("reviewed", "exports"):
            raise ValueError("unsafe state folder")
        path = self.home / name
        self.isolated(path)
        # Validate every existing component before creating any missing one.
        missing = []
        ancestor = path
        while True:
            try:
                directory(str(ancestor))
                break
            except FileNotFoundError:
                if not create or ancestor == ancestor.parent:
                    raise
                missing.append(ancestor)
                ancestor = ancestor.parent
        for item in reversed(missing):
            directory(str(item.parent))
            item.mkdir(mode=0o700, exist_ok=True)
            directory(str(item))
        if missing:
            self.isolated(path)
        return path

    def review(self, token, ignore):
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{20}", token):
            raise ValueError("invalid incident")
        with self.guard:
            if not self.demo:
                marker = self.folder("reviewed") / (token + ".ack")
                if ignore:
                    try:
                        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                        os.close(fd)
                    except FileExistsError:
                        if not marker_file(marker):
                            raise OSError("marker changed") from None
                elif marker_file(marker):
                    marker.unlink(missing_ok=True)
            if ignore:
                self.ignored.add(token)
            else:
                self.ignored.discard(token)

    def save(self, markdown, share):
        folder = self.folder("exports")
        name = "{}-{}-{}.md".format("share" if share else "local",
                                     datetime.now().strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3))
        path = folder / name
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(markdown)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return name
