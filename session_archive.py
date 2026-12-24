import ctypes
import errno
import hashlib
import json
import os
import re
import stat
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path

import history


INDEX_ONLY = "此项仅剩索引记录，无可移出的本机日志"
INVALID = "会话文件路径或标识不匹配，不能移出"
ACTIVE = "会话正在运行或有未完成的排队消息，请稍后再试"
CHANGED = "会话或归档路径已变化，请刷新后重试"
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
RECENT_SECONDS = 15
SQLITE_FILES = ("", "-wal", "-shm")
FILE_BUSY = "会话文件被占用或无法确认空闲"


class Busy(Exception):
    pass


class Missing(Exception):
    pass


def busy_sessions(queue):
    import jobs

    result = set(queue.archiving)
    for task in queue.tasks.copy().values():
        meta = task.meta
        if meta.get("status") not in jobs.DONE or any(
            getattr(task, field, None) for field in ("pending", "replacement", "held", "background")
        ):
            result.update(
                (meta.get("engine"), meta[field])
                for field in ("session", "resume", "sid")
                if meta.get(field)
            )
    return result


def check_live(engine, sid, log, db):
    import jobs

    if engine == "claude":
        agents = jobs.agents()
        if agents is None or jobs.occupied(sid, agents):
            raise Busy(ACTIVE)
    elif engine == "antigravity":
        states = jobs.agy_states()
        if not states or str(states.get(sid, "")).lower() != "idle":
            raise Busy(ACTIVE)
    else:
        probe = getattr(jobs, "session_active", None)
        if probe is not None and probe(engine, sid) is not False:
            raise Busy(ACTIVE)
    check_database(db)
    if time.time() - log.lstat().st_mtime < RECENT_SECONDS:
        raise Busy(ACTIVE)


def check_database(db, remaining=None):
    if db is None:
        return
    for suffix in (*SQLITE_FILES, "-journal"):
        path = db.with_name(db.name + suffix)
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        if info is not None and (suffix == "-journal" or (suffix == "-wal" and info.st_size)):
            raise Busy("会话数据库仍有写入日志，请先退出会话")
        if remaining is not None and (info is not None) != (path in remaining):
            raise Busy(CHANGED)


def validate(home, path, folder):
    if path == home:
        raise ValueError(INVALID)
    return history.checked_stat(home, path, directory=folder)


def targets(lib, key):
    row = lib.data.get(key)
    if not row:
        raise Missing
    if row.get("indexOnly"):
        raise ValueError(INDEX_ONLY)
    engine, sid = row["engine"], row["sid"]
    home, log = lib.home, lib.paths.get(key)
    if not isinstance(sid, str) or log is None or history.session_key(engine, log) != key:
        raise ValueError(INVALID)
    if engine != "dsh" and not UUID.fullmatch(sid):
        raise ValueError(INVALID)
    try:
        stamp = history.file_mark(validate(home, log, False))
    except FileNotFoundError:
        raise Busy(CHANGED) from None
    if row.get("indexing") or not lib.cache.get(key) or stamp != lib.cache[key][0]:
        raise Busy(CHANGED)

    db = None
    if engine == "claude":
        if log.parent.parent != home / ".claude/projects" or log.name != sid + ".jsonl":
            raise ValueError(INVALID)
        paths = [(log.parent / sid, True), (log, False)]
    elif engine == "codex":
        pattern = r"\.codex/sessions/\d{4}/\d{2}/\d{2}/rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-"
        if not re.fullmatch(pattern + re.escape(sid) + r"\.jsonl", log.relative_to(home).as_posix()):
            raise ValueError(INVALID)
        paths = [(log, False)]
    elif engine == "antigravity":
        base = home / ".gemini/antigravity-cli"
        brain = base / "brain" / sid
        if log != brain / ".system_generated/logs/transcript.jsonl":
            raise ValueError(INVALID)
        db = base / "conversations" / (sid + ".db")
        paths = [(db.with_name(db.name + suffix), False) for suffix in SQLITE_FILES]
        paths.extend([(base / "annotations" / (sid + ".pbtxt"), False), (brain, True)])
    elif engine == "dsh" and log.suffix == ".zstd":
        if (
            not history.DSH_ID.fullmatch(sid)
            or log.parent.name != sid
            or not log.parent.parent.is_relative_to(home / ".dsh/sessions")
            or not re.fullmatch(r"session(?:\.v\d+)?\.jsonl\.zstd", log.name)
        ):
            raise ValueError(INVALID)
        paths = [(log.parent, True)]
    elif engine == "dsh":
        base = home / ".dsh/sessions"
        if (
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", sid)
            or log.name != sid + ".jsonl"
            or not log.is_relative_to(base)
        ):
            raise ValueError(INVALID)
        paths = (
            [(log.parent, True)]
            if log.parent != base and log.parent.name == sid
            else [(log.parent / sid, True), (log, False)]
        )
    else:
        raise ValueError(INVALID)

    found = []
    for path, folder in paths:
        try:
            validate(home, path, folder)
        except FileNotFoundError:
            if log.is_relative_to(path):
                raise Busy(CHANGED) from None
        else:
            found.append((path, folder))
    return engine, sid, log, db, found


