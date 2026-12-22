import ctypes
import hashlib
import json
import logging
import os
from pathlib import Path
from queue import Queue as InputPipe
import re
import signal
import stat
import subprocess as sp
import threading
import time
import uuid

import engines


ROOT = None
EXCLUDED = ()
NO_WINDOW = getattr(sp, "CREATE_NO_WINDOW", 0)
DONE = {"succeeded", "failed", "stopped", "interrupted"}
LOG_LOCK = threading.Lock()
MAX_CONCURRENT = 10
CODEX_DEFAULT_SANDBOX = "workspace-write"
FRAME_LIMIT = 32 * 1024**2
TEXT_CHUNK = 32768
DSH_ID = re.compile(r"(?:session-)?[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
SECRET = re.compile(
    r"""(?i)(?:bearer\s+|(?:\b[\w-]{0,48}(?:api[_-]?key|auth[_-]?token|access[_-]?token|refresh[_-]?token|password|secret|authorization|cookie)|token|pin)["']?\s*[:=]\s*["']?(?:bearer\s+)?)[^\s"',;}]+|(?:sk-|ghp_|github_pat_|eyJ)[\w.\-]{15,}"""
)


def clean(value):
    return SECRET.sub("[已隐藏]", value) if isinstance(value, str) else ""


def session_ref(engine, sid):
    return hashlib.sha256(f"{engine}:{sid}".encode()).hexdigest()


def load_limit(base):
    try:
        value = json.loads((base / "config.json").read_text("utf-8-sig")).get("max_concurrent")
        if type(value) is int and 1 <= value <= 20:
            return value
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError):
        logging.warning("并发配置无效，采用默认上限")
    return MAX_CONCURRENT


def message_text(value):
    if not isinstance(value, str) or not 0 < len(value) <= 30000 or not value.strip() or "\x00" in value:
        raise ValueError("请输入 1–30000 字消息")
    value.encode("utf-8")
    return value


def request_id(value):
    if not isinstance(value, str):
        raise ValueError("请求 ID 无效")
    return uuid.UUID(value).hex


