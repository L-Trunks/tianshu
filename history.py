import codecs
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import threading
import time
from collections import OrderedDict
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path

import zstandard

try:
    from orjson import loads as load_record
except ImportError:
    load_record = json.loads

MB = 1024**2
LIMIT = 8 * MB
SECRET = re.compile(
    r"""(?i)(?:bearer\s+|(?:\b[\w-]{0,48}(?:api[_-]?key|auth[_-]?token|access[_-]?token|refresh[_-]?token|password|secret|authorization|cookie)|token|pin)["']?\s*[:=]\s*["']?(?:bearer\s+)?)[^\s"',;}]+|(?:sk-|ghp_|github_pat_|eyJ)[\w.\-]{15,}"""
)


def clean(s):
    return SECRET.sub("[已隐藏]", s) if isinstance(s, str) else ""


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def checked_stat(root, path, *, directory=False):
    if not path.is_absolute() or not path.is_relative_to(root) or ".." in path.parts:
        raise ValueError("路径超出允许范围")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if is_link(info):
            raise ValueError("路径含链接或重解析点")
        if part != path or directory:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("路径含非目录项")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("路径含硬链接或非常规文件")
    return info


def safe_file(root, f):
    try:
        checked_stat(root, f)
        return True
    except (OSError, ValueError):
        return False


def file_mark(info):
    return (info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev, info.st_ctime_ns)


@contextmanager
def open_log(path):
    root = Path(path.anchor)
    expected = checked_stat(root, path)
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with open(path, "rb", buffering=MB, opener=lambda name, mode: os.open(name, mode | flags)) as stream:
        actual = os.fstat(stream.fileno())
        if (
            not os.path.samestat(expected, actual)
            or not os.path.samestat(checked_stat(root, path), actual)
            or actual.st_nlink != 1
            or not stat.S_ISREG(actual.st_mode)
        ):
            raise ValueError("日志文件已变化")
        yield stream


def text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "\n".join(text(i) for i in v)
    if isinstance(v, dict) and "text" in v:
        return text(v["text"])
    if isinstance(v, dict) and v.get("type") in ["image", "document"]:
        return "［附件］"
    return json.dumps(v, ensure_ascii=False, indent=2) if v is not None else ""


UNWRAP = {"user_request", "pasted_content"}
CARDS = {
    "context_summary": "上下文摘要",
    "system_message": "系统通知",
    "task-" "notification": "任务通知",  # 避免凭据扫描误报固定的协议标签。
    "bash-notification": "终端通知",
    "local-command-stdout": "命令输出",
    "local-command-stderr": "命令错误",
}
NOISE = {
    "command-message",
    "command-args",
    "additional_metadata",
    "user_settings_change",
    "system-reminder",
    "local-command-caveat",
    "environment_context",
    "permissions instructions",
    "available-deferred-tools",
    "fast_mode_info",
    "ide_opened_file",
    "ide_selection",
}
TAGS = UNWRAP | CARDS.keys() | NOISE | {"command-name", "command"}
MARKUP = re.compile(
    r"```[^`]*?```|`[^`\n]+`|<(/?)(" + "|".join(sorted(TAGS, key=len, reverse=True)) + r")(?:\s+[^<>]*)?>",
    re.I,
)
CONTINUED = "this session is being continued from a previous conversation"
SLASH = re.compile(r"^/[a-z][a-z0-9_.:-]{0,95}(?:[ \t]+[^\n]*)?$", re.I)


def structured(s, role="user"):
    # Only the known envelope vocabulary is structural. Preserve arbitrary HTML and code examples.
    rows = []
    parts = []
    stack = []
    body = []
    pos = 0

    def push(k, value, name="", fold=False):
        value = value.strip()
        if value:
            rows.append(dict(role=k, text=value, name=name, fold=fold))

    def flush():
        value = "".join(parts).strip()
        parts.clear()
        if not value:
            return
        if role == "user" and value.lower().startswith("# agents.md"):
            return
        if value.lower().startswith(CONTINUED):
            _, _, summary = value.partition("\n")
            push("system", summary.strip() or "已从上一段对话恢复上下文。", "上下文摘要", True)
        elif role == "user" and SLASH.fullmatch(value):
            push("system", "⌘ " + value.split()[0])
        else:
            push(role, value)

    for match in MARKUP.finditer(s):
        closing, tag = match.groups()
        if not tag:
            continue
        tag = tag.lower()
        target = body if stack else parts
        if not stack or not any(t in NOISE for t in stack):
            target.append(s[pos : match.start()])
        pos = match.end()
        if tag in UNWRAP:
            continue
        if not closing:
            if not stack:
                flush()
                body.clear()
            stack.append(tag)
        elif stack and stack[-1] == tag:
            stack.pop()
            if not stack:
                value = "".join(body).strip()
                body.clear()
                if tag in CARDS:
                    push("system", value, CARDS[tag], True)
                elif tag in ("command", "command-name") and value:
                    push("system", "⌘ " + value.split()[0][:80])
    if not stack:
        parts.append(s[pos:])
    flush()
    return rows