@contextmanager
def locked_reader(path, *, sqlite_file=False):
    if os.name == "nt":
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        create.restype = wintypes.HANDLE
        # Share delete for rename, and deny concurrent file-content access.
        handle = create(str(path), 0x80000000, 4, None, 3, 0x00200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise Busy(FILE_BUSY)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except OSError:
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle(handle)
            raise
        with os.fdopen(fd, "rb", buffering=history.MB) as stream:
            yield stream
    else:
        import fcntl

        if sqlite_file:
            # SQLite uses POSIX byte-range locks, which are independent of flock.
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                reader = os.fdopen(os.open(path, flags), "rb", buffering=history.MB)
            except OSError:
                raise Busy(FILE_BUSY) from None
        else:
            reader = history.open_log(path)
        with reader as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if sqlite_file:
                    fcntl.lockf(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Busy(FILE_BUSY) from None
            yield stream


def tree(home, path, folder):
    stack = [(path, folder)]
    while stack:
        item, is_dir = stack.pop()
        info = validate(home, item, is_dir)
        yield item, is_dir, info
        if is_dir:
            stack.extend((child, stat.S_ISDIR(child.lstat().st_mode)) for child in sorted(item.iterdir()))


def snapshot_mark(info):
    return (*history.file_mark(info), info.st_mode, info.st_nlink)


def fingerprint(home, path, folder, locks, *, only_log=None, sqlite_file=False):
    digest = hashlib.sha256()
    total = 0
    snapshot = {}
    for item, is_dir, info in tree(home, path, folder):
        relative = item.relative_to(path)
        snapshot[relative] = snapshot_mark(info)
        if info.st_dev != snapshot[Path(".")][3]:
            raise ValueError("会话目录跨越多个文件系统")
        digest.update(relative.as_posix().encode("utf-8") + b"\0")
        if is_dir:
            digest.update(b"d")
            continue
        if only_log and item != only_log and item.name.lower().endswith((".jsonl", ".jsonl.zstd")):
            raise ValueError("目录内含其他会话日志，不能整体移出")
        if time.time() - info.st_mtime < RECENT_SECONDS:
            raise Busy(ACTIVE)
        stream = locks.enter_context(locked_reader(item, sqlite_file=sqlite_file))
        if snapshot_mark(os.fstat(stream.fileno())) != snapshot[relative]:
            raise Busy(CHANGED)
        digest.update(b"f" + str(info.st_size).encode() + b"\0")
        remaining = info.st_size
        while remaining:
            chunk = stream.read(min(remaining, history.MB))
            if not chunk:
                raise Busy(CHANGED)
            digest.update(chunk)
            remaining -= len(chunk)
        if snapshot_mark(os.fstat(stream.fileno())) != snapshot[relative]:
            raise Busy(CHANGED)
        total += info.st_size
    assert_snapshot(home, path, folder, snapshot)
    return total, digest.hexdigest(), snapshot


def assert_snapshot(home, path, folder, expected, *, moved=False):
    try:
        actual = {item.relative_to(path): snapshot_mark(info) for item, _, info in tree(home, path, folder)}
    except (OSError, ValueError):
        raise Busy(CHANGED) from None
    root = Path(".")
    if moved and root in expected:
        # Some filesystems update only the renamed entry's ctime.
        mark = actual[root]
        actual[root] = (*mark[:4], expected[root][4], *mark[5:])
    if actual != expected:
        raise Busy(CHANGED)


def checked_directory(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("归档目录无效")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            try:
                part.mkdir(mode=0o700)
            except FileExistsError:
                pass
            info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or history.is_link(info):
            raise ValueError("归档目录含链接或非目录项")
    return info


def operation_directory(trash, engine):
    day = trash / time.strftime("%Y-%m-%d")
    checked_directory(day)
    while True:
        operation = uuid.uuid4().hex
        path = day / f"{engine}-{operation}"
        try:
            path.mkdir(mode=0o700)
            return path, operation
        except FileExistsError:
            continue


def move(source, destination):
    # os.rename refuses an existing destination on Windows. POSIX rename would replace it.
    if os.name == "nt":
        os.rename(source, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    else:
        raise OSError(errno.ENOTSUP, "当前平台缺少安全的无覆盖重命名")
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_entries(stream, entries):
    for entry in entries:
        stream.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))
    stream.flush()
    os.fsync(stream.fileno())


@contextmanager
def audit_stream(base):
    path = base / "audit.jsonl"
    history.checked_stat(Path(base.anchor), base, directory=True)
    if os.path.lexists(path):
        history.checked_stat(base, path)
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags, 0o600), "ab", buffering=0) as stream:
        info = history.checked_stat(base, path)
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("归档审计路径已变化")
        yield stream


