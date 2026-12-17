"""File-system side of pyWinLin: which paths may be touched, listings, uploads, zips.

Everything here works on absolute server paths. A path is allowed when it lies
under one of the *roots* (lexically, after normalising ``..``; symlinks inside a
root are followed, as in a shell) and none of its parts is on the deny list
(``.ssh``, ``.gnupg`` and the GUI hub's password files by default).
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import time
import zipfile
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

#: Never shown or touched, wherever they are (path parts / tails).
DEFAULT_DENY = (".ssh", ".gnupg", ".aws", ".netrc", ".config/guihub", ".config/pyWinLin",
                ".local/state/guihub")
#: Unfinished uploads are kept as ``.<name>.<size>.winlin-part`` beside the target.
PART_RE = re.compile(r"^\..+\.\d+\.winlin-part$")
COPY_BUF = 1 << 20


class Denied(Exception):
    """A path outside the roots, on the deny list, or an unsafe name."""


def default_roots() -> List[str]:
    return [str(Path.home())]


class Space:
    """The part of the file system pyWinLin may show and change."""

    def __init__(self, roots: Iterable[str], deny: Iterable[str] = DEFAULT_DENY):
        self.roots = []
        for r in roots:
            r = os.path.normpath(os.path.abspath(os.path.expanduser(str(r))))
            if r not in self.roots:
                self.roots.append(r)
        if not self.roots:
            raise ValueError("pyWinLin needs at least one root folder")
        self.deny = [tuple(p for p in d.strip("/").split("/") if p) for d in deny if d.strip("/")]

    # ------------------------------------------------------------------ path checks
    def check(self, path: str) -> str:
        """The normalised absolute path, or :class:`Denied`."""
        if not path or "\x00" in path:
            raise Denied("empty path")
        p = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
        if not any(p == r or p.startswith(r.rstrip("/") + "/") for r in self.roots):
            raise Denied(f"{p} is outside the allowed folders")
        if self.is_denied(p):
            raise Denied(f"{p} is private")
        return p

    def is_denied(self, path: str) -> bool:
        parts = tuple(p for p in path.split("/") if p)
        for d in self.deny:
            n = len(d)
            for i in range(len(parts) - n + 1):
                if parts[i:i + n] == d:
                    return True
        return False

    @staticmethod
    def safe_name(name: str) -> str:
        """One path component typed by a user (a new folder, a rename)."""
        name = (name or "").strip()
        if not name or name in (".", "..") or "/" in name or "\x00" in name or len(name.encode()) > 255:
            raise Denied(f"not a valid name: {name!r}")
        return name

    def join_rel(self, base: str, rel: str) -> str:
        """*base* + a relative path sent by the browser (a folder upload), checked part by part."""
        rel = (rel or "").replace("\\", "/")
        parts = [p for p in rel.split("/") if p]
        if not parts:
            raise Denied("empty relative path")
        for p in parts:
            self.safe_name(p)
        return self.check(os.path.join(base, *parts))

    # ------------------------------------------------------------------ reading
    def roots_info(self) -> List[dict]:
        out = []
        for r in self.roots:
            try:
                du = shutil.disk_usage(r)
                out.append({"path": r, "free": du.free, "total": du.total})
            except OSError:
                out.append({"path": r, "free": None, "total": None})
        return out

    def listing(self, path: str) -> dict:
        p = self.check(path)
        if not os.path.isdir(p):
            raise NotADirectoryError(p)
        entries = []
        with os.scandir(p) as it:
            for e in it:
                if PART_RE.match(e.name) or self.is_denied(os.path.join(p, e.name)):
                    continue
                entries.append(entry_info(e))
        try:
            du = shutil.disk_usage(p)
            free, total = du.free, du.total
        except OSError:
            free = total = None
        parent = os.path.dirname(p)
        try:
            self.check(parent)
            if parent == p:
                parent = None
        except Denied:
            parent = None
        return {"path": p, "parent": parent, "entries": entries, "free": free, "total": total,
                "writable": os.access(p, os.W_OK)}

    def tree(self, path: str, limit: int = 200_000) -> dict:
        """Every file (and empty folder) under *path*, relative to its parent: for downloads."""
        p = self.check(path)
        base = os.path.dirname(p)
        files, dirs, total = [], [], 0
        if os.path.isfile(p):
            st = os.stat(p)
            return {"base": base, "files": [{"rel": os.path.basename(p), "size": st.st_size,
                                             "mtime": st.st_mtime}], "dirs": [], "bytes": st.st_size}
        for root, dnames, fnames in os.walk(p, followlinks=False):
            dnames[:] = sorted(d for d in dnames if not self.is_denied(os.path.join(root, d)))
            rel_root = os.path.relpath(root, base)
            if not dnames and not fnames:
                dirs.append(rel_root)
            for f in sorted(fnames):
                full = os.path.join(root, f)
                if PART_RE.match(f) or self.is_denied(full):
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                files.append({"rel": os.path.join(rel_root, f), "size": st.st_size, "mtime": st.st_mtime})
                total += st.st_size
                if len(files) > limit:
                    raise ValueError(f"more than {limit} files under {p}; download a smaller folder")
        return {"base": base, "files": files, "dirs": dirs, "bytes": total}

    def usage(self, path: str, budget_s: float = 20.0) -> dict:
        """Files, folders and bytes under *path* (stops after *budget_s*: ``complete`` false)."""
        p = self.check(path)
        t0, nfiles, ndirs, nbytes = time.time(), 0, 0, 0
        for root, dnames, fnames in os.walk(p):
            ndirs += len(dnames)
            for f in fnames:
                try:
                    nbytes += os.lstat(os.path.join(root, f)).st_size
                    nfiles += 1
                except OSError:
                    pass
            if time.time() - t0 > budget_s:
                return {"files": nfiles, "dirs": ndirs, "bytes": nbytes, "complete": False}
        return {"files": nfiles, "dirs": ndirs, "bytes": nbytes, "complete": True}

    # ------------------------------------------------------------------ changing
    def mkdir(self, parent: str, name: str) -> str:
        p = self.check(os.path.join(self.check(parent), self.safe_name(name)))
        os.makedirs(p, exist_ok=False)
        return p

    def mkdirs_rel(self, base: str, rel: str) -> str:
        p = self.join_rel(self.check(base), rel)
        os.makedirs(p, exist_ok=True)
        return p

    def rename(self, path: str, new_name: str) -> str:
        p = self.check(path)
        q = self.check(os.path.join(os.path.dirname(p), self.safe_name(new_name)))
        if os.path.lexists(q):
            raise FileExistsError(f"{q} already exists")
        os.rename(p, q)
        return q

    def move(self, paths: List[str], dest: str) -> List[str]:
        d = self.check(dest)
        if not os.path.isdir(d):
            raise NotADirectoryError(d)
        moved = []
        for path in paths:
            p = self.check(path)
            q = self.check(os.path.join(d, os.path.basename(p)))
            if p == q:
                continue
            if d == p or d.startswith(p.rstrip("/") + "/"):
                raise Denied(f"cannot move {p} into itself")
            if os.path.lexists(q):
                raise FileExistsError(f"{q} already exists")
            shutil.move(p, q)
            moved.append(q)
        return moved

    def delete(self, paths: List[str]) -> int:
        n = 0
        for path in paths:
            p = self.check(path)
            if p in self.roots:
                raise Denied(f"{p} is a root folder; it cannot be deleted here")
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            else:
                os.unlink(p)
            n += 1
        return n

    # ------------------------------------------------------------------ uploads
    def upload_target(self, folder: str, rel: str) -> str:
        return self.join_rel(self.check(folder), rel)

    @staticmethod
    def part_path(target: str, size: int) -> str:
        d, n = os.path.split(target)
        return os.path.join(d, f".{n}.{int(size)}.winlin-part")

    def upload_init(self, folder: str, rel: str, size: int, mtime: Optional[float],
                    policy: str) -> dict:
        """Prepare one file. *policy* for an existing target: overwrite, skip, skip_same, rename.

        Returns ``{"action": "skip"|"upload", "path", "offset"}``; *offset* > 0 when an
        unfinished upload of the same file (same size) is resumed.
        """
        if size < 0:
            raise ValueError("negative size")
        target = self.upload_target(folder, rel)
        if os.path.isdir(target):
            raise IsADirectoryError(f"{target} is a folder")
        if os.path.lexists(target):
            if policy == "skip":
                return {"action": "skip", "path": target, "offset": 0, "why": "exists"}
            elif policy == "skip_same":
                st = os.stat(target)
                if st.st_size == size and (mtime is None or abs(st.st_mtime - mtime) < 2.5):
                    return {"action": "skip", "path": target, "offset": 0, "why": "identical"}
            elif policy == "rename":
                target = self.free_name(target)
            elif policy != "overwrite":
                raise ValueError(f"unknown policy {policy!r}")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        part = self.part_path(target, size)
        offset = os.path.getsize(part) if os.path.exists(part) else 0
        if offset > size:
            os.unlink(part)
            offset = 0
        if not os.path.exists(part):
            open(part, "wb").close()
        return {"action": "upload", "path": target, "offset": offset}

    def free_name(self, target: str) -> str:
        d, n = os.path.split(target)
        stem, ext = os.path.splitext(n)
        for i in range(1, 10_000):
            q = os.path.join(d, f"{stem} ({i}){ext}")
            if not os.path.lexists(q):
                return self.check(q)
        raise FileExistsError(target)

    def upload_chunk(self, target: str, size: int, offset: int, stream, length: int) -> int:
        """Write *length* bytes from *stream* at *offset*; returns the new size of the part file.

        The part must be exactly *offset* long (else :class:`OffsetMismatch`): a chunk
        that was cut half-way is simply resent from where the part file ends.
        """
        target = self.check(target)
        part = self.part_path(target, size)
        if not os.path.exists(part):
            raise FileNotFoundError("no upload in progress for this file; start it again")
        have = os.path.getsize(part)
        if have != offset:
            raise OffsetMismatch(have)
        if offset + length > size:
            raise ValueError("chunk runs past the end of the file")
        left = length
        with open(part, "r+b") as f:
            f.seek(offset)
            while left > 0:
                buf = stream.read(min(COPY_BUF, left))
                if not buf:
                    break
                f.write(buf)
                left -= len(buf)
        return os.path.getsize(part)

    def upload_finish(self, target: str, size: int, mtime: Optional[float]) -> dict:
        target = self.check(target)
        part = self.part_path(target, size)
        have = os.path.getsize(part)
        if have != size:
            raise OffsetMismatch(have)
        os.replace(part, target)
        if mtime:
            try:
                os.utime(target, (time.time(), float(mtime)))
            except (OSError, ValueError, OverflowError):
                pass
        return {"path": target, "size": size}

    def upload_status(self, target: str, size: int) -> int:
        """How many bytes of an unfinished upload the server holds (-1: none)."""
        part = self.part_path(self.check(target), size)
        return os.path.getsize(part) if os.path.exists(part) else -1

    def upload_cancel(self, target: str, size: int) -> None:
        part = self.part_path(self.check(target), size)
        if os.path.exists(part):
            os.unlink(part)


class OffsetMismatch(Exception):
    def __init__(self, have: int):
        super().__init__(f"the server has {have} bytes of this file")
        self.have = have


def entry_info(e: os.DirEntry) -> dict:
    try:
        link = e.is_symlink()
        st = e.stat(follow_symlinks=True)
        kind = "dir" if stat.S_ISDIR(st.st_mode) else "file"
        return {"name": e.name, "type": kind, "link": link, "size": st.st_size if kind == "file" else None,
                "mtime": st.st_mtime}
    except OSError:
        return {"name": e.name, "type": "broken", "link": True, "size": None, "mtime": None}


# ---------------------------------------------------------------------- zip streaming
class _Sink:
    """A write-only, unseekable buffer: zipfile writes into it, the generator drains it."""

    def __init__(self):
        self.buf: List[bytes] = []
        self.pos = 0

    def write(self, b) -> int:
        b = bytes(b)
        self.buf.append(b)
        self.pos += len(b)
        return len(b)

    def flush(self) -> None:
        pass

    def drain(self) -> bytes:
        out = b"".join(self.buf)
        self.buf.clear()
        return out


def _zip_time(mtime: float) -> Tuple[int, int, int, int, int, int]:
    t = time.localtime(max(mtime, 315532800 + 86400))   # zip cannot hold dates before 1980
    return t[:6]


def zip_stream(space: Space, paths: List[str]) -> Iterator[bytes]:
    """A stored (uncompressed, zip64) zip of *paths*, produced piece by piece."""
    sink = _Sink()
    zf = zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True)
    for path in paths:
        t = space.tree(path)
        for d in t["dirs"]:
            zi = zipfile.ZipInfo(d.rstrip("/") + "/", _zip_time(time.time()))
            zi.external_attr = (0o40755 << 16) | 0x10
            zf.writestr(zi, b"")
            yield sink.drain()
        for f in t["files"]:
            full = os.path.join(t["base"], f["rel"])
            zi = zipfile.ZipInfo(f["rel"], _zip_time(f["mtime"]))
            zi.external_attr = 0o644 << 16
            zi.compress_type = zipfile.ZIP_STORED
            try:
                src = open(full, "rb")
            except OSError:
                continue
            with src, zf.open(zi, "w", force_zip64=True) as dst:
                while True:
                    b = src.read(COPY_BUF)
                    if not b:
                        break
                    dst.write(b)
                    if sink.pos and len(sink.buf) >= 4:
                        yield sink.drain()
            yield sink.drain()
    zf.close()
    yield sink.drain()