def title(s):
    if not isinstance(s, str):
        return ""
    for r in structured(s):
        if r["role"] != "user" or r["text"] == "［附件］":
            continue
        v = " ".join(clean(r["text"]).split())
        if v and not re.search(r"<(?:command|user_request|pasted_content)|" + CONTINUED, v, re.I):
            return v[:80]
    return ""


def explicit_title(value):
    return " ".join(clean(value).split())[:80]


def timeline(rows):
    groups = []
    for r in rows:
        if r["role"] != "tool":
            groups.append(r)
            continue
        if not groups or groups[-1]["role"] != "tools":
            groups.append(dict(role="tools", names=[], steps=[]))
        group = groups[-1]
        group["steps"].append(r)
        name = r.get("name")
        if name and name != "返回结果" and name not in group["names"]:
            group["names"].append(name)
    return groups


BUILTIN_ENGINES = {"claude", "codex", "antigravity", "dsh"}
_engine_extensions = {}


def register_engine(name, *, sources, decode=None):
    """Register before starting a Library. sources(home) yields (path, sid) pairs.

    decode(record, indexing) optionally supplies Web history rows. The generic
    role/content decoder is used by default.
    """
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", name) or name in BUILTIN_ENGINES:
        raise ValueError("无效的历史引擎名称")
    if not callable(sources) or (decode is not None and not callable(decode)):
        raise TypeError("历史引擎需要可调用的数据源和解码器")
    if _engine_extensions.setdefault(name, (sources, decode)) != (sources, decode):
        raise ValueError("历史引擎已注册")


def blocks(engine, o, indexing=False):
    extension = _engine_extensions.get(engine)
    if extension and extension[1] is not None:
        return extension[1](o, indexing)
    t = o.get("type")
    out = []

    def add(role, content, name=""):
        if indexing and role not in ("user", "assistant"):
            return
        s = text(content)
        stamp = o.get("timestamp") or o.get("created_at") or o.get("time", "")
        if s and role == "user" and o.get("isCompactSummary"):
            summary = "\n".join(r["text"] for r in structured(s))
            if summary:
                out.append(dict(role="system", text=summary, name="上下文摘要", fold=True, time=stamp))
        elif s and role in ("user", "assistant"):
            out.extend(
                {**r, "time": stamp}
                for r in structured(s, role)
                if not o.get("isMeta") or r["role"] == "system"
            )
        elif s and role == "tool":
            out.append(dict(role=role, text=s, name=str(name)[:80], time=stamp))
        elif s and role == "system":
            for r in structured(s):
                out.append(
                    {**r, "role": "system", "time": stamp, "name": r["name"] or "系统通知", "fold": True}
                )

    if engine == "claude":
        if t == "system" and o.get("subtype") == "local_command":
            add("user", o.get("content"))
            return out
        if t not in ("user", "assistant"):
            return []
        m = o.get("message", {})
        c = m.get("content")
        if isinstance(c, str):
            add(t, c)
        elif isinstance(c, list):
            for b in c:
                if not isinstance(b, dict):
                    continue
                k = b.get("type")
                if k == "text":
                    add(t, b.get("text"))
                if k in ("tool_use", "server_tool_use"):
                    add("tool", b.get("input", {}), b.get("name", "工具"))
                if k == "tool_result":
                    add("tool", b.get("content") or "（无输出）", "返回结果")
                if k in ("image", "document"):
                    add(t, "［附件］")
    elif engine == "codex":
        p = o.get("payload") or {}
        k = p.get("type", "")
        if t == "response_item":
            if k == "message":
                add(p.get("role"), p.get("content"))
            if k in ("function_call", "custom_tool_call", "web_search_call"):
                add("tool", p.get("arguments") or p.get("input") or p.get("action"), p.get("name", k))
            if k.endswith("_call_output"):
                add("tool", p.get("output"), "返回结果")
    elif engine == "antigravity":
        add(
            {
                "USER_INPUT": "user",
                "SYSTEM_MESSAGE": "system",
                "CONTEXT_SUMMARY": "system",
                "PLANNER_RESPONSE": "assistant",
                "GENERIC": "tool",
                "ERROR_MESSAGE": "tool",
            }.get(t),
            o.get("content"),
            "执行记录" if t == "GENERIC" else t,
        )
    elif engine == "dsh" and isinstance(o.get("data"), dict):
        data = o["data"]
        if t == "tool/call":
            add("tool", data.get("arguments") or "（无参数）", data.get("name", "工具"))
        elif t in ("user/message", "assistant/message", "tool/result"):
            m = data.get("message") or data
            kind = (m.get("source") or {}).get("kind")
            if t == "user/message" and kind not in (
                None,
                "user",
                "agent-message",
                "subagent-settled",
            ):
                return []
            parts = m.get("content", [])
            if isinstance(parts, list):
                parts = [
                    b.get("text", "") if b["type"] == "text" else "［附件］"
                    for b in parts
                    if isinstance(b, dict) and b.get("type") in ("text", "image", "document")
                ]
            if t == "tool/result":
                add("tool", parts or "（无输出）", "返回结果")
            elif kind in ("agent-message", "subagent-settled"):
                add("tool", parts, "子任务消息")
            elif parts:
                add(t.split("/")[0], parts)
    else:
        m = o.get("message", o)
        m = m if isinstance(m, dict) else o
        add(m.get("role", t), m.get("content") or m.get("text") or m.get("message"), m.get("name", "工具"))
    return out


