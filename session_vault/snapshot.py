"""Read SQLite without creating locks, journals, shared memory or temporary files."""
from contextlib import contextmanager
import os
import sqlite3
import stat
import struct


def sidecar(path, suffix):
    return path.with_name(path.name + suffix)


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                             & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def check_parents(path):
    # Do not descend into links, junctions or other reparse points.
    for parent in reversed(path.absolute().parents):
        if linked(parent.lstat()):
            raise OSError("linked parent")


def signature(info):
    if linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("not a regular file")
    return info.st_size, info.st_mtime_ns, info.st_ino


def file_info(path):
    return signature(path.lstat())


@contextmanager
def checked_reader(path):
    check_parents(path)
    before = file_info(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if signature(os.fstat(stream.fileno())) != before:
            raise OSError("source replaced")
        yield stream
        check_parents(path)
        if signature(os.fstat(stream.fileno())) != before or file_info(path) != before:
            raise OSError("source changed")


def version(path):
    main = file_info(path)
    extra = []
    if path.suffix.lower() == ".db":
        for suffix in ("-wal", "-journal"):
            other = sidecar(path, suffix)
            try:
                extra.append(file_info(other))
            except FileNotFoundError:
                extra.append((0, 0, 0))
    return (main, *extra)


def checksum(data, endian, pair=(0, 0)):
    # SQLite file format §4.2. Never apply a torn or recycled WAL frame.
    a, b = pair
    for x, y in struct.iter_unpack(endian + "II", data):
        a = (a + x + b) & 0xffffffff
        b = (b + y + a) & 0xffffffff
    return a, b


def wal_image(path, size, wal_size):
    maximum = 128 * 1024**2
    if size + wal_size > maximum:
        raise ValueError("live snapshot too large")
    with checked_reader(path) as stream:
        image = bytearray(size)
        if stream.readinto(image) != size:
            raise ValueError("incomplete main database")
    with checked_reader(sidecar(path, "-wal")) as stream:
        header = stream.read(32)
        if len(header) != 32:
            raise ValueError("incomplete WAL")
        magic, fmt, page = struct.unpack_from(">III", header)
        endian = {0x377f0682: "<", 0x377f0683: ">"}.get(magic)
        if not endian or fmt != 3007000 or not 512 <= page <= 65536 or page & (page - 1):
            raise ValueError("unknown WAL format")
        if (wal_size - 32) % (page + 24):
            raise ValueError("incomplete WAL frame")
        if image and (len(image) % page or int.from_bytes(image[16:18], "big") !=
                      (1 if page == 65536 else page)):
            raise ValueError("page sizes disagree")
        pair = checksum(header[:24], endian)
        if pair != struct.unpack_from(">II", header, 24):
            raise ValueError("incomplete WAL header")
        pending = {}
        for _ in range((wal_size - 32) // (page + 24)):
            frame = stream.read(24 + page)
            if len(frame) != 24 + page:
                raise ValueError("incomplete WAL frame")
            if frame[8:16] != header[16:24]:
                break  # preallocated tail from an earlier WAL generation
            pair = checksum(frame[24:], endian, checksum(frame[:8], endian, pair))
            if pair != struct.unpack_from(">II", frame, 16):
                raise ValueError("torn WAL frame")
            index, commit = struct.unpack_from(">II", frame)
            if not index or max(index, commit) * page > maximum:
                raise ValueError("invalid page")
            pending[index] = frame[24:]
            if commit:
                end = commit * page
                if end > len(image):
                    image.extend(bytes(end - len(image)))
                del image[end:]
                for idx, data in pending.items():
                    if idx <= commit:
                        image[(idx - 1) * page:idx * page] = data
                pending.clear()
    if image[:16] != b"SQLite format 3\0":
        raise ValueError("not SQLite")
    # Only the private in-memory copy is changed. deserialize cannot open a WAL.
    image[18:20] = b"\1\1"
    return image


@contextmanager
def readonly_db(path, signature):
    main, wal, journal = signature
    if journal[0]:
        raise OSError("journal active")
    if wal[0]:
        image = wal_image(path, main[0], wal[0])
    else:
        if not 100 <= main[0] <= 256 * 1024**2:
            raise ValueError("unsupported snapshot size")
        with checked_reader(path) as stream:
            image = bytearray(main[0])
            if stream.readinto(image) != main[0] or image[:16] != b"SQLite format 3\0":
                raise ValueError("incomplete main database")
        image[18:20] = b"\1\1"
    # SQLite never receives an external filename, even for a checkpointed database.
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(image)
        del image
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA query_only=ON")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 * 1024**2)
        yield conn
        if version(path) != signature:
            raise OSError("snapshot changed")
    finally:
        conn.close()
