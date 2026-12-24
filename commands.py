import ctypes
import json
import math
import os
import re
import sqlite3
import stat
import sys
import time
import uuid
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

NATIVE_IO_ERRORS = (OSError,)
if os.name == "nt":
    import msvcrt

    try:
        import pywintypes
        import win32con
        import win32file
        from ntsecuritycon import FILE_APPEND_DATA, FILE_READ_ATTRIBUTES
    except ImportError:
        win32file = None
    else:
        NATIVE_IO_ERRORS += (pywintypes.error,)
else:
    import fcntl

import engines
import history
import jobs
import polish
import relay
import session_archive

LOCAL = {
    "rename": ("重命名会话", "<新标题>"),
    "status": ("会话与主机状态", ""),
    "help": ("查看命令和技能", ""),
    "model": ("查看或切换模型", "[sonnet|opus|haiku|default]"),
    "effort": ("查看或切换推理强度", "[强度|default]"),
    "mode": ("查看或切换执行模式", "[plan|accept-edits|default]"),
    "sandbox": ("查看或切换沙箱", "[workspace-write|read-only]"),
    "fork": ("查看或切换分叉续接", "[on|off]"),
    "cwd": ("查看或切换工作目录", "[目录]"),
    "cost": ("查看轮次与费用", ""),
    "usage": ("查看用量", ""),
    "export": ("导出 Markdown 到中转", ""),
    "theme": ("切换主题", "[dark|light|toggle]"),
    "resume": ("搜索历史会话", ""),
    "new": ("同引擎新建会话", ""),
    "clear": ("新建会话，保留历史", ""),
    "stop": ("停止本会话任务并继续队列", ""),
    "cancel": ("停止本会话任务并保留队列", ""),
    "delete": ("打开安全归档确认", ""),
}
CLI = {
    "compact": ("压缩上下文", "[说明]"),
    "review": ("代码审查", "[范围]"),
    "init": ("初始化项目上下文", ""),
    "plan": ("规划任务", "[需求]"),
}
TERMINAL = {
    "vim": "请在电脑终端切换编辑模式",
    "login": "请在电脑端登录引擎",
    "logout": "请在电脑端退出引擎；天枢锁定请用首页锁图标",
    "terminal-setup": "请在电脑端设置终端",
    "permissions": "请在电脑端管理权限，天枢不修改审批规则",
    "mcp": "请在电脑端管理 MCP 连接",
    "exit": "用顶栏返回会话列表，停止任务请用 /stop",
    "quit": "用顶栏返回会话列表，停止任务请用 /stop",
    "doctor": "请在电脑端诊断 CLI，主机状态可用 /status",
    "ide": "请在电脑端连接编辑器",
    "config": "请在电脑端管理 CLI 配置",
    "keybindings": "请在电脑端管理快捷键",
}
CHOICES = {
    "model": {"claude": ("sonnet", "opus", "haiku", "default")},
    "effort": {
        "claude": ("low", "medium", "high", "default"),
        "antigravity": ("none", "low", "medium", "high", "xhigh", "max", "default"),
    },
    "mode": {"antigravity": ("plan", "accept-edits", "default")},
    "sandbox": {"codex": ("workspace-write", "read-only")},
    "fork": {"claude": ("on", "off")},
}
SKILL_ROOTS = {
    "claude": (".claude/skills",),
    "codex": (".codex/skills",),
    "antigravity": (".gemini/skills", ".gemini/antigravity/skills", ".gemini/antigravity-cli/skills"),
    "gemini": (".gemini/skills",),
    "dsh": (".dsh/skills",),
    "opencode": (".config/opencode/skills",),
    "cursor": (".cursor/skills",),
    "aider": (".aider/skills",),
}
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_:.\-]{0,95}")


def parse(text):
    text = text.lstrip() if isinstance(text, str) else ""
    if not text.startswith("/"):
        return "", ""
    parts = text[1:].split(None, 1)
    if not parts or text[1:2].isspace():
        return "", ""
    return parts[0].lower(), parts[1].strip() if len(parts) == 2 else ""