def parse(line, engine, indexing=False):
    if engine == "claude" and line.startswith(
        (b'{"type":"api-', b'{"type":"file-history', b'{"type":"queue-')
    ):
        return {}, []
    try:
        o = load_record(line)
        return (o, blocks(engine, o, indexing)) if isinstance(o, dict) else ({}, [])
    except (ValueError, AttributeError, TypeError, KeyError, RecursionError):
        return {}, []


def reverse_lines(f, pos):
    # Byte offsets stay valid across append operations; never decode a partial UTF-8 record.
    end = pos
    buf = b""
    oversize = False
    while pos:
        n = min(pos, 131072)
        pos -= n
        f.seek(pos)
        data = f.read(n)
        i = len(data)
        while (ix := data.rfind(b"\n", 0, i)) >= 0:
            start = pos + ix + 1
            if end > start:
                yield start, None if oversize or len(buf) + i - ix - 1 > LIMIT else data[ix + 1 : i] + buf
            end = start - 1
            i = ix
            buf = b""
            oversize = False
        if len(buf) + i > LIMIT:
            oversize = True
            buf = b""
        elif not oversize:
            buf = data[:i] + buf
    if end > 0:
        yield 0, None if oversize else buf


DSH_LIMIT = 128 * MB
_dsh_data = OrderedDict()
_dsh_lock = threading.Lock()


def check_dsh_frames(src):
    # stream_reader can return a valid prefix when the final frame is truncated.
    size = src.seek(0, os.SEEK_END)
    src.seek(0)
    while src.tell() < size:
        prefix = src.read(5)
        if len(prefix) != 5:
            raise ValueError("DSH 历史帧尚未写入完整")
        if 0x184D2A50 <= int.from_bytes(prefix[:4], "little") <= 0x184D2A5F:
            rest = src.read(3)
            if len(rest) != 3:
                raise ValueError("DSH 历史帧尚未写入完整")
            src.seek(int.from_bytes(prefix[4:] + rest, "little"), os.SEEK_CUR)
            continue
        src.seek(zstandard.frame_header_size(prefix) - len(prefix), os.SEEK_CUR)
        while True:
            header = src.read(3)
            if len(header) != 3:
                raise ValueError("DSH 历史帧尚未写入完整")
            block = int.from_bytes(header, "little")
            kind = (block >> 1) & 3
            if kind == 3:
                raise ValueError("DSH 历史压缩格式异常")
            src.seek(1 if kind == 1 else block >> 3, os.SEEK_CUR)
            if block & 1:
                break
        if prefix[4] & 4:
            src.seek(4, os.SEEK_CUR)
    if src.tell() != size:
        raise ValueError("DSH 历史帧尚未写入完整")
    src.seek(0)


