import os
import re
import stat
from pathlib import Path

win32file = None
if os.name == "nt":
    try:
        import msvcrt
        import pywintypes
        import win32con
        import win32file
    except ImportError:
        pass

import jobs

MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
}


def matches(mime, header):
    if mime == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if mime == "image/webp":
        return header.startswith(b"RIFF") and header[8:12] == b"WEBP"
    if mime == "image/gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    if mime == "video/webm":
        return header.startswith(b"\x1aE\xdf\xa3")
    return header[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free")


def open_media(raw):
    if not raw or len(raw) > 500 or any(ord(c) < 32 for c in raw):
        raise ValueError
    path = Path(raw)
    if not path.is_absolute() or not path.is_relative_to(jobs.ROOT):
        raise ValueError
    if any(part in ("", ".", "..") for part in raw.replace("\\", "/").split("/")[1:]):
        raise ValueError
    if any(
        part.startswith(".")
        or part.endswith((" ", "."))
        or "~" in part
        or ":" in part
        or Path(part).is_reserved()
        for part in path.relative_to(jobs.ROOT).parts
    ):
        raise ValueError
    mime = MIME.get(path.suffix.lower())
    if not mime:
        raise ValueError
    jobs.allowed(str(path.parent))
    stream = open_regular(path)
    try:
        if not matches(mime, stream.read(16)):
            raise ValueError
        stream.seek(0)
        return stream, mime, os.fstat(stream.fileno()).st_size
    except Exception:
        stream.close()
        raise


def open_regular(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise PermissionError

    # Validate and stream the very same handle, even if the path changes between checks.
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    elif win32file is None:
        # Retain the identity and link checks below even on a minimal Windows install.
        fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    else:
        try:
            handle = win32file.CreateFile(
                str(path),
                win32con.GENERIC_READ,
                win32con.FILE_SHARE_READ,
                None,
                win32con.OPEN_EXISTING,
                win32file.FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            try:
                final = Path(win32file.GetFinalPathNameByHandle(handle, 0).removeprefix("\\\\?\\"))
                if final != path:
                    raise PermissionError
                fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
                handle.Detach()
            finally:
                if int(handle):
                    handle.Close()
        except pywintypes.error as exc:
            raise OSError from exc
    stream = os.fdopen(fd, "rb")
    try:
        actual = os.fstat(fd)
        if (
            not stat.S_ISREG(actual.st_mode)
            or actual.st_nlink != 1
            or not os.path.samestat(info, actual)
            or path.resolve(strict=True) != path
        ):
            raise PermissionError
        return stream
    except Exception:
        stream.close()
        raise


def byte_range(value, size):
    if value is None:
        return 0, size - 1
    m = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", value.strip(), re.I | re.ASCII)
    if not m or size <= 0 or not any(m.groups()):
        raise ValueError
    left, right = m.groups()
    if left:
        start, end = int(left), min(int(right), size - 1) if right else size - 1
    else:
        start, end = max(0, size - int(right)), size - 1
    if start > end or start >= size:
        raise ValueError
    return start, end