def guard_dispatch(text):
    name, _ = parse(text)
    if name in LOCAL or name in TERMINAL:
        raise ValueError("这是本地命令，请在会话输入栏执行，不会提交给模型")


@lru_cache(maxsize=16)
def skills(home, engine, minute):
    roots = [(folder, "*/SKILL.md") for folder in (".agents/skills", *SKILL_ROOTS.get(engine, ()))]
    if engine == "claude":
        roots.append((".claude/plugins/cache", "*/*/*/skills/*/SKILL.md"))
    names = set()
    for folder, pattern in roots:
        try:
            for path in history.source_files(home, home / folder, pattern):
                name = path.parent.name
                if NAME.fullmatch(name) and history.safe_file(home, path) and history.clean(name) == name:
                    names.add(name)
        except OSError:
            continue
    reserved = LOCAL.keys() | CLI.keys() | TERMINAL.keys()
    return sorted(name for name in names if name.lower() not in reserved)


def catalog(home, engine):
    if not isinstance(engine, str) or engine not in engines.RUNNERS:
        raise ValueError("未知命令引擎")
    rows = []
    for name, (description, args) in LOCAL.items():
        if name in CHOICES and engine not in CHOICES[name]:
            continue
        if name == "effort":
            args = "[" + "|".join(CHOICES[name][engine]) + "]"
        rows.append(dict(name=name, description=description, args=args, kind="local"))
    rows.extend(dict(name=k, description=v, args=a, kind="cli") for k, (v, a) in CLI.items())
    rows.extend(
        dict(name=k, description="本机技能", args="[参数]", kind="skill")
        for k in skills(home, engine, int(time.monotonic() // 60))
    )
    rows.extend(dict(name=k, description=v, args="", kind="terminal") for k, v in TERMINAL.items())
    return rows


def help_text(home, engine):
    rows = catalog(home, engine)
    sections = []
    for kind, label in [
        ("local", "天枢本地 · 不派单"),
        ("cli", "CLI 透传 · 可能计费"),
        ("skill", "本机技能提示 · 由 CLI 识别"),
        ("terminal", "仅交互终端 · 已拦截"),
    ]:
        entries = [("/" + r["name"] + " " + r["args"]).strip() for r in rows if r["kind"] == kind]
        sections.append(label + "\n" + ("  ".join(entries) or "暂未发现"))
    return "\n\n".join(sections)


class NativeSyncSkipped(Exception):
    pass


def windows_handle_matches(handle, path, expected, *, directory=False):
    actual = win32file.GetFinalPathNameByHandle(handle, 0)
    if actual.startswith("\\\\?\\UNC\\"):
        actual = "\\\\" + actual[8:]
    else:
        actual = actual.removeprefix("\\\\?\\")
    info = win32file.GetFileInformationByHandle(handle)
    if (
        Path(actual) != path
        or info[0] & win32con.FILE_ATTRIBUTE_REPARSE_POINT
        or bool(info[0] & win32con.FILE_ATTRIBUTE_DIRECTORY) != directory
        or (info[8] << 32 | info[9]) != expected.st_ino
        or (not directory and info[7] != 1)
    ):
        raise NativeSyncSkipped("原生路径身份已变化")


@contextmanager
def native_directory(root, path):
    expected = history.checked_stat(root, path, directory=True)
    parents = (*reversed(path.parents), path)
    with ExitStack() as locks:
        if os.name == "nt":
            # Retain the parent handles across creation or replacement to deny directory moves.
            for parent in parents:
                info = parent.lstat()
                handle = win32file.CreateFile(
                    str(parent),
                    win32con.GENERIC_READ,
                    win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                    None,
                    win32con.OPEN_EXISTING,
                    win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS,
                    None,
                )
                locks.callback(handle.Close)
                windows_handle_matches(handle, parent, info, directory=True)
            if not os.path.samestat(expected, history.checked_stat(root, path, directory=True)):
                raise NativeSyncSkipped("原生目录身份已变化")
            yield None
        else:
            fd = None
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            for parent in parents:
                fd = os.open(parent.name if fd is not None else parent, flags, dir_fd=fd)
                locks.callback(os.close, fd)
            if not os.path.samestat(expected, os.fstat(fd)):
                raise NativeSyncSkipped("原生目录身份已变化")
            yield fd


@contextmanager
def native_file(root, path, parent_fd, *, append=False, create=False, fresh=False, share_delete=False):
    try:
        expected = history.checked_stat(root, path)
    except FileNotFoundError:
        if not create:
            raise
        expected = None
    if fresh and expected is not None:
        raise FileExistsError(path)
    if os.name == "nt":
        handle = win32file.CreateFile(
            str(path),
            win32con.GENERIC_READ | (FILE_APPEND_DATA if append else 0),
            win32con.FILE_SHARE_DELETE if share_delete else 0,
            None,
            win32con.CREATE_NEW if expected is None else win32con.OPEN_EXISTING,
            win32file.FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        try:
            actual = history.checked_stat(root, path)
            windows_handle_matches(handle, path, expected or actual)
            if not os.path.samestat(expected or actual, actual):
                raise NativeSyncSkipped("原生文件身份已变化")
            fd = msvcrt.open_osfhandle(int(handle), (os.O_RDWR if append else os.O_RDONLY) | os.O_BINARY)
            handle.Detach()
        finally:
            handle.Close()
    else:
        flags = os.O_RDWR | os.O_APPEND if append else os.O_RDONLY
        if expected is None:
            flags |= os.O_CREAT | os.O_EXCL
        fd = os.open(path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent_fd)
    with os.fdopen(fd, "r+b" if append else "rb", buffering=0) as stream:
        if os.name != "nt":
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            descriptor = os.fstat(fd)
            actual = history.checked_stat(root, path)
            if (
                not stat.S_ISREG(descriptor.st_mode)
                or descriptor.st_nlink != 1
                or not os.path.samestat(expected or actual, descriptor)
                or not os.path.samestat(actual, descriptor)
            ):
                raise NativeSyncSkipped("原生文件身份已变化")
        yield stream, actual


def append_record(home, path, record, *, claude_mark=None):
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf8") + b"\n"
    with native_directory(home, path.parent) as parent_fd:
        with native_file(home, path, parent_fd, append=True, create=claude_mark is None) as (stream, info):
            if claude_mark is not None:
                if time.time() - info.st_mtime < 2:
                    raise NativeSyncSkipped("会话最近 2 秒内有写入，请稍后重试")
                if not info.st_size or history.file_mark(info) != claude_mark:
                    raise NativeSyncSkipped("会话日志刚有更新，请刷新后重试")
            size = stream.seek(0, os.SEEK_END)
            if size:
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b"\n":
                    if claude_mark is not None:
                        raise NativeSyncSkipped("会话末行尚未写完")
                    _, tail = next(history.reverse_lines(stream, size))
                    if tail is None or not isinstance(json.loads(tail), dict):
                        raise NativeSyncSkipped("Codex 索引末行尚未写完")
                    line = b"\n" + line
            if history.file_mark(history.checked_stat(home, path)) != history.file_mark(info):
                raise NativeSyncSkipped("原生文件刚有更新，请稍后重试")
            if stream.write(line) != len(line):
                raise OSError("原生记录写入不完整")


def claude_title(app, row, path, title):
    lib = app.lib
    key, sid = row["key"], row["sid"]
    if path.parent.parent != lib.home / ".claude/projects" or path.name != sid + ".jsonl":
        raise NativeSyncSkipped("Claude 日志路径不匹配")
    agents_at = getattr(app, "agents_at", 0)
    agents = app.agents
    if agents is None or not agents_at or not 0 <= time.monotonic() - agents_at <= 12:
        raise NativeSyncSkipped("无法确认原终端是否空闲")
    if jobs.occupied(sid, agents):
        raise NativeSyncSkipped("原终端占用中")
    mark = lib.cache.get(key, (None,))[0]
    if mark is None or row.get("indexing"):
        raise NativeSyncSkipped("会话索引未就绪，请稍后重试")
    append_record(
        lib.home,
        path,
        dict(type="custom-title", customTitle=title, sessionId=sid),
        claude_mark=mark,
    )
    lib.index(key, path, "claude", sid)


def write_native_file(root, path, parent_fd, content):
    with native_file(root, path, parent_fd, append=True, create=True, fresh=True) as (stream, original):
        if stream.write(content) != len(content):
            raise OSError("原生文件写入不完整")
        os.fsync(stream.fileno())
    written = history.checked_stat(root, path)
    if not os.path.samestat(original, written) or written.st_size != len(content):
        raise NativeSyncSkipped("原生文件身份已变化")
    return written


def replace_windows_annotation(pending, target, expected):
    from ctypes import wintypes

    class RenameInfo(ctypes.Structure):
        _fields_ = [
            ("flags", wintypes.DWORD),
            ("root", wintypes.HANDLE),
            ("name_length", wintypes.DWORD),
            ("name", wintypes.WCHAR * 1),
        ]

    name = str(target).encode("utf-16-le")
    info = ctypes.create_string_buffer(RenameInfo.name.offset + len(name) + 2)
    header = RenameInfo.from_buffer(info)
    # FileRenameInfoEx can replace a destination whose open handle shares delete access.
    header.flags = 3  # FILE_RENAME_REPLACE_IF_EXISTS | FILE_RENAME_POSIX_SEMANTICS
    header.name_length = len(name)
    ctypes.memmove(ctypes.addressof(info) + RenameInfo.name.offset, name, len(name))
    rename = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    rename.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    rename.restype = wintypes.BOOL
    handle = win32file.CreateFile(
        str(pending),
        win32con.DELETE | FILE_READ_ATTRIBUTES,
        0,
        None,
        win32con.OPEN_EXISTING,
        win32file.FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    try:
        windows_handle_matches(handle, pending, expected)
        if not rename(int(handle), 22, info, len(info)):  # FileRenameInfoEx
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        handle.Close()


def replace_annotation(home, pending, target, parent_fd, expected, *, exists):
    if history.file_mark(history.checked_stat(home, pending)) != history.file_mark(expected):
        raise NativeSyncSkipped("AGY 待写入标注已变化")
    if parent_fd is None:
        if exists:
            replace_windows_annotation(pending, target, expected)
        else:
            pending.rename(target)
    elif exists:
        os.replace(pending.name, target.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    else:
        # Creation must fail if an external writer published an annotation first.
        libc = ctypes.CDLL(None, use_errno=True)
        args = (parent_fd, os.fsencode(pending.name), parent_fd, os.fsencode(target.name))
        if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
            failed = libc.renameat2(*args, 1)  # RENAME_NOREPLACE
        elif sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
            failed = libc.renameatx_np(*args, 4)  # RENAME_EXCL
        else:
            raise NativeSyncSkipped("当前系统缺少安全的无覆盖重命名")
        if failed:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))


def agy_title(app, sid, path, title):
    home = app.lib.home
    base = home / ".gemini/antigravity-cli"
    if path != base / "brain" / sid / ".system_generated/logs/transcript.jsonl":
        raise NativeSyncSkipped("AGY 日志路径不匹配")
    if str(app.agy.get(sid, {}).get("state", "")).lower() in ("active", "busy", "running"):
        raise NativeSyncSkipped("AGY 会话正在使用")
    annotations = base / "annotations"
    with native_directory(home, base) as parent_fd:
        if not os.path.lexists(annotations):
            try:
                name = annotations if parent_fd is None else annotations.name
                os.mkdir(name, 0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
    target = annotations / f"{sid}.pbtxt"
    with native_directory(home, annotations) as parent_fd, ExitStack() as locks:
        exists = os.path.lexists(target)
        original = b""
        if exists:
            stream, info = locks.enter_context(native_file(home, target, parent_fd, share_delete=True))
            original = stream.read(history.ANNOTATION_LIMIT + 1)
            if len(original) > history.ANNOTATION_LIMIT or len(original) != info.st_size:
                raise NativeSyncSkipped("AGY 标注过长或正在变化，未覆盖")
        text = original.decode("utf-8-sig")
        field = history.annotation_field(text)
        escaped = json.dumps(title, ensure_ascii=False)
        if field is not None:
            text = text[: field.start()] + escaped + text[field.end() :]
        else:
            text = "title: " + escaped + "\n" + text
        bom = b"\xef\xbb\xbf"
        content = (bom if original.startswith(bom) else b"") + text.encode("utf8")
        if len(content) > history.ANNOTATION_LIMIT:
            raise NativeSyncSkipped("标题写入后超出标注读取范围")
        if content == original:
            return
        if exists:
            trash = app.config.trash_dir
            folder = trash / time.strftime("%Y-%m-%d") / "titles"
            session_archive.checked_directory(folder)
            with native_directory(trash, folder) as backup_fd:
                write_native_file(trash, folder / f"{sid}-{uuid.uuid4().hex}.pbtxt", backup_fd, original)
        pending = annotations / f".{sid}-{uuid.uuid4().hex}.tmp"
        pending_info = write_native_file(home, pending, parent_fd, content)
        if exists:
            stream.seek(0)
            if (
                history.file_mark(history.checked_stat(home, target)) != history.file_mark(info)
                or stream.read(len(original) + 1) != original
            ):
                raise NativeSyncSkipped("AGY 标注正在变化，未覆盖")
        replace_annotation(home, pending, target, parent_fd, pending_info, exists=exists)


def codex_database_mark(home, db):
    stamp = None
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = db.with_name(db.name + suffix)
        try:
            info = history.checked_stat(home, candidate)
        except FileNotFoundError:
            continue
        if not suffix:
            stamp = (info.st_dev, info.st_ino)
    return stamp


def codex_title(home, sid, path, title):
    base = home / ".codex"
    if (
        not path.is_relative_to(base / "sessions")
        or not path.name.startswith("rollout-")
        or not path.name.endswith("-" + sid + ".jsonl")
    ):
        raise NativeSyncSkipped("Codex 日志路径不匹配")
    db = base / "state_5.sqlite"
    try:
        stamp = codex_database_mark(home, db)
    except ValueError:
        raise NativeSyncSkipped("Codex 数据库路径不安全") from None
    stamp_utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    append_record(home, base / "session_index.jsonl", dict(id=sid, thread_name=title, updated_at=stamp_utc))
    if stamp is None:
        return ""
    try:
        with native_directory(home, base), ExitStack() as resources:
            if codex_database_mark(home, db) != stamp:
                return "Codex 索引已更新，数据库路径已变化"
            conn = resources.enter_context(
                closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=0.5))
            )
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN IMMEDIATE")
            if codex_database_mark(home, db) != stamp:
                return "Codex 索引已更新，数据库路径已变化"
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            if not any(row[2] == "table" for row in conn.execute("PRAGMA table_list('threads')")):
                return "Codex 索引已更新，数据库结构不兼容"
            fields = [name for name in ("title", "name") if name in columns]
            if "id" not in columns or not fields:
                return "Codex 索引已更新，数据库结构不兼容"
            # A local schema trigger must not extend the write to other records or tables.
            conn.set_authorizer(
                lambda _action, _arg, _arg2, _db, source: sqlite3.SQLITE_DENY
                if source
                else sqlite3.SQLITE_OK
            )
            assignments = ", ".join(f"{name}=?" for name in fields)
            updated = conn.execute(
                f"UPDATE OR ABORT threads SET {assignments} WHERE id=?", (title,) * len(fields) + (sid,)
            )
            if updated.rowcount != 1:
                return "Codex 索引已更新，数据库没有唯一对应记录"
            conn.commit()
    except sqlite3.OperationalError:
        return "Codex 索引已更新，数据库正忙或不可写"
    except (sqlite3.Error, ValueError, *NATIVE_IO_ERRORS):
        return "Codex 索引已更新，数据库更新未完成"
    return ""


def sync_native_title(app, row, path, title):
    engine, sid = row["engine"], row["sid"]
    if engine == "dsh":
        return "DSH 暂不支持原生标题回写，仅天枢生效"
    if engine not in ("claude", "antigravity", "codex"):
        return "引擎暂不支持原生回写"
    if os.name == "nt" and win32file is None:
        return "Windows 原生同步组件不可用，仅天枢生效"
    if not session_archive.UUID.fullmatch(sid):
        return "原生会话标识无效"
    lib = app.lib
    if not path or not history.safe_file(lib.home, path):
        return "本机日志未就绪或路径不安全"
    key = row.get("key")
    if (
        lib.paths.get(key) != path
        or history.session_key(engine, path) != key
        or lib.data.get(key, {}).get("sid") != sid
    ):
        return "会话索引已变化"
    with app.queue.lock:
        if (engine, sid) in session_archive.busy_sessions(app.queue):
            return "会话正在运行、排队或归档"
        if engine == "claude":
            claude_title(app, row, path, title)
        elif engine == "antigravity":
            agy_title(app, sid, path, title)
        else:
            return codex_title(lib.home, sid, path, title)
    return ""


def export(app, row, path):
    if not path or row.get("indexing"):
        raise ValueError("本机日志尚未就绪，请稍后再导出")

    def write(target):
        def emit(s):
            data = s.encode("utf8", "replace")
            if target.tell() + len(data) > relay.MAX_FILE:
                raise ValueError("导出超过中转文件上限")
            target.write(data)

        emit("# " + history.clean(row.get("title") or "未命名会话") + "\n\n")
        with history.log_stream(path, row["engine"]) as stream:
            end = stream.seek(0, os.SEEK_END)
            stream.seek(0)
            while stream.tell() < end:
                line = stream.readline(history.LIMIT + 1)
                if not line:
                    break
                if len(line) > history.LIMIT:
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(history.LIMIT)
                    continue
                _, blocks = history.parse(line, row["engine"], indexing=True)
                for block in blocks:
                    if block["role"] in ("user", "assistant"):
                        label = "用户" if block["role"] == "user" else engines.REGISTRY[row["engine"]][1]
                        emit("## " + label + "\n\n" + history.clean(block["text"]) + "\n\n")

    name = "会话-" + row["engine"] + "-" + time.strftime("%Y%m%d-%H%M%S") + ".md"
    if not app.relay.slots.acquire(blocking=False):
        raise ValueError("中转繁忙，请稍后再导出")
    try:
        item = app.relay._store(name, "会话导出", "file", write)
    finally:
        app.relay.slots.release()
    return "/api/relay/file?id=" + item["id"] + "&download=1"


def result(message, action="", **extra):
    return dict(kind="local", message=message, action=action, **extra)


def cost(row, tasks):
    lines = []
    total = 0
    known = 0
    for task in sorted(tasks, key=lambda t: t.meta.get("started", 0)):
        m = task.meta
        value = m.get("usd")
        price = "未报告费用"
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            total += value
            known += 1
            price = f"${value:.6f}"
        lines.append(f"第 {len(lines)+1} 笔 · {m.get('results',0)} 轮 · {m.get('tokens',0)} Token · {price}")
    estimate = f"${total:.6f}" if known else "暂无报价"
    return f"会话累计 {row.get('tokens',0)} Token\n天枢已报告费用合计 {estimate}（{known}/{len(tasks)} 笔，非账单）" + "".join(
        "\n" + s for s in lines
    )


class Commands:
    def __init__(self, app):
        self.app = app
        self.options = {}

    def target(self, data):
        key, job_id = data.get("key", ""), data.get("jobId", "")
        if not isinstance(key, str) or not isinstance(job_id, str):
            raise ValueError("无效会话标识")
        app = self.app
        task = app.queue.tasks.get(job_id) if job_id else None
        if job_id and not task:
            raise ValueError("任务不存在")
        if key:
            row, path = app.lib.get(key)
            if task and (task.meta["engine"] != row["engine"] or app.queue._sid(task) != row["sid"]):
                raise ValueError("任务与会话不匹配")
        elif task:
            m = task.meta
            sid = app.queue._sid(task)
            row = dict(m, sid=sid or "", count=0)
            path = None
            if sid:
                for x in app.lib.data.copy().values():
                    if x["engine"] == m["engine"] and x["sid"] == sid and not x.get("indexOnly"):
                        row, path = app.lib.get(x["key"])
                        break
        else:
            raise ValueError("请先打开有效的会话")
        engine, sid = row["engine"], row["sid"]
        if engine not in engines.RUNNERS or data.get("engine", engine) != engine:
            raise ValueError("会话引擎不匹配")
        app.queue.check_archived(engine, sid)
        tasks = [
            t
            for t in app.queue.tasks.copy().values()
            if t is task or (sid and t.meta.get("engine") == engine and app.queue._sid(t) == sid)
        ]
        return row, path, tasks

    def rename(self, row, path, arg, sync):
        title = " ".join("".join(c if c.isprintable() else " " for c in arg).split())
        app = self.app
        lib = app.lib
        sid = row["sid"]
        if not title or len(title) > 80 or app.studio.sensitive(title) or history.clean(title) != title:
            raise ValueError("请输入 1–80 字的标题，请勿包含凭据")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
            raise ValueError("尚未取得有效的会话 ID")
        ref = row["engine"] + ":" + sid
        with lib.scan_lock:
            app.queue.check_archived(row["engine"], sid)
            if lib.overrides is None:
                raise ValueError("本机标题文件损坏，已停止覆盖")
            titles = {**lib.overrides, ref: title}
            target = lib.title_file
            if os.path.lexists(target):
                if not history.safe_file(app.base, target):
                    raise ValueError("标题文件路径不安全，未写入")
                try:
                    unchanged = history.read_json(target) == lib.overrides
                except (ValueError, RecursionError):
                    unchanged = False
            else:
                unchanged = not lib.overrides
            if not unchanged:
                raise ValueError("标题文件已在外部变更，未覆盖，请重新加载服务")
            polish._atomic(target, titles, app.config.trash_dir / time.strftime("%Y-%m-%d") / "titles")
            lib.overrides = titles
            for k, x in lib.data.copy().items():
                if x["engine"] == row["engine"] and x["sid"] == sid:
                    lib.publish(k, x)
            detail = "已关闭原生同步"
            if sync:
                try:
                    detail = sync_native_title(app, row, path, title)
                except NativeSyncSkipped as exc:
                    detail = str(exc)
                except NATIVE_IO_ERRORS:
                    detail = "原生文件正忙、路径不安全或不可写"
                except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                    detail = "原生路径或记录格式异常，未覆盖"
        synced = not detail
        detail = detail or f"已同步到 {engines.REGISTRY[row['engine']][0]} 原生标题"
        notice = detail if synced else "天枢已生效，" + detail
        return result(f"已重命名为「{title}」（{notice}）", "rename", title=title, synced=synced, sync_detail=detail)

    def execute(self, data):
        if (
            not isinstance(data, dict)
            or set(data) - {"key", "engine", "jobId", "text", "settings", "syncNative", "syncClaude"}
            or any(type(data.get(key, True)) is not bool for key in ("syncNative", "syncClaude"))
        ):
            raise ValueError("命令参数不正确")
        text = jobs.message_text(data.get("text"))
        name, arg = parse(text)
        if not name:
            raise ValueError("请输入 / 开头的命令")
        if name in TERMINAL:
            return dict(kind="blocked", message="仅限本机交互终端。" + TERMINAL[name])
        if name not in LOCAL:
            return dict(kind="passthrough", message="交给 CLI 处理")
        if not LOCAL[name][1] and arg:
            raise ValueError("该命令无需参数")
        row, path, tasks = self.target(data)
        app = self.app
        engine = row["engine"]
        sid = row["sid"]
        ref = engine + ":" + sid
        if name == "rename":
            sync = data.get("syncNative", data.get("syncClaude", True) if engine == "claude" else True)
            return self.rename(row, path, arg, sync)
        if name == "help":
            return result(help_text(app.lib.home, engine))
        if name == "export":
            return result("Markdown 已存入中转", "export", download=export(app, row, path))
        if name in ("cost", "usage"):
            return result(cost(row, tasks))
        if name in ("stop", "cancel"):
            with app.queue.lock:
                stopped = sum(
                    bool(t.stop(continue_queue=name == "stop"))
                    for t in tasks if t.meta["status"] not in jobs.DONE
                )
            message = "已请求停止当前任务，安全退出后继续队列" if name == "stop" else "已请求停止当前任务并保留队列"
            return result(message if stopped else "当前会话没有运行中的任务", "stop")
        if name == "theme":
            if arg not in ("dark", "light", "toggle", ""):
                raise ValueError("主题支持 dark、light 或 toggle")
            return result("已切换主题", "theme", theme=arg or "toggle")
        if name in ("new", "clear"):
            return result("新建会话，原记录保留", "new")
        if name == "resume":
            return result("返回会话列表", "resume")
        if name == "delete":
            if not path:
                raise ValueError("本机日志尚未就绪")
            return result("请在弹窗中确认归档", "delete")
        incoming = data.get("settings", {})
        if not isinstance(incoming, dict) or set(incoming) - set(CHOICES) - {"cwd"}:
            raise ValueError("无效的会话设置")
        latest = max(tasks, key=lambda t: t.meta.get("started", 0)).meta if tasks else {}
        opts = dict(cwd=jobs.default_dir(row.get("cwd")))
        for k, choices in CHOICES.items():
            if engine in choices:
                opts[k] = latest.get(k) or (
                    "workspace-write" if k == "sandbox" else False if k == "fork" else ""
                )
        opts.update(self.options.get(ref, {}))
        for k, v in incoming.items():
            if k not in opts:
                continue
            if k == "cwd":
                opts[k] = str(jobs.allowed(v))
            elif k == "fork" and type(v) is bool:
                opts[k] = v
            elif k != "fork" and (v in CHOICES[k][engine] or v == ""):
                opts[k] = v
            else:
                raise ValueError("无效的会话设置")

        def display(k):
            return ("on" if opts[k] else "off") if k == "fork" else opts[k] or "default"

        if name == "status":
            stats = app.stats
            gpu = stats.get("gpu")
            gpu_label = (
                f" · {stats.get('gpu_name', 'GPU')} {gpu[0]}/{gpu[1]} MiB · {gpu[2]}°C" if gpu else ""
            )
            return result(
                f"{engines.REGISTRY[engine][0]} · {sid or '正在获取会话 ID'}\n{opts['cwd']}\n"
                + " · ".join(k + " " + display(k) for k in opts if k != "cwd")
                + f"\n{row.get('count',0)} 条消息 · {row.get('tokens',0)} Token\nCPU {stats.get('cpu','—')}% · RAM {stats.get('ram','—')}%{gpu_label}\n并发 {app.queue.running()}/{app.queue.max_concurrent}"
            )
        if name not in opts:
            raise ValueError("当前引擎不支持 /" + name)
        if not arg:
            return result("/" + name + " · " + display(name))
        if not sid or engine not in engines.RESUMABLE:
            raise ValueError("当前会话不可续接，无法修改参数")
        if name == "cwd":
            value = str(jobs.allowed(arg))
            if engine == "dsh" and Path(value) != Path(row.get("cwd") or ""):
                raise ValueError("DSH 必须在原工作目录续接")
        else:
            choices = CHOICES[name][engine]
            if arg not in choices:
                raise ValueError("可用值：" + "、".join(choices))
            value = (arg == "on") if name == "fork" else "" if arg == "default" else arg
        with app.queue.lock:
            app.queue.check_archived(engine, sid)
            self.options[ref] = {**self.options.get(ref, {}), name: value}
        return result(f"/{name} · {arg}，下次续接生效", "settings", settings={name: value})