def decompress_dsh(path):
    try:
        with open_log(path) as src:
            check_dsh_frames(src)
            with zstandard.ZstdDecompressor(max_window_size=DSH_LIMIT).stream_reader(
                src, read_across_frames=True
            ) as reader:
                buf = io.BytesIO()
                while chunk := reader.read(MB):
                    if buf.tell() + len(chunk) > DSH_LIMIT:
                        raise ValueError("DSH 解压内容超过安全上限")
                    buf.write(chunk)
                raw = buf.getvalue()
    except zstandard.ZstdError:
        raise ValueError("DSH 历史压缩格式异常") from None
    if not raw.strip() or not raw.endswith(b"\n"):
        raise ValueError("DSH 历史尚未写入完整")
    return raw


def invalidate_dsh(path):
    with _dsh_lock:
        _dsh_data.pop(path, None)


def dsh_bytes(path):
    with _dsh_lock:
        mark = file_mark(checked_stat(Path(path.anchor), path))
        hit = _dsh_data.get(path)
        if hit and hit[0] == mark:
            _dsh_data.move_to_end(path)
            return hit[1]
        data = decompress_dsh(path)
        if mark != file_mark(checked_stat(Path(path.anchor), path)):
            raise ValueError("DSH 历史正在更新，请重试")
        _dsh_data[path] = (mark, data)
        _dsh_data.move_to_end(path)
        while len(_dsh_data) > 8 or sum(len(v[1]) for v in _dsh_data.values()) > DSH_LIMIT:
            _dsh_data.popitem(last=False)
        return data


def log_stream(path, engine):
    if engine == "dsh" and path.suffix == ".zstd":
        return io.BytesIO(dsh_bytes(path))
    return open_log(path)


def page(path, engine, before=None):
    st = checked_stat(Path(path.anchor), path)
    size = len(dsh_bytes(path)) if engine == "dsh" and path.suffix == ".zstd" else st.st_size
    end = size if before is None else min(size, max(0, before))
    return cached_page(path, engine, end, file_mark(st))


@lru_cache(maxsize=20)
def cached_page(path, engine, end, stamp):
    groups = []
    turns = size = count = cursor = 0
    with log_stream(path, engine) as f:
        for offset, line in reverse_lines(f, end):
            cursor = offset
            rows = (
                parse(line, engine)[1]
                if line is not None
                else [dict(role="tool", name="超长行", text="单行超过 8 MiB，未解码，请在主机核对原件。")]
            )
            for i, row in enumerate(rows):
                cap = 160 if row["role"] == "tool" else 12000
                s = clean(row["text"])
                row["name"] = clean(row.get("name"))
                row["text"] = s[:cap]
                size += len(row["text"])
                if len(s) > cap:
                    row["more"] = f"{offset}:{i}:{cap}"
            if rows:
                groups.append(rows)
                count += len(rows)
                turns += any(r["role"] == "user" for r in rows)
            if turns >= 40 or count >= 650 or size >= 240000 or end - offset >= 32 * MB:
                break
        else:
            cursor = 0
    return dict(rows=[r for group in reversed(groups) for r in group], before=cursor)


def fragment(f, engine, ref):
    pos, i, n = map(int, ref.split(":"))
    with log_stream(f, engine) as g:
        if min(pos, i, n) < 0 or pos >= g.seek(0, os.SEEK_END):
            raise ValueError("无效位置")
        g.seek(0)
        if pos:
            g.seek(pos - 1)
            if g.read(1) != b"\n":
                raise ValueError("无效位置")
        line = g.readline(LIMIT + 1)
        if len(line) > LIMIT:
            raise ValueError("记录过长")
        rows = parse(line, engine)[1]
    if i >= len(rows):
        raise ValueError("记录变动")
    s = clean(rows[i]["text"])
    return dict(text=s[n : n + 32000], more=f"{pos}:{i}:{n+32000}" if len(s) > n + 32000 else "")