def archive(app, key):
    lib, queue = app.lib, app.queue
    with lib.scan_lock:
        engine, sid, log, db, paths = targets(lib, key)
        with queue.lock:
            if (engine, sid) in busy_sessions(queue):
                raise Busy(ACTIVE)
            queue.archiving.add((engine, sid))
        try:
            return execute(app, key, engine, sid, log, db, paths)
        finally:
            with queue.lock:
                queue.archiving.discard((engine, sid))


def rollback_agy(home, root, moved, journal):
    reverse_moves = list(reversed(moved))
    rows = [{**entry, "status": "incomplete"} for _, entry, _ in reverse_moves]
    try:
        if any(os.path.lexists(row["source"]) for row in rows):
            raise FileExistsError("原路径已重新占用，不能覆盖")
        for ((src, folder), entry, stamp), row in zip(reverse_moves, rows):
            dest = Path(entry["destination"])
            info = validate(root, dest, folder)
            # Preserve concurrent changes to the moved file, but never restore a replacement.
            if (info.st_ino, info.st_dev) != stamp[Path(".")][2:4]:
                raise ValueError(CHANGED)
            validate(home, src.parent, True)
            move(dest, src)
            sync_directory(dest.parent)
            sync_directory(src.parent)
            row["status"] = "rolled-back"
    except (OSError, ValueError) as exc:
        raise OSError("回滚未完成，请核对恢复清单") from exc
    finally:
        write_entries(journal, rows)