def allowed(raw):
    if not isinstance(raw, str) or not raw or len(raw) > 500 or "\x00" in raw:
        raise ValueError("请选择工作目录")
    if ROOT is None or not ROOT.is_absolute():
        raise ValueError("工作区尚未初始化")
    path = Path(raw)
    if not path.is_absolute():
        if path.drive or path.root:
            raise ValueError("路径不允许")
        path = ROOT / path
    if not path.is_relative_to(ROOT):
        raise ValueError("工作目录必须在工作区内")
    excluded_paths = set()
    excluded_names = set()
    for item in map(Path, EXCLUDED):
        if item.is_absolute() or len(item.parts) != 1:
            excluded_paths.add(ROOT / item)
        else:
            excluded_names.add(Path(item.name))
    cursor = ROOT
    try:
        for part in ("", *path.relative_to(ROOT).parts):
            if part:
                if (
                    part.startswith(".")
                    or part.endswith((" ", "."))
                    or ":" in part
                    or "~" in part
                    or Path(part).is_reserved()
                    or Path(part) in excluded_names
                ):
                    raise ValueError("禁止使用保护目录或特殊路径")
                cursor /= part
            info = cursor.lstat()
            if (
                cursor in excluded_paths
                or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError("禁止使用保护目录或链接目录")
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("工作目录不可用")
        if not path.resolve(strict=True).is_relative_to(ROOT.resolve(strict=True)):
            raise ValueError("工作目录必须在工作区内")
    except (OSError, RuntimeError):
        raise ValueError("目录不存在或不能访问") from None
    return path


def default_dir(raw):
    try:
        return str(allowed(raw))
    except ValueError:
        return str(ROOT) if ROOT is not None else ""


def agy_states():
    rows = agy_sessions(strict=True)
    if rows is None:
        rows = agy_sessions(strict=True)
    return None if rows is None else {sid: row["state"] for sid, row in rows.items()}


def agy_sessions(strict=False):
    try:
        data = _probe_output("antigravity", ["conversations", "list", "--limit", "0"], 5)
        rows = re.findall(
            r"(?im)^([a-f0-9-]{36})[ \t]+[^\r\n]*?\d\d:\d\d[ \t]+(\w+)[ \t]*([^\r\n]*)",
            data.decode("utf-8", "replace"),
        )
        return {sid: dict(state=state.lower(), title=clean(title.strip())) for sid, state, title in rows}
    except (OSError, ValueError, sp.SubprocessError):
        return None if strict else {}


def agents():
    for _ in range(2):
        result = probe_agents()
        if result is not None:
            return result
    return None


def probe_agents():
    try:
        rows = json.loads(_probe_output("claude", ["agents", "--json"], 8))
        if isinstance(rows, list) and all(isinstance(x, dict) and x.get("sessionId") for x in rows):
            return rows
    except (OSError, ValueError, sp.SubprocessError):
        pass
    return None


def occupied(sid, rows):
    for row in rows or []:
        if not sid or row.get("sessionId") != sid:
            continue
        status = row.get("status") or row.get("state")
        if status in DONE | {"completed", "exited", "closed", "done", "terminated"}:
            continue
        if row.get("kind") == "interactive" or status in {
            "active",
            "busy",
            "blocked",
            "running",
            "waiting",
            "starting",
        }:
            return True
    return False


def stdin_data(engine, prompt, message_id=None):
    if engine == "claude":
        data = dict(
            type="user", message=dict(role="user", content=prompt), uuid=message_id or str(uuid.uuid4())
        )
    elif engine == "antigravity":
        data = dict(event="user", message=dict(content=prompt))
    else:
        return prompt.encode("utf-8")
    return (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")


def desktop_title(prompt):
    first = next((line for line in prompt.splitlines() if line.strip()), "")
    printable = "".join(ch for ch in first.replace("\t", " ") if ch.isprintable())
    return " ".join(clean(printable).split()).lstrip(" -")[:40].rstrip() or "天枢任务"


def _options(data, choices):
    args = []
    for key, values in choices.items():
        value = data.get(key)
        if value:
            if value not in values:
                raise ValueError(f"无效的引擎选项 {key}")
            args.extend(["--" + key, value])
    return args


def _validate_session(engine, sid):
    if not isinstance(sid, str):
        raise ValueError("会话 ID 无效")
    if not sid:
        return
    if engine not in engines.RESUMABLE:
        raise ValueError("此引擎仅支持新建任务")
    valid = bool(DSH_ID.fullmatch(sid)) if engine == "dsh" else str(uuid.UUID(sid)) == sid
    if not valid:
        raise ValueError("会话 ID 无效")


def command(engine, d, sid, a):
    _validate_session(engine, sid)
    if any(d.get(key) for key in ("local", "approval_policy", "permission_mode")):
        raise ValueError("不支持自定义路由或权限策略")
    if engine == "dsh":
        if any(d.get(key) for key in ("model", "effort", "mode", "sandbox", "fork", "name")):
            raise ValueError("DSH 仅支持固定的工作区写入模式")
        args = ["headless", "--permission-mode", "workspace-write", "--approval-policy", "never", "--json"]
        args += ["--session-id", sid] if sid else []
        args.append("-")
    elif engine == "codex":
        sandbox = d.get("sandbox", CODEX_DEFAULT_SANDBOX)
        if sandbox not in ("read-only", "workspace-write"):
            raise ValueError("非法沙箱模式")
        args = ["-a", "never", "exec", "--sandbox", sandbox]
        if sid:
            args.append("resume")
        args += ["--json", "--skip-git-repo-check", *([sid] if sid else []), "-"]
    elif engine == "antigravity":
        args = ["--input-format", "stream-json", "--output-format", "stream-json"]
        if sid:
            args += ["--resume", sid]
        args += _options(
            d,
            {"effort": ("none", "low", "medium", "high", "xhigh", "max"), "mode": ("plan", "accept-edits")},
        )
    elif engine == "claude":
        args = [
            "-p",
            "--verbose",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
            "--replay-user-messages",
            "--permission-mode",
            "default",
        ]
        if sid:
            args += ["--resume", sid]
            if occupied(sid, a) or d.get("fork"):
                args.append("--fork-session")
        args += _options(d, {"effort": ("low", "medium", "high"), "model": ("sonnet", "opus", "haiku")})
        name = d.get("name", "")
        if name is not None and not isinstance(name, str):
            raise ValueError("会话名无效")
        if name and name.strip():
            if name.startswith("-") or not name.isprintable() or len(name) > 70:
                raise ValueError("会话名无效")
            args += ["--name", name]
    elif engine == "gemini":
        args = ["--approval-mode", "default", "--output-format", "stream-json"]
    elif engine == "opencode":
        args = ["run", "--format", "json"]
    elif engine == "cursor":
        args = ["--print", "--output-format", "stream-json", "--mode", "ask"]
        if "prompt" in d:
            args += ["--", message_text(d["prompt"])]
    elif engine == "aider":
        args = [
            "--chat-mode",
            "ask",
            "--no-git",
            "--no-auto-commits",
            "--no-analytics",
            "--no-check-update",
            "--no-detect-urls",
        ]
        if "prompt" in d:
            args.append("--message=" + message_text(d["prompt"]))
    else:
        raise ValueError("未知引擎")
    argv = [*engines.command_prefix(engine), *args]
    if os.name == "nt" and engine in {"cursor", "aider"}:
        # CreateProcessW counts UTF-16 code units after Windows argument quoting, including NUL.
        if len(sp.list2cmdline(argv).encode("utf-16-le")) // 2 >= 32767:
            raise ValueError("消息超出该引擎的 Windows 命令行长度上限")
    return argv


def _cli_env(engine):
    env = os.environ.copy()
    for key in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(key, None)
    if engine == "opencode":
        env["OPENCODE_PERMISSION"] = json.dumps({"*": "ask", "external_directory": "deny"})
    return env


def _obj(value):
    return value if isinstance(value, dict) else {}


def _tokens(value):
    return value if type(value) is int and value >= 0 else 0


def events(o, state):
    kind = o.get("type")
    event = o.get("event")
    engine = state.get("engine")
    out = []

    def add(kind, text):
        if isinstance(text, str) and text:
            out.append(dict(type=kind, text=text if kind == "text" else clean(text)))

    def session(sid):
        if isinstance(sid, str) and sid and state.get("session") != sid:
            state["session"] = sid
            out.append(dict(type="session", sid=sid))

    def result(ok):
        state["ok"] = ok
        state["terminal"] = True

    if engine == "dsh" or (engine is None and kind == "session" and "sessionId" in o):
        state["engine"] = "dsh"
        if kind in {"session", "final"}:
            sid = o.get("sessionId")
            if not isinstance(sid, str) or not DSH_ID.fullmatch(sid) or state.get("session", sid) != sid:
                raise ValueError("DSH 返回的会话标识无效或不匹配")
            session(sid)
        if kind == "status":
            phase = o.get("phase")
            if phase == "step_end":
                state["tokens"] = state.get("tokens", 0) + _tokens(_obj(o.get("usage")).get("totalTokens"))
            elif phase in {"turn_start", "step_start"}:
                state["step_text"] = ""
                add("state", "开始执行" if phase == "turn_start" else "处理中")
        elif kind == "tool_call":
            add("tool", str(o.get("tool") or "工具")[:80])
        elif kind == "tool_result" and o.get("status") == "error":
            add("state", "工具执行失败")
        elif kind == "text" and not o.get("truncated") and isinstance(o.get("text"), str):
            add("text", o["text"])
            state["step_text"] = state.get("step_text", "") + o["text"]
            state["last_text"] = state["step_text"]
        elif kind == "final":
            result(_obj(o.get("reason")).get("kind") == "completed")
            if not state["ok"]:
                add("error", "DSH 本轮未正常完成")
            elif o.get("text") != state.get("last_text"):
                add("text", o.get("text"))
        return out

    if engine == "gemini":
        if kind == "message" and o.get("role") == "assistant":
            add("text", o.get("content"))
        elif kind == "tool_use":
            add("tool", o.get("tool_name"))
        elif kind == "error":
            add("error", o.get("message"))
            if o.get("severity") != "warning":
                state["stream_error"] = True
        elif kind == "result":
            result(o.get("status") == "success" and not state.get("stream_error"))
            state["tokens"] = _tokens(_obj(o.get("stats")).get("total_tokens"))
            if not state["ok"]:
                add("error", _obj(o.get("error")).get("message") or "Gemini 本轮未正常完成")
        return out

    if engine == "opencode":
        part = _obj(o.get("part"))
        if kind == "text":
            add("text", part.get("text"))
            state["saw_output"] = True
        elif kind == "tool_use":
            add("tool", part.get("tool"))
        elif kind == "step_finish":
            state["saw_output"] = True
            usage = _obj(part.get("tokens"))
            total = usage.get("total")
            if total is None:
                total = sum(_tokens(usage.get(field)) for field in ("input", "output", "reasoning"))
            state["tokens"] = state.get("tokens", 0) + _tokens(total)
        elif kind == "error":
            error = _obj(o.get("error"))
            add(
                "error",
                _obj(error.get("data")).get("message")
                or error.get("message")
                or error.get("name")
                or "OpenCode 执行失败",
            )
            state["stream_error"] = True
        return out

    if isinstance(event, str) and event in {"init", "step_update", "result"}:
        data = _obj(o.get(event))
        session(o.get("conversation_id") or data.get("conversation_id"))
        if event == "step_update":
            step = data.get("step_type")
            if step == "agent_response":
                if data.get("text_delta"):
                    add("text", data["text_delta"])
                    state["replied"] = True
                elif data.get("state") == "ACTIVE":
                    add("state", "思考中")
            elif step == "tool":
                index = data.get("step_index")
                seen = state.setdefault("seen_tools", set())
                if type(index) is not int or index not in seen:
                    add("tool", data.get("tool_name") or _obj(data.get("tool_info")).get("name") or "工具")
                    if type(index) is int:
                        seen.add(index)
        elif event == "result":
            result(data.get("status") == "SUCCESS")
            state["tokens"] = _tokens(_obj(data.get("usage")).get("total_tokens"))
            if not state["ok"]:
                add("error", str(data.get("error") or data.get("status") or "执行失败"))
            elif not state.get("replied"):
                add("text", data.get("response"))
        return out

    if engine == "cursor" and kind == "tool_call" and o.get("subtype") == "started":
        add("tool", next(iter(_obj(o.get("tool_call"))), "工具"))
    if kind in ("system", "thread.started") and engine != "cursor":
        session(o.get("session_id") or o.get("thread_id"))
    if kind == "stream_event":
        e = _obj(event)
        block = _obj(e.get("content_block"))
        delta = _obj(e.get("delta"))
        if e.get("type") == "message_start":
            state["partial"] = False
        if block.get("type") == "thinking":
            add("state", "思考中")
        if block.get("type") == "tool_use":
            add("tool", block.get("name"))
            state["tool"] = True
        if delta.get("type") == "text_delta" and delta.get("text"):
            add("text", delta["text"])
            state["partial"] = state["replied"] = True
    if kind == "assistant":
        blocks = _obj(o.get("message")).get("content")
        for block in blocks if isinstance(blocks, list) else []:
            block = _obj(block)
            if block.get("type") == "text" and not state.get("partial") and block.get("text"):
                add("text", block["text"])
                state["replied"] = True
            if block.get("type") == "tool_use" and not state.get("tool"):
                add("tool", block.get("name"))
    if kind in ("item.started", "item.completed"):
        item = _obj(o.get("item"))
        item_kind = item.get("type")
        if item_kind == "agent_message" and kind == "item.completed":
            add("text", item.get("text"))
        elif item_kind == "reasoning":
            add("state", "思考中")
        elif item_kind != "agent_message":
            add("tool", item.get("tool") or item_kind)
    if kind in ("turn.failed", "error"):
        error = o.get("message") or o.get("error")
        add("error", _obj(error).get("message") or str(error or "执行失败"))
        state["ok"] = False
        state["stream_error"] = True
        if kind == "turn.failed":
            result(False)
    if kind in ("result", "turn.completed"):
        result(
            not o.get("is_error")
            and not str(o.get("subtype", "")).startswith("error")
            and not state.get("stream_error")
        )
        if engine != "cursor":
            session(o.get("session_id"))
        if not state.get("replied") or not state["ok"]:
            add("text" if state["ok"] else "error", o.get("result") or str(o.get("errors") or ""))
        usage = _obj(o.get("usage"))
        keys = (
            ("input_tokens", "output_tokens")
            if kind == "turn.completed"
            else (
                "input_tokens",
                "output_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
            )
        )
        state["tokens"] = sum(_tokens(usage.get(key)) for key in keys)
        state["usd"] = o.get("total_cost_usd")
        if o.get("permission_denials"):
            add("state", "有工具被权限策略拒绝")
    return out


def read_frame(stream, *, cli=False):
    """Return a binary line, b'' at EOF, or None after draining one oversized frame.

    With cli=True, oversized JSON can retain its envelope with long strings replaced.
    """
    line = stream.readline(FRAME_LIMIT + 1)
    if len(line) <= FRAME_LIMIT:
        return line
    if cli and line.lstrip().startswith(b"{"):
        return _compact_frame(stream, line)
    _discard_frame(stream, line)
    return None


def _discard_frame(stream, chunk):
    while chunk and not chunk.endswith(b"\n"):
        chunk = stream.readline(65536)


def _compact_frame(stream, chunk):
    # Drain oversized JSON strings in bounded reads, retaining the terminal envelope.
    out = bytearray()
    field_limit = min(1024**2, FRAME_LIMIT // 2)
    omitted = "［超长字段已省略，请查看原生历史］".encode()
    quoted = skipped = escaped = False
    start = 0
    while chunk:
        pos = 0
        for token in re.finditer(rb'\\+|"', chunk):
            if token.start() != pos:
                escaped = False
            if not skipped:
                out.extend(chunk[pos : token.start()])
            pos = token.end()
            if chunk[pos - 1] == 92:
                escaped ^= (pos - token.start()) % 2 == 1
                if not skipped:
                    out.extend(token[0])
            else:
                if not escaped:
                    if quoted:
                        if skipped or len(out) - start > field_limit:
                            out[start:] = omitted
                        skipped = False
                    else:
                        start = len(out) + 1
                    quoted = not quoted
                if not skipped:
                    out.append(34)
                escaped = False
            if len(out) > FRAME_LIMIT and not quoted:
                _discard_frame(stream, chunk)
                return None
        if pos < len(chunk):
            escaped = False
            if not skipped:
                out.extend(chunk[pos:])
        if quoted and len(out) - start > field_limit:
            out[start:] = b""
            skipped = True
        if len(out) > FRAME_LIMIT:
            _discard_frame(stream, chunk)
            return None
        if chunk.endswith(b"\n"):
            break
        chunk = stream.readline(65536)
    return bytes(out) if not quoted and len(out) <= FRAME_LIMIT else None


def recovery_records(stream):
    while True:
        line = read_frame(stream)
        if line == b"":
            return
        if line is None or re.match(rb'\s*\{\s*"type"\s*:\s*"(?:text|state|tool)"', line):
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict) and row.get("type") not in ("text", "state", "tool"):
            yield row


def _finish_partial_record(file):
    with LOG_LOCK, file.open("a+b") as stream:
        if stream.seek(0, 2):
            stream.seek(-1, 2)
            if stream.read(1) != b"\n":
                stream.write(b"\n")


def append(file, value):
    line = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8", "replace")
    with LOG_LOCK, file.open("ab") as stream:
        stream.write(line)


if os.name == "nt":
    from ctypes import wintypes as w

    def _kernel_function(name, result, *args):
        function = getattr(ctypes.WinDLL("kernel32", use_last_error=True), name)
        function.restype, function.argtypes = result, args
        return function

    _create_job = _kernel_function("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
    _close_handle = _kernel_function("CloseHandle", w.BOOL, w.HANDLE)
    _set_job = _kernel_function(
        "SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD
    )
    _assign_job = _kernel_function("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
    _terminate_job = _kernel_function("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
    _snapshot = _kernel_function("CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
    _open_thread = _kernel_function("OpenThread", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    _resume_thread = _kernel_function("ResumeThread", w.DWORD, w.HANDLE)

    class _BasicJobLimits(ctypes.Structure):
        _fields_ = [
            ("per_process_time", ctypes.c_longlong),
            ("per_job_time", ctypes.c_longlong),
            ("flags", w.DWORD),
            ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t),
            ("active_processes", w.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", w.DWORD),
            ("scheduling", w.DWORD),
        ]

    class _ExtendedJobLimits(ctypes.Structure):
        _fields_ = [
            ("basic", _BasicJobLimits),
            ("io_counters", ctypes.c_ulonglong * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        ]

    class _ThreadEntry(ctypes.Structure):
        _fields_ = [
            ("size", w.DWORD),
            ("usage", w.DWORD),
            ("tid", w.DWORD),
            ("pid", w.DWORD),
            ("base_priority", w.LONG),
            ("delta_priority", w.LONG),
            ("flags", w.DWORD),
        ]

    _first_thread = _kernel_function("Thread32First", w.BOOL, w.HANDLE, ctypes.POINTER(_ThreadEntry))
    _next_thread = _kernel_function("Thread32Next", w.BOOL, w.HANDLE, ctypes.POINTER(_ThreadEntry))

    class _WindowsJob:
        def __init__(self):
            self.handle = _create_job(None, None)
            if not self.handle:
                raise ctypes.WinError(ctypes.get_last_error())
            limits = _ExtendedJobLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _set_job(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                error = ctypes.WinError(ctypes.get_last_error())
                self.close()
                raise error

        def attach(self, process):
            if not _assign_job(self.handle, int(process._handle)):
                raise ctypes.WinError(ctypes.get_last_error())
            # Popen closes the initial thread handle. The suspended process has one thread.
            snapshot = _snapshot(0x4, 0)  # TH32CS_SNAPTHREAD
            if snapshot == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                entry = _ThreadEntry(size=ctypes.sizeof(_ThreadEntry))
                more = _first_thread(snapshot, ctypes.byref(entry))
                while more and entry.pid != process.pid:
                    entry.size = ctypes.sizeof(entry)
                    more = _next_thread(snapshot, ctypes.byref(entry))
                if not more:
                    raise OSError("找不到已挂起的 CLI 线程")
                thread = _open_thread(0x2, False, entry.tid)  # THREAD_SUSPEND_RESUME
                if not thread:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    if _resume_thread(thread) == 0xFFFFFFFF:
                        raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    _close_handle(thread)
            finally:
                _close_handle(snapshot)

        def terminate(self):
            if self.handle and not _terminate_job(self.handle, 1):
                self.close()  # Kill-on-close still applies if explicit termination fails.

        def close(self):
            if self.handle:
                _close_handle(self.handle)
                self.handle = None


class _ProcessTree:
    def __init__(self, cmd, cwd, env, *, probe=False):
        self.job = _WindowsJob() if os.name == "nt" else None
        self.terminated = False
        options = {"creationflags": NO_WINDOW | 0x4} if self.job else {"start_new_session": True}
        self.proc = None
        try:
            self.proc = sp.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdin=sp.DEVNULL if probe else sp.PIPE,
                stdout=sp.PIPE,
                stderr=sp.DEVNULL if probe else sp.STDOUT,
                **options,
            )
            if self.job:
                self.job.attach(self.proc)
        except BaseException:
            if self.job:
                self.job.close()
            if self.proc:
                try:
                    self.proc.kill()
                    self.proc.wait()
                finally:
                    for stream in (self.proc.stdin, self.proc.stdout):
                        if stream:
                            stream.close()
            raise

    def exited(self):
        if self.job:
            return self.proc.poll() is not None
        # Keep the group leader's PID reserved until after group termination.
        return os.waitid(os.P_PID, self.proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None

    def terminate(self):
        if self.terminated:
            return
        if self.job:
            self.job.terminate()
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.terminated = True

    def close(self):
        self.terminate()
        if self.job:
            self.job.close()


def _probe_output(engine, args, timeout):
    tree = _ProcessTree(
        [*engines.command_prefix(engine), *args], allowed(str(ROOT)), _cli_env(engine), probe=True
    )
    deadline = time.monotonic() + timeout
    reader = InputPipe()

    def read():
        try:
            with tree.proc.stdout as stream:
                reader.put(stream.read())
        except OSError as exc:
            reader.put(exc)

    thread = threading.Thread(target=read, daemon=True)
    try:
        thread.start()
        while not tree.exited():
            if time.monotonic() >= deadline:
                raise sp.TimeoutExpired(engine, timeout)
            time.sleep(0.025)
        tree.terminate()
        if tree.proc.wait(timeout=1):
            raise sp.CalledProcessError(tree.proc.returncode, engine)
        thread.join(1)
        if thread.is_alive():
            raise sp.TimeoutExpired(engine, timeout)
        result = reader.get_nowait()
        if isinstance(result, OSError):
            raise result
        return result
    finally:
        tree.close()
        if tree.proc.returncode is None:
            tree.proc.wait(timeout=1)


class Task:
    def __init__(self, base, meta):
        self.base = base
        self.meta = meta
        self.file = base / "jobs" / (meta["id"] + ".jsonl")
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.proc = None
        self.tree = None
        self.cancelled = False
        self.lock = threading.RLock()
        self.owner = None
        self.pending = []
        self.held = []
        self.replacement = None
        self.finished = threading.Event()
        self.process_exited = threading.Event()
        self.pipe = InputPipe()
        self.accepting = False
        self.sent = self.results = self.flushed = self.acknowledged = 0
        self.unconfirmed = set()
        self.merge_candidate = False
        self.log_incomplete = bool(meta.get("log_incomplete"))
        self.log_needs_boundary = False
        self.closing = None
        self.failure = ""
        self.tail = ""
        self.notice_first = self.notice_tail = self.notice_error = ""
        self.attention = self.notice_ended = False

    def _accepts_input(self):
        return (
            self.accepting
            and not self.cancelled
            and self.tree is not None
            and not self.tree.exited()
            and not self.proc.stdin.closed
        )

    def _enqueue(self, text):
        engine = self.meta["engine"]
        message_id = str(uuid.uuid4()) if engine == "claude" else None
        if message_id:
            self.unconfirmed.add(message_id)
        self.merge_candidate = False
        self.sent += 1
        if engine not in {"cursor", "aider"}:
            self.pipe.put(stdin_data(engine, text, message_id))

    def input(self, text):
        with self.lock:
            if not self._accepts_input():
                return False
            self._enqueue(text)
            return True

    def close_input(self):
        with self.lock:
            if self.accepting:
                self.accepting = False
                self.closing = time.monotonic()
                self.pipe.put(None)

    def feed(self):
        try:
            with self.proc.stdin as stdin:
                while (data := self.pipe.get()) is not None:
                    stdin.write(data)
                    stdin.flush()
                    with self.lock:
                        self.flushed += 1
                        if self.merge_candidate and self.flushed == self.sent:
                            self.close_input()
        except (OSError, ValueError):
            with self.lock:
                if not self.cancelled and self.results < self.sent:
                    self.failure = "输入管道已断开，请核实最后一条消息是否执行"
                self.close_input()

    def guard(self):
        reported = False
        while not self.finished.wait(0.1):
            with self.lock:
                if self.tree is None:
                    return
                if self.tree.exited():
                    self.tree.terminate()
                    self.process_exited.set()
                    return
                if (
                    not reported
                    and not self.cancelled
                    and self.closing is not None
                    and time.monotonic() - self.closing >= 60
                ):
                    logging.info("CLI still finishing after stdin EOF: %s", self.meta["id"])
                    reported = True

    def result(self, state):
        with self.lock:
            self.results += 1
            if not state.get("ok"):
                self.failure = self.failure or "CLI 返回失败，未继续接力"
            # A merged Claude turn needs CLI acknowledgement as well as a completed write.
            self.merge_candidate = (
                self.meta["engine"] == "claude"
                and self.results < self.sent
                and self.acknowledged == self.sent
                and state.get("ok") is True
            )
            if self.results >= self.sent or self.failure or (self.merge_candidate and self.flushed == self.sent):
                self.close_input()
            self.emit(dict(type="result", turn=self.results, ok=state.get("ok", False)))
            for key in ("partial", "tool", "seen_tools", "replied", "stream_error"):
                state.pop(key, None)

    def emit(self, row):
        if row["type"] == "text" and len(row["text"]) > TEXT_CHUNK:
            for start in range(0, len(row["text"]), TEXT_CHUNK):
                self.emit(dict(row, text=row["text"][start : start + TEXT_CHUNK]))
            return
        with self.lock:
            try:
                if self.log_needs_boundary:
                    _finish_partial_record(self.file)
                    self.log_needs_boundary = False
                append(self.file, {**row, "at": time.time()})
            except OSError:
                self.log_needs_boundary = True
                self._log_failure()
                if row["type"] in {"user", "queue"} or (
                    row["type"] == "job" and row["job"]["status"] not in DONE
                ):
                    raise

        if getattr(self.owner, "notifications", None):
            try:
                self.owner.notifications.observe(self, row)
            except Exception:
                logging.warning("通知信号识别失败")

    def _log_failure(self):
        if not self.log_incomplete:
            logging.warning("Job log unavailable: %s", self.meta["id"])
        self.log_incomplete = True

    def output(self, value):
        if value and value["type"] == "text":
            self.tail += value["text"]
            cut = self.tail.rfind("\n") + 1
            last = self.tail[cut:]
            # Buffer the unfinished part of a possible credential across stream deltas.
            if not re.search(
                r"(?i)bearer|authorization|api[_-]?key|token|password|secret|cookie|pin|sk-|ghp_|github_pat_|eyJ",
                last,
            ):
                suffix = last[-80:]
                unfinished = re.search(r"[A-Za-z0-9_-]+$", suffix)
                cut += len(last) - (len(unfinished[0]) if unfinished else 0)
            if cut:
                self.emit(dict(type="text", text=clean(self.tail[:cut])))
                self.tail = self.tail[cut:]
            if len(self.tail) > 65536:
                self.tail = "[超长敏感字段已省略]"
            return
        if self.tail:
            self.emit(dict(type="text", text=clean(self.tail)))
            self.tail = ""
        if value:
            self.emit(value)

    def status(self, status, **fields):
        with self.lock:
            meta = {**self.meta, "status": status, **fields}
            if self.log_incomplete:
                meta["log_incomplete"] = True
            self.emit(dict(type="job", job=meta))
            if self.log_incomplete:
                meta["log_incomplete"] = True
            try:
                append(self.base / "audit.jsonl", dict(at=time.time(), **meta))
            except OSError:
                if status not in DONE:
                    raise
                logging.warning("Job completion audit unavailable: %s", self.meta["id"])
            self.meta = meta

    def stop(self):
        with self.lock:
            if self.meta.get("status") in DONE:
                return
            self.cancelled = True
            self.close_input()
            if self.tree:
                self.tree.terminate()

    def spawn(self, cmd, env):
        if not engines.runnable(self.meta["engine"], cmd):
            raise ValueError("未找到可安全启动的引擎入口")
        self.tree = _ProcessTree(cmd, allowed(self.meta["cwd"]), env)
        self.proc = self.tree.proc
        return self.proc

    def run(self, cmd, prompt, extra=None):
        start = time.monotonic()
        engine = self.meta["engine"]
        state = {"engine": engine}
        sid = self.meta.get("resume")
        if engine == "dsh" and sid:
            state["session"] = sid
        duplex = engine in engines.DUPLEX
        rc = None
        writer = None
        total_tokens = 0
        total_usd = None
        try:
            if extra:
                raise ValueError("不支持自定义路由")
            env = _cli_env(engine)
            if sid and engine == "claude" and "--fork-session" not in cmd:
                probe = agents()
                if self.meta.get("queue_id") and (probe is None or occupied(sid, probe)):
                    raise ValueError("桌面状态不明或已占用，已暂停自动续接")
                if occupied(sid, probe):
                    cmd = [*cmd, "--fork-session"]
                    self.meta = {**self.meta, "fork": True}
            if sid and self.meta.get("queue_id") and engine == "antigravity":
                states = agy_states()
                if states is None or states.get(sid) in {"active", "busy", "running"}:
                    raise ValueError("会话状态不明或仍在执行，已暂停自动续接")
            with self.lock:
                if self.cancelled:
                    return
                if engine == "claude" and (not sid or "--fork-session" in cmd):
                    env["CLAUDE_CODE_ENTRYPOINT"] = "cli"
                self.status("running")
                proc = self.spawn(cmd, env)
                self._enqueue(prompt)
                self.accepting = duplex
                if not duplex:
                    self.pipe.put(None)
                writer = threading.Thread(target=self.feed, daemon=True)
                writer.start()
                threading.Thread(target=self.guard, daemon=True).start()
            with proc.stdout as stdout:
                for line in iter(lambda: read_frame(stdout, cli=engine != "aider"), b""):
                    if line is None:
                        if engine == "aider":
                            state["saw_output"] = True
                        self.output(dict(type="state", text="CLI 单行输出超过安全上限，已略过此帧，请核对原生历史"))
                        continue
                    if engine == "aider":
                        if line.strip():
                            state["saw_output"] = True
                        self.output(dict(type="text", text=line.decode("utf-8", "replace")))
                        continue
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        if line.strip():
                            state["diagnostic"] = clean(line.decode("utf-8", "replace").strip())[:400]
                        continue
                    if not isinstance(row, dict):
                        continue
                    with self.lock:
                        kind = row.get("type")
                        if engine == "claude" and kind == "user" and not row.get("parent_tool_use_id"):
                            message_id = row.get("uuid")
                            if isinstance(message_id, str) and message_id in self.unconfirmed:
                                self.unconfirmed.remove(message_id)
                                self.acknowledged += 1
                            continue
                        if kind in ("assistant", "stream_event"):
                            self.merge_candidate = False
                        try:
                            projected = events(row, state)
                        except (AttributeError, TypeError, KeyError, OverflowError):
                            if state.get("terminal") or kind in ("result", "final", "turn.completed", "turn.failed") or row.get("event") == "result":
                                state.update(terminal=True, ok=False, tokens=0, usd=None)
                            projected = [dict(type="state", text="CLI 事件格式异常，请核对原生历史")]
                        for value in projected:
                            self.output(value)
                        if state.get("session") and self.meta.get("session") != state["session"]:
                            self.meta = {**self.meta, "session": state["session"]}
                        terminal = state.pop("terminal", False)
                        if terminal or kind == "assistant":
                            self.output(None)
                        if terminal:
                            total_tokens += state.pop("tokens", 0)
                            cost = state.pop("usd", None)
                            if type(cost) in (float, int):
                                total_usd = (total_usd or 0) + cost
                            self.result(state)
            with self.lock:
                self.close_input()
                if self.closing is None:
                    self.closing = time.monotonic()
            self.output(None)
            if self.tree is not None and self.tree.job is None:
                # The guard closes the POSIX process group before wait() can release its PID.
                if not self.process_exited.wait(60):
                    self.process_exited.wait()
                rc = proc.wait()
            else:
                try:
                    rc = proc.wait(timeout=60)
                except sp.TimeoutExpired:
                    rc = proc.wait()
            if engine in {"opencode", "aider"} and not self.cancelled:
                state["ok"] = rc == 0 and state.get("saw_output") and not state.get("stream_error")
                total_tokens = state.get("tokens", 0)
                self.result(state)
            if self.results < self.sent and not self.cancelled and not self.merge_candidate:
                self.failure = (
                    self.failure
                    or state.get("diagnostic")
                    or (f"仅收到 {self.results}/{self.sent} 轮结果，请核对最后的输入")
                )
            if self.failure and not self.cancelled:
                self.emit(dict(type="error", text=self.failure))
        except (OSError, sp.SubprocessError):
            self.failure = "CLI 启动、执行或回收失败"
            if not self.cancelled:
                self.emit(dict(type="error", text=self.failure))
        except Exception as exc:
            self.failure = clean(str(exc))[:400] or "CLI 执行失败"
            if not self.cancelled:
                self.emit(dict(type="error", text=self.failure))
        finally:
            self.close_input()
            try:
                with self.lock:
                    if self.tree:
                        self.tree.close()
                        self.tree = None
                if self.proc is not None and rc is None and self.proc.returncode is None:
                    try:
                        self.proc.wait(timeout=5)
                    except sp.TimeoutExpired:
                        logging.warning("Waiting for CLI cleanup: %s", self.meta["id"])
                        self.proc.wait()
                if writer:
                    writer.join(2)
            except (OSError, sp.SubprocessError):
                self.failure = "无法确认任务进程树已安全退出"
                self.emit(dict(type="error", text=self.failure))
            finally:
                try:
                    fields = dict(
                        seconds=round(time.monotonic() - start, 1),
                        code=rc,
                        results=self.results,
                        tokens=total_tokens,
                        usd=total_usd,
                    )
                    merged = self.merge_candidate and self.flushed == self.sent and self.results > 0
                    ok = rc == 0 and state.get("ok") and not self.failure and (self.results == self.sent or merged)
                    if ok and merged:
                        fields["coalesced"] = self.sent - self.results
                    if self.owner:
                        self.owner.finish(self, ok, fields)
                    else:
                        self.status(
                            "stopped" if self.cancelled else "succeeded" if ok else "failed", **fields
                        )
                finally:
                    self.finished.set()


class Queue:
    def __init__(self, data_dir=None, lib=None, notifications=None, *, base=None):
        self.notifications = notifications
        if data_dir is not None and base is not None:
            raise TypeError("请只指定一个任务数据目录")
        base = self.base = Path(data_dir if data_dir is not None else base)
        self.data_dir = base
        self.lib = lib
        self.tasks = {}
        self.max_concurrent = load_limit(base)
        self.lock = threading.RLock()
        self.requests = {}
        self.waiting = {}
        self.handoffs = {}
        self.archiving = set()
        unresolved = {}
        queued_text = {}
        held = {}
        for file in (base / "jobs").glob("*.jsonl"):
            if not re.fullmatch(r"[0-9a-f]{32}", file.stem):
                continue
            meta = None
            with file.open("rb", buffering=1024 * 1024) as stream:
                for row in recovery_records(stream):
                    if row.get("type") == "job":
                        candidate = _obj(row.get("job"))
                        started = candidate.get("started", 0)
                        if (
                            candidate.get("id") == file.stem
                            and isinstance(candidate.get("status"), str)
                            and candidate["status"] in DONE | {"queued", "running"}
                            and isinstance(candidate.get("engine"), str)
                            and candidate["engine"]
                            and type(started) in (int, float)
                            and 0 <= started < float("inf")
                        ):
                            candidate.setdefault("started", 0)
                            meta = candidate
                    elif (
                        row.get("type") == "user"
                        and isinstance(row.get("request"), str)
                        and isinstance(row.get("receipt"), dict)
                    ):
                        rid = row["request"]
                        self.requests[rid] = row["receipt"]
                        if row.get("mode") in ("queue", "interrupt") and isinstance(row.get("text"), str):
                            unresolved.setdefault(rid, file.stem)
                            queued_text[rid] = row["text"]
                    elif (
                        row.get("type") == "queue"
                        and isinstance(row.get("queue_id"), str)
                        and row.get("action") in ("held", "started", "cancelled")
                    ):
                        rid = row["queue_id"]
                        if row["action"] == "started":
                            # A crash can leave the transition on disk before the child exists.
                            unresolved.setdefault(rid, file.stem)
                        else:
                            unresolved[rid] = None
                        if row["action"] == "held":
                            held[rid] = (file.stem, row.get("reason", ""))
                        else:
                            held.pop(rid, None)
            if meta:
                task = Task(base, meta)
                try:
                    _finish_partial_record(file)
                except OSError:
                    task.log_needs_boundary = True
                    task.meta = {**task.meta, "log_incomplete": True}
                    task._log_failure()
                task.owner = self
                self.tasks[file.stem] = task
                if meta["status"] not in DONE:
                    task.status("interrupted")
                    self.notify_finish(task)
                task.finished.set()
        # An intent recovered from disk always needs a fresh user dispatch.
        for rid, source in unresolved.items():
            if source in self.tasks and rid not in self.tasks:
                reason = "应用已重启，请确认后重新发送"
                try:
                    self._transition(self.tasks[source], rid, "held", reason)
                except OSError:
                    task = self.tasks[source]
                    task.meta = {**task.meta, "log_incomplete": True}
                held[rid] = (source, reason)
        for rid, (source, reason) in held.items():
            if source in self.tasks:
                self.tasks[source].held.append(
                    dict(queue_id=rid, text=queued_text.get(rid, ""), reason=reason)
                )

    def prepare(self, d):
        engine = d["engine"]
        if not isinstance(engine, str) or engine not in engines.RUNNERS:
            raise ValueError("未知引擎")
        source, parent = d.get("source"), d.get("parent")
        if "resume" in d or "session" in d or (source and parent):
            raise ValueError("请从会话或任务列表选择续接目标")
        if (source or parent) and engine not in engines.RESUMABLE:
            raise ValueError("此引擎仅支持新建任务")
        sid = ""
        path = None
        warnings = []
        target = {}
        agents_now = []
        if source:
            target, path = self.lib.get(source)
            sid = target["sid"]
        elif parent:
            task = self.tasks.get(parent)
            if not task or task.meta["status"] not in DONE:
                raise ValueError("任务尚未结束或不存在")
            target = task.meta
            sid = self._sid(task)
            for row in self.lib.data.copy().values():
                if row["engine"] == engine and row["sid"] == sid:
                    path = self.lib.paths.get(row["key"])
                    if engine == "dsh" and target.get("engine") == engine:
                        target = row
                    break
        if source or parent:
            if not sid or engine != target.get("engine") or target.get("indexOnly"):
                raise ValueError("会话引擎或标识不匹配，或会话尚无可续接记录")
            if target.get("resumeBlocked"):
                raise ValueError(target["resumeBlocked"])
            if target.get("local"):
                raise ValueError("旧任务使用专用路由，请新建任务")
            _validate_session(engine, sid)
        original = target.get("cwd")
        cwd = allowed(d.get("cwd") or (default_dir(original) if sid else ""))
        if sid and engine == "dsh" and (not original or Path(original) != cwd):
            raise ValueError("DSH 必须在原工作目录续接，请改为新建任务")
        self.check_capacity(engine, sid)
        cmd = command(engine, d, sid, agents_now)
        if sid and engine == "claude":
            agents_now = agents()
            if agents_now is None:
                warnings.append("桌面状态查询重试后仍失败，无法确认占用。可手动分叉，或确认桌面空闲后原位续接。")
            if occupied(sid, agents_now) and "--fork-session" not in cmd:
                cmd.append("--fork-session")
        elif sid and engine == "antigravity":
            states = agy_states()
            try:
                recent = path is not None and time.time() - path.stat().st_mtime < 15
            except OSError:
                recent = False
            if states is None:
                warnings.append("Antigravity 状态查询重试后仍失败，请确认原会话空闲后再发送。")
            if recent:
                warnings.append("最近 15 秒内有写入，请确认上一轮已结束再发送。")
            elif states and states.get(sid) in {"running", "busy", "active"}:
                warnings.append("此会话在本机处于活跃状态，请确认没有并行操作。")
        if original and Path(original) != cwd and sid:
            warnings.append("此次将从所选新目录续接，不会迁移旧文件。")
        return dict(
            engine=engine,
            cwd=str(cwd),
            resume=sid,
            cmd=cmd,
            fork="--fork-session" in cmd,
            occupied=occupied(sid, agents_now),
            warnings=warnings,
        )

    def check_archived(self, engine, sid):
        if sid and (
            (engine, sid) in self.archiving or session_ref(engine, sid) in getattr(self.lib, "archived", ())
        ):
            raise ValueError("会话正在归档或已移出，请刷新列表")

    def check_capacity(self, engine, sid):
        with self.lock:
            self.check_archived(engine, sid)
            active = [task.meta for task in self.tasks.values() if task.meta["status"] not in DONE]
            if sid and any(
                row["engine"] == engine and sid in (row.get("resume"), row.get("session")) for row in active
            ):
                raise ValueError("此会话正在执行，请在对话中插话或排队")
            if len(active) >= self.max_concurrent:
                raise ValueError(f"已达 {self.max_concurrent} 个并发上限")

    def submit(self, d, peer):
        rid = request_id(d["request"])
        engine = d["engine"]
        prompt = message_text(d["prompt"])
        with self.lock:
            if rid in self.tasks and rid not in self.requests:
                return self.tasks[rid].meta
        if d.get("confirmed") is not True:
            raise ValueError("请先确认本次 CLI 路由和费用")
        try:
            plan = self.prepare(d)
        except ValueError:
            with self.lock:
                if rid in self.tasks and rid not in self.requests:
                    return self.tasks[rid].meta
            raise
        with self.lock:
            if rid in self.requests:
                raise ValueError("请求 ID 已用于中途消息")
            if rid in self.tasks:
                return self.tasks[rid].meta
            self.check_capacity(engine, plan["resume"])
            if any(warning not in (d.get("acknowledged") or []) for warning in plan["warnings"]):
                raise ValueError("状态有变，请重新预检：" + " ".join(plan["warnings"]))
            task = Task(
                self.base,
                dict(
                    id=rid,
                    engine=engine,
                    cwd=plan["cwd"],
                    resume=plan["resume"],
                    parent=d.get("parent", ""),
                    sandbox=d.get("sandbox", CODEX_DEFAULT_SANDBOX) if engine == "codex" else "",
                    mode=d.get("mode", "") if engine == "antigravity" else "",
                    fork=plan["fork"],
                    started=time.time(),
                    peer=peer,
                    title=clean(prompt)[:100],
                    digest=hashlib.sha256(prompt.encode()).hexdigest(),
                    local=False,
                    model=d.get("model", ""),
                    effort=d.get("effort", ""),
                ),
            )
            self._launch(task, plan["cmd"], prompt)
            return task.meta

    def _launch(self, task, cmd, prompt, extra=None):
        task.owner = self
        task.status("queued")
        self.tasks[task.meta["id"]] = task
        threading.Thread(target=task.run, args=(cmd, prompt, extra), daemon=True).start()

    def _transition(self, task, rid, action, reason="", peer="hub"):
        row = dict(type="queue", queue_id=rid, action=action, reason=reason)
        task.emit(row)
        try:
            append(self.base / "audit.jsonl", dict(at=time.time(), id=task.meta["id"], peer=peer, **row))
        except OSError:
            task._log_failure()
        self.waiting.pop(rid, None)

    def _hold(self, task, reason):
        for item in task.pending:
            rid = item["request"]
            task.held.append(dict(queue_id=rid, text=clean(item["text"]), reason=reason))
            try:
                self._transition(task, rid, "held", reason)
            except OSError:
                # The persisted user intent is still recoverable after a restart.
                self.waiting.pop(rid, None)
        task.pending.clear()

    @staticmethod
    def _sid(task):
        return task.meta.get("session") or ("" if task.meta.get("fork") else task.meta.get("resume"))

    def message(self, d, peer):
        text = message_text(d.get("text"))
        rid = request_id(d.get("request"))
        mode = d.get("mode")
        if mode not in ("inject", "queue", "interrupt"):
            raise ValueError("不支持的消息模式")
        digest = hashlib.sha256(text.encode()).hexdigest()
        with self.lock:
            if rid in self.requests:
                old = self.requests[rid]
                if old.get("origin") != d["id"] or old.get("digest") != digest or old.get("requested") != mode:
                    raise ValueError("请求 ID 已用于其他内容")
                return old
            if rid in self.tasks:
                raise ValueError("请求 ID 与任务冲突")
            task = self.tasks[d["id"]]
            if mode != "interrupt":
                while task.meta["id"] in self.handoffs:
                    task = self.tasks[self.handoffs[task.meta["id"]]]
            with task.lock:
                meta = task.meta
                if meta["engine"] not in engines.RESUMABLE:
                    raise ValueError("此引擎仅支持新建任务")
                done = meta["status"] in DONE
                sid = self._sid(task)
                self.check_archived(meta["engine"], sid)
                if task.replacement or task.cancelled or (done and meta["status"] != "succeeded"):
                    raise ValueError("任务已停止或失败，请检查结果后再发送")
                if mode == "interrupt" and (done or not sid):
                    raise ValueError("当前任务已结束或尚未取得会话 ID，请稍后重试")
                if meta.get("local"):
                    raise ValueError("旧任务使用专用路由，请新建任务")
                if done:
                    if not sid or time.time() - meta["started"] - meta.get("seconds", 0) > 120:
                        raise ValueError("任务已结束，请在会话中续接")
                    if any(
                        other is not task
                        and other.meta["engine"] == meta["engine"]
                        and self._sid(other) == sid
                        and (other.meta["status"] not in DONE or other.meta["started"] > meta["started"])
                        for other in self.tasks.values()
                    ):
                        raise ValueError("已有更新的一轮，请刷新对话")
                if mode == "inject" and (done or not task._accepts_input()):
                    mode = "queue"
                receipt = dict(
                    id=meta["id"],
                    origin=d["id"],
                    request=rid,
                    queue_id=rid,
                    mode=mode,
                    requested=d["mode"],
                    digest=digest,
                )
                task.emit(
                    dict(
                        type="user", text=clean(text), request=rid, queue_id=rid, mode=mode, receipt=receipt
                    )
                )
                self.requests[rid] = receipt
                try:
                    append(self.base / "audit.jsonl", dict(at=time.time(), peer=peer, status="message", **receipt))
                except OSError:
                    task._log_failure()
                item = dict(request=rid, text=text, peer=peer, mode=mode)
                if mode == "inject":
                    task._enqueue(text)
                    task.meta = {**task.meta, "injected": task.meta.get("injected", 0) + 1}
                elif mode == "queue":
                    task.pending.append(item)
                    self.waiting[rid] = task
                    if done:
                        self._handoff(task)
                elif mode == "interrupt":
                    self._hold(task, "任务已改派，旧队列未发送")
                    task.replacement = item
                    task.stop()
        if mode == "interrupt" and not task.finished.wait(12):
            with self.lock, task.lock:
                if task.replacement:
                    task.pending.append(task.replacement)
                    task.replacement = None
                    self._hold(task, "旧进程未在 12 秒内退出，未改派")
                if rid not in self.tasks:
                    raise ValueError("旧进程尚未安全退出，未并行改派")
        return receipt

    def cancel_queued(self, job_id, rid, peer):
        with self.lock:
            task = self.waiting.get(rid)
            receipt = self.requests.get(rid)
            if not task or not receipt or job_id not in (task.meta["id"], receipt["origin"], receipt["id"]):
                raise ValueError("该条消息不在待发队列")
            self._transition(task, rid, "cancelled", peer=peer)
            task.pending = [item for item in task.pending if item["request"] != rid]
            return {"ok": True, "queue_id": rid}

    def _handoff(self, task):
        if not task.pending:
            return
        meta = task.meta
        sid = self._sid(task)
        if not sid:
            self._hold(task, "没有可续接的会话 ID，未自动发送")
            return
        others = [
            other.meta
            for other in self.tasks.values()
            if other is not task and other.meta["status"] not in DONE
        ]
        if len(others) >= self.max_concurrent or any(
            row["engine"] == meta["engine"] and sid in (row.get("resume"), row.get("session"))
            for row in others
        ):
            self._hold(task, "会话占用或并发已满，未自动发送")
            return
        fields = {key: meta[key] for key in ("mode", "sandbox", "effort", "model") if key in meta}
        try:
            self.check_archived(meta["engine"], sid)
            cwd = str(allowed(meta["cwd"]))
            cmd = command(meta["engine"], fields, sid, [])
        except (ValueError, TypeError, OSError, AttributeError):
            self._hold(task, "续接参数、会话或目录不可用")
            return
        item = task.pending[0]
        rid, text = item["request"], item["text"]
        try:
            child = Task(
                self.base,
                dict(
                    id=rid,
                    engine=meta["engine"],
                    cwd=cwd,
                    resume=sid,
                    fork=False,
                    parent=meta["id"],
                    queue_id=rid,
                    started=time.time(),
                    peer=item["peer"],
                    local=False,
                    title=clean(text)[:100],
                    digest=self.requests[rid]["digest"],
                    **fields,
                ),
            )
            child.pending = task.pending[1:]
            self._transition(task, rid, "started")
            self._launch(child, cmd, text)
        except OSError:
            self._hold(task, "任务日志不可写，未自动发送")
            return
        task.pending = []
        for pending in child.pending:
            self.waiting[pending["request"]] = child
        self.handoffs[meta["id"]] = rid

    def finish(self, task, ok, fields):
        with self.lock, task.lock:
            status = "stopped" if task.cancelled else "succeeded" if ok else "failed"
            interrupted = bool(task.replacement)
            if task.replacement:
                task.pending.insert(0, task.replacement)
                task.replacement = None
                if task.tree is not None or (task.proc is not None and task.proc.returncode is None):
                    self._hold(task, "进程树尚未确认退出，未改派")
            elif status != "succeeded":
                self._hold(task, "上轮未成功，已保留消息，未自动发送")
            self._handoff(task)
            task.status(status, **fields)
        self.notify_finish(task, interrupted)

    def notify_finish(self, task, interrupted=False):
        if self.notifications:
            try:
                self.notifications.finished(task, interrupted)
            except Exception:
                logging.warning("通知写入失败，任务结果不受影响")

    def snapshot(self):
        with self.lock:
            return [
                {
                    **task.meta,
                    "held": list(task.held),
                    "pending": [
                        dict(queue_id=item["request"], text=clean(item["text"]), mode=item["mode"])
                        for item in task.pending
                    ],
                }
                for task in self.tasks.values()
            ]

    def running(self):
        with self.lock:
            return sum(task.meta["status"] not in DONE for task in self.tasks.values())