def codex_titles(home):
    base = home / ".codex"
    names = {}
    db = base / "state_5.sqlite"
    sidecars = [db.with_name(db.name + suffix) for suffix in ("-wal", "-shm", "-journal")]
    if safe_file(home, db) and all(not os.path.lexists(p) or safe_file(home, p) for p in sidecars):
        try:
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as conn:
                conn.execute("PRAGMA query_only=ON")
                columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
                if "name" in columns and "title" in columns:
                    value_expr = "COALESCE(NULLIF(name, ''), title)"
                elif "name" in columns:
                    value_expr = "name"
                else:
                    value_expr = "title"
                for sid, value in conn.execute(f"SELECT id, substr({value_expr}, 1, 512) FROM threads"):
                    if name := explicit_title(value):
                        names[sid] = name
        except sqlite3.Error:
            pass
    index = base / "session_index.jsonl"
    if safe_file(home, index):
        try:
            with open_log(index) as f:
                for line in f:
                    try:
                        item = json.loads(line)
                        name = explicit_title(item.get("thread_name") or item.get("title"))
                        if name:
                            names[item["id"]] = name
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
        except (OSError, ValueError):
            pass
    return names


ANNOTATION_LIMIT = 65536
_PB_TOKEN = re.compile(r'''\s+|\#[^\r\n]*|"(?:[^"\\\r\n]|\\.)*"|'(?:[^'\\\r\n]|\\.)*'|\w+|.''')
_PB_ESCAPE = re.compile(rb'''\\(?:[abfnrtv\\?'"]|[0-7]{1,3}|x[0-9a-fA-F]{1,2}|.)''')


def annotation_field(text):
    # Quoted strings and comments are opaque, and only the top-level title is editable.
    nesting = []
    closing = {"{": "}", "<": ">", "[": "]"}
    field = None
    state = previous = ""
    for match in _PB_TOKEN.finditer(text):
        token = match[0]
        if token.isspace() or token.startswith("#"):
            continue
        if token in ('"', "'"):
            raise ValueError("标注字符串不完整")
        if state == "colon":
            if token != ":":
                raise ValueError("标题格式异常")
            state = "value"
        elif state == "value":
            if token[0] not in ('"', "'"):
                raise ValueError("标题不是字符串")
            annotation_value(token)
            field = match
            state = "end"
        elif state == "end" and token[0] in ('"', "'"):
            raise ValueError("不覆盖拼接字符串")
        elif not nesting and token == "title" and previous != ":":
            if field is not None:
                raise ValueError("重复的标题字段")
            state = "colon"
        else:
            state = ""
            if token in closing:
                nesting.append(closing[token])
            elif token in closing.values() and (not nesting or nesting.pop() != token):
                raise ValueError("标注结构异常")
        previous = token
    if nesting or state in ("colon", "value"):
        raise ValueError("标注不完整")
    return field


def annotation_value(token):
    try:
        value = json.loads(token)
    except ValueError:
        # Protobuf also permits single quotes and UTF-8 byte escapes.
        def unescape(match):
            escape = match[0]
            code = escape[1:2]
            if code in b"01234567":
                return bytes([int(escape[1:], 8)])
            if code == b"x" and len(escape) > 2:
                return bytes([int(escape[2:], 16)])
            if code == b"?":
                return code
            if code in b"abfnrtv\\'\"":
                return codecs.escape_decode(escape)[0]
            raise ValueError("标题转义格式异常")

        return _PB_ESCAPE.sub(unescape, token[1:-1].encode("utf8")).decode("utf8")
    value.encode("utf8")
    return value


def annotation_title(home, sid):
    path = home / ".gemini/antigravity-cli/annotations" / f"{sid}.pbtxt"
    try:
        checked_stat(home, path)
        with open_log(path) as f:
            raw = f.read(ANNOTATION_LIMIT + 1)
        if len(raw) <= ANNOTATION_LIMIT:
            field = annotation_field(raw.decode("utf-8-sig"))
            if field is not None:
                return explicit_title(annotation_value(field[0]))
    except (ValueError, OSError):
        pass
    return ""


def claude_index(home, folder):
    path = folder / "sessions-index.json"
    if safe_file(home, path):
        try:
            if path.stat().st_size <= LIMIT:
                rows = read_json(path)["entries"]
                return {
                    r["sessionId"]: explicit_title(r.get("customTitle")) or title(r.get("summary"))
                    for r in rows
                    if isinstance(r, dict) and r.get("sessionId")
                }
        except (ValueError, KeyError, OSError, TypeError):
            pass
    return {}


def read_json(path):
    with open_log(path) as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("历史索引过长")
    return json.loads(raw)