def execute(app, key, engine, sid, log, db, paths):
    import jobs

    lib = app.lib
    trash = Path(app.config.trash_dir).absolute()
    if any(trash.is_relative_to(src) or src.is_relative_to(trash) for src, _ in paths):
        raise ValueError("归档目录与会话路径重叠")
    ref = history.session_ref(engine, sid)
    check_live(engine, sid, log, db)
    with ExitStack() as locks:
        leases = [locks.enter_context(ExitStack()) for _ in paths]
        snapshots = [
            fingerprint(
                lib.home,
                src,
                folder,
                lease,
                only_log=log if engine == "dsh" else None,
                sqlite_file=db is not None and src.parent == db.parent,
            )
            for (src, folder), lease in zip(paths, leases)
        ]
        check_live(engine, sid, log, db)
        if targets(lib, key)[-1] != paths:
            raise Busy(CHANGED)
        for (src, folder), (_, _, stamp) in zip(paths, snapshots):
            assert_snapshot(lib.home, src, folder, stamp)

        root, operation = operation_directory(trash, engine)
        plan = []
        for (src, _), (size, digest, stamp) in zip(paths, snapshots):
            destination = root / "files" / src.relative_to(lib.home)
            info = checked_directory(destination.parent)
            if info.st_dev != stamp[Path(".")][3]:
                raise ValueError("归档目录与会话不在同一文件系统，无法无损移出")
            plan.append(
                dict(
                    source=str(src),
                    destination=str(destination),
                    engine=engine,
                    sid=sid,
                    bytes=size,
                    sha256=digest,
                    time=time.time(),
                    operation=operation,
                )
            )

        base = Path(app.base).absolute()
        with audit_stream(base) as audit, (root / "restore-manifest.jsonl").open("xb") as journal:
            write_entries(journal, ({**entry, "status": "planned"} for entry in plan))
            sync_directory(root)
            sync_directory(root.parent)
            if targets(lib, key)[-1] != paths:
                raise Busy(CHANGED)
            for (src, folder), (_, _, stamp) in zip(paths, snapshots):
                assert_snapshot(lib.home, src, folder, stamp)
            moved = []
            remaining = {src for src, _ in paths} if db is not None else None
            try:
                for target, entry, (_, _, stamp), lease in zip(paths, plan, snapshots, leases):
                    src, folder = target
                    dest = Path(entry["destination"])
                    try:
                        assert_snapshot(lib.home, src, folder, stamp)
                        validate(trash, dest.parent, True)
                        # Windows refuses directory renames while any child handle is open.
                        if os.name == "nt" and folder:
                            lease.close()
                        check_database(db, remaining)
                        move(src, dest)
                        if remaining is not None:
                            moved.append((target, entry, stamp))
                            remaining.remove(src)
                        if os.path.lexists(src):
                            raise Busy(CHANGED)
                        assert_snapshot(root, dest, folder, stamp, moved=True)
                        sync_directory(src.parent)
                        sync_directory(dest.parent)
                    except (OSError, Busy, ValueError) as exc:
                        write_entries(journal, [{**entry, "status": "incomplete"}])
                        if isinstance(exc, OSError):
                            if exc.errno == errno.EXDEV:
                                raise ValueError("归档目录与会话不在同一文件系统，无法无损移出") from None
                            if isinstance(exc, PermissionError) or exc.errno in (
                                errno.EBUSY,
                                errno.EEXIST,
                                errno.ENOENT,
                            ):
                                raise Busy(CHANGED) from None
                        raise
                    if remaining is None:
                        write_entries(journal, [{**entry, "status": "ok"}])
                if remaining is not None:
                    for (src, folder), entry, stamp in moved:
                        if os.path.lexists(src):
                            raise Busy(CHANGED)
                        assert_snapshot(root, Path(entry["destination"]), folder, stamp, moved=True)
                    check_database(db, remaining)
                    write_entries(journal, ({**entry, "status": "ok"} for entry in plan))
                with getattr(jobs, "LOG_LOCK", nullcontext()):
                    write_entries(
                        audit,
                        [
                            dict(
                                type="session-archive",
                                status="ok",
                                at=time.time(),
                                engine=engine,
                                sessionRef=ref,
                                count=len(plan),
                            )
                        ],
                    )
            except Exception:
                if moved:
                    rollback_agy(lib.home, root, moved, journal)
                raise
            lib.archived.add(ref)
            lib.forget(key)
            history.cached_page.cache_clear()
    return dict(ok=True, key=key, sid=sid, archived=len(plan), archive_dir=str(root))