DSH_ID = re.compile(r"(?:session-)?[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def dsh_meta(home, sid):
    if not DSH_ID.fullmatch(sid):
        return {}
    path = home / ".dsh/storages/session_projcache/sessions" / (sid + ".json")
    if safe_file(home, path):
        try:
            st = path.stat()
            if st.st_size <= LIMIT:
                return read_projection(path, st.st_size, file_mark(st))
        except (ValueError, TypeError, AttributeError, KeyError, OSError, RecursionError):
            pass
    return {}


@lru_cache(maxsize=128)
def read_projection(path, size, stamp):
    record = read_json(path)["record"]
    rows = record["rows"]
    tokens = rows.get("tokenUsage", {})
    totals = tokens.get("val", {}).get("totals", {})
    total = sum(
        v
        for k, v in totals.items()
        if k in ("uncachedInputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens")
        and type(v) is int
        and v >= 0
    )
    cwd = record.get("identity", {}).get("cwd")
    return dict(
        title=title(rows.get("title", {}).get("val")),
        cwd=cwd if isinstance(cwd, str) else "",
        tokens=total,
        seq=tokens.get("seq"),
    )


def session_ref(engine, sid):
    return hashlib.sha256(f"{engine}:{sid}".encode()).hexdigest()


def session_key(engine, source):
    return hashlib.sha256((engine + str(source)).encode()).hexdigest()[:24]


def source_files(home, parent, pattern):
    try:
        checked_stat(home, parent, directory=True)
    except (OSError, ValueError):
        return
    pending = [(parent, tuple(pattern.split("/")))]
    while pending:
        directory, parts = pending.pop()
        segment, *remaining = parts
        if not remaining:
            yield from directory.glob(segment)
            continue
        if segment == "**":
            pending.append((directory, remaining))
            candidates = directory.glob("*")
            remaining = parts
        else:
            candidates = directory.glob(segment)
        for child in candidates:
            try:
                info = child.lstat()
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode) and not is_link(info):
                pending.append((child, remaining))


class Library:
    def __init__(self, home=None, archive_log=None):
        self.home = Path(home).absolute() if home is not None else Path.home()
        self.scan_lock = threading.RLock()
        self.archived = set()
        if archive_log is not None:
            archive_log = Path(archive_log).absolute()
        data_dir = archive_log.parent if archive_log else self.home / ".tianshu"
        self.title_file = data_dir / "titles.json"
        self.overrides = {}
        if os.path.lexists(self.title_file):
            try:
                values = read_json(self.title_file)
                if not isinstance(values, dict) or any(
                    not isinstance(v, str) or not v.isprintable() or not 0 < len(v) <= 80
                    for v in values.values()
                ):
                    raise ValueError
                self.overrides = values
            except (OSError, ValueError, RecursionError):
                self.overrides = None
        if archive_log and safe_file(Path(archive_log.anchor), archive_log):
            with open_log(archive_log) as stream:
                for line in stream:
                    if b'"session-archive"' not in line:
                        continue
                    try:
                        row = json.loads(line)
                        if row.get("type") == "session-archive" and row.get("status") == "ok":
                            self.archived.add(row["sessionRef"])
                    except (ValueError, AttributeError, KeyError, TypeError):
                        continue
        self.data = {}
        self.paths = {}
        self.cache = {}
        self.titles = {}
        self.agy = {}
        self.ready = False
        self.errors = 0

    def sources(self):
        patterns = (
            ("claude", ".claude/projects", "*/*.jsonl"),
            ("codex", ".codex/sessions", "**/*.jsonl"),
            ("antigravity", ".gemini/antigravity-cli/brain", "*/.system_generated/logs/transcript.jsonl"),
            ("dsh", ".dsh/sessions", "**/session*.jsonl.zstd"),
            ("dsh", ".dsh/sessions", "**/*.jsonl"),
        )
        idx = self.home / ".dsh-tui/session-index.json"
        entries = {}
        if safe_file(self.home, idx):
            try:
                entries = read_json(idx).get("entries", {})
            except (ValueError, OSError, AttributeError):
                pass
        seen = set()
        for e, directory, pattern in patterns:
            for f in source_files(self.home, self.home / directory, pattern):
                if safe_file(self.home, f):
                    sid = f.parents[2].name if e == "antigravity" else f.stem
                    if e == "dsh" and f.suffix == ".zstd":
                        sid = f.parent.name
                        if not DSH_ID.fullmatch(sid):
                            continue
                    if e == "dsh":
                        seen.add(sid)
                    extra = entries.get(sid) if e == "dsh" and isinstance(entries, dict) else None
                    yield e, f, sid, extra if isinstance(extra, dict) else {}
        if isinstance(entries, dict):
            for sid, v in entries.items():
                if (
                    sid not in seen
                    and isinstance(sid, str)
                    and isinstance(v, dict)
                    and session_ref("dsh", sid) not in self.archived
                ):
                    yield "dsh", None, sid, v
        for engine, (sources, _) in _engine_extensions.copy().items():
            for path, sid in sources(self.home):
                path = Path(path)
                if isinstance(sid, str) and safe_file(self.home, path):
                    yield engine, path, sid, {}

    def publish(self, key, row):
        override = (self.overrides or {}).get(f"{row['engine']}:{row['sid']}")
        self.data[key] = {**row, "title": override} if override else row

    def forget(self, key):
        path = self.paths.get(key)
        if path and path.suffix == ".zstd":
            invalidate_dsh(path)
        for entries in (self.data, self.paths, self.cache, self.titles):
            entries.pop(key, None)

    def scan(self):
        with self.scan_lock:
            self._scan()

    def _scan(self):
        current = set()
        self.errors = 0
        claude = {}
        codex = None

        def priority(source):
            try:
                if source[0] == "dsh":
                    return -1
                return source[1].stat().st_size if source[1] else 0
            except OSError:
                return 0

        for e, f, sid, extra in sorted(self.sources(), key=priority):
            key = session_key(e, f or sid)
            current.add(key)
            try:
                if f:
                    self.index(key, f, e, sid)
                    x = self.data[key]
                    explicit, generated, first = self.titles[key]
                    indexed = ""
                    if e == "claude":
                        if f.parent not in claude:
                            claude[f.parent] = claude_index(self.home, f.parent)
                        indexed = claude[f.parent].get(sid, "")
                    elif e == "codex":
                        if codex is None:
                            codex = codex_titles(self.home)
                        indexed = codex.get(x["sid"], "")
                    elif e == "antigravity":
                        indexed = annotation_title(self.home, sid) or title(
                            (self.agy or {}).get(sid, {}).get("title")
                        )
                    elif e == "dsh":
                        meta = dsh_meta(self.home, sid)
                        indexed = meta.get("title") or title(extra.get("title")) or title(extra.get("name"))
                        cwd = x.get("logCwd") or meta.get("cwd") or extra.get("cwd") or ""
                        tokens = x.get("logTokens", 0)
                        if meta.get("tokens") and meta.get("seq") == x.get("seq"):
                            tokens = meta["tokens"]
                        x = {**x, "cwd": cwd if isinstance(cwd, str) else "", "tokens": tokens}
                    self.publish(key, {**x, "title": explicit or generated or indexed or first})
                    self.archived.discard(session_ref(e, x["sid"]))
                else:
                    row = dict(
                        key=key,
                        sid=sid,
                        engine=e,
                        title=title(extra.get("title") or extra.get("name") or sid),
                        cwd=extra.get("cwd", ""),
                        time=0,
                        count=0,
                        tokens=0,
                        indexOnly=True,
                    )
                    self.publish(key, row)
            except (OSError, ValueError, TypeError, AttributeError, RecursionError):
                self.errors += 1
                if f and f.suffix == ".zstd":
                    self.forget(key)
        for key in set(self.data) - current:
            self.forget(key)
        self.ready = True

    def index(self, key, f, e, sid):
        st = checked_stat(self.home, f)
        mark = file_mark(st)
        old, pos, seen = self.cache.get(key, (None, 0, set()))
        if old == mark:
            return
        compressed = e == "dsh" and f.suffix == ".zstd"
        if compressed or not old or old[2:4] != mark[2:4] or old[0] >= mark[0] or not pos:
            pos = 0
            seen = set()
            x = dict(key=key, engine=e, sid=sid, title="", cwd="", tokens=0, count=0)
            explicit = generated = first = ""
        else:
            x = self.data[key].copy()
            explicit, generated, first = self.titles[key]
            seen = seen.copy()
        x["time"] = int(st.st_mtime)
        with log_stream(f, e) as g:
            size = g.seek(0, os.SEEK_END) if compressed else st.st_size
            g.seek(pos)
            checkpoint = pos
            while g.tell() < size:
                is_header = compressed and g.tell() == 0
                line = g.readline(LIMIT + 1)
                if is_header and len(line) > LIMIT:
                    raise ValueError("DSH 会话头过长")
                if not line:
                    break
                if len(line) > LIMIT:
                    while line and not line.endswith(b"\n"):
                        line = g.readline(LIMIT)
                    pos = g.tell()
                    continue
                if line.endswith(b"\n"):
                    pos = g.tell()
                o, rows = parse(line, e, indexing=True)
                p = o.get("payload") or {}
                t = o.get("type")
                m = o.get("message") or {}
                if not isinstance(p, dict):
                    p = {}
                if not isinstance(m, dict):
                    m = {}
                if t == "session_meta" and e == "codex":
                    x["sid"] = p.get("id") or p.get("session_id") or sid
                if not x["cwd"]:
                    x["cwd"] = o.get("cwd") or p.get("cwd") or ""
                if e == "claude" and o.get("sessionId", sid) == sid:
                    if t == "custom-title":
                        explicit = explicit_title(o.get("customTitle")) or explicit
                    elif t in ("ai-title", "agent-name", "summary"):
                        field = {"ai-title": "aiTitle", "agent-name": "agentName", "summary": "summary"}[t]
                        generated = title(o.get(field) or o.get("title")) or generated
                if e == "dsh":
                    if compressed and (
                        (is_header and t != "session") or (t == "session" and o.get("id") != sid)
                    ):
                        raise ValueError("DSH 日志与会话目录不匹配")
                    data = o.get("data") or {}
                    if t == "session" and o.get("origin") == "subagent":
                        x["resumeBlocked"] = "DSH 子代理会话仅可阅读，请在主会话续接"
                        parent = o.get("parentSession")
                        if isinstance(parent, str) and DSH_ID.fullmatch(parent) and parent != sid:
                            x["parentSession"] = parent
                    elif t == "agent-preset/selected" or (t == "session" and "agentPreset" in o):
                        x["resumeBlocked"] = "DSH headless 不支持续接使用专属预设的会话"
                    elif t == "session" and not o.get("cwd"):
                        x["resumeBlocked"] = "DSH 日志缺少原工作目录，不能原位续接"
                    if type(o.get("seq")) is int:
                        x["seq"] = o["seq"]
                    if t == "assistant/message":
                        total = (data.get("usage") or {}).get("totalTokens")
                        if type(total) is int and total > 0:
                            x["logTokens"] = x.get("logTokens", 0) + total
                    if t == "session/title":
                        generated = title(data.get("title")) or generated
                    explicit = title(o.get("title")) or title(o.get("name")) or explicit
                if not first:
                    for r in rows:
                        if r["role"] == "user" and (candidate := title(r["text"])):
                            first = candidate
                            break
                x["title"] = explicit or generated or x["title"] or first
                x["count"] += sum(r["role"] in ("user", "assistant") for r in rows)
                if t == "assistant" or t == "PLANNER_RESPONSE":
                    u = m.get("usage") or o
                    mid = m.get("id")
                    total = sum(
                        int(u.get(k) or 0)
                        for k in (
                            "input_tokens",
                            "output_tokens",
                            "cache_read_input_tokens",
                            "cache_creation_input_tokens",
                            "cache_read_tokens",
                        )
                    )
                    if total and (not mid or mid not in seen):
                        x["tokens"] += total
                        if mid:
                            seen.add(mid)
                if p.get("type") == "token_count":
                    x["tokens"] = ((p.get("info") or {}).get("total_token_usage") or {}).get(
                        "total_tokens"
                    ) or x["tokens"]
                if pos - checkpoint > 8 * MB and not compressed:
                    # Until commit, retries must see the row matching the cached cursor and seen IDs.
                    if not old:
                        self.publish(key, {**x, "indexing": True})
                    checkpoint = pos
                    time.sleep(0)
        x.pop("indexing", None)
        if e == "dsh":
            x["logCwd"] = x["cwd"]
        self.paths[key] = f
        self.publish(key, x)
        self.titles[key] = (explicit, generated, first)
        self.cache[key] = (mark, pos if pos == st.st_size else 0, seen)

    def get(self, key):
        x = self.data.get(key)
        f = self.paths.get(key)
        if not x or not f or not safe_file(self.home, f):
            raise ValueError("没有可读的本机日志")
        return x, f

    def loop(self):
        while True:
            try:
                self.scan()
            except OSError:
                self.errors += 1
            time.sleep(6)
