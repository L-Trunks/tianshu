import hashlib
import json
import os
import queue
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import history
import notification_channels as channels

if os.name == "nt":
    try:
        import win32file
    except ImportError:
        win32file = None
else:
    win32file = None

TYPES = {
    "job.completed": ("task", "success", "completed", "任务完成"),
    "job.failed": ("task", "error", "failed", "任务失败"),
    "job.cancelled": ("task", "warning", "failed", "任务中断"),
    "job.needs_attention": ("attention", "warning", "attention", "需要确认"),
    "system.alert": ("system", "info", "system", "系统通知"),
}
DEFAULTS = dict(
    enabled=True,
    completed=True,
    failed=True,
    attention=True,
    system=True,
    muted=False,
    dnd=False,
    dnd_start="23:00",
    dnd_end="08:00",
    urgent=True,
    sound=False,
    vibrate=False,
    desktop=False,
    webhook_enabled=False,
    webhook_kind="generic",
    webhook_types=list(TYPES),
)
DEVICE = re.compile(r"[a-zA-Z0-9_-]{8,96}")
ATTENTION = re.compile(
    r"等待(?:用户|人工|你的?)?(?:确认|授权|选择|审批|回复)"
    r"|(?:请|需要)(?:你|您|用户|人工|先)?(?:确认|拍板|选择|授权|批准|回复编号)"
    r"|是否(?:允许|继续|确认)|权限(?:不足|被拒绝|策略拒绝)|安全(?:策略|守卫|钩子).{0,10}拦截"
    r"|permission denied|(?:approval|confirmation) (?:required|needed)|requires? (?:your )?approval"
    r"|waiting for (?:user|confirmation|approval)|\[y/n\]",
    re.I,
)


def without_relay(settings):
    if not isinstance(settings, dict):
        return settings
    settings = settings.copy()
    settings.pop("relay", None)
    if isinstance(settings.get("webhook_types"), list):
        settings["webhook_types"] = [t for t in settings["webhook_types"] if t != "relay.received"]
    return settings


def needs_attention(text):
    return bool(
        ATTENTION.search(text)
        or (
            re.search(r"(?m)^\s*1[.、)]", text)
            and re.search(r"(?m)^\s*2[.、)]", text)
            and re.search("选哪|选一个|回复|决定|任选|拍板", text)
        )
    )


def silent(settings, typ, severity, now=None):
    if settings["urgent"] and (typ in ("job.failed", "job.needs_attention") or severity == "error"):
        return False
    start, end = settings["dnd_start"], settings["dnd_end"]
    current = (now or datetime.now()).strftime("%H:%M")
    inside = start <= current < end if start <= end else current >= start or current < end
    return settings["muted"] or (settings["dnd"] and inside)


def atomic(path, value):
    path = Path(path).absolute()
    history.checked_stat(Path(path.anchor), path.parent, directory=True)
    data = channels.encode(value)
    tmp = path.with_name(uuid.uuid4().hex + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(tmp, flags, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(4):
        try:
            if win32file is not None:
                win32file.MoveFileEx(
                    str(tmp),
                    str(path),
                    win32file.MOVEFILE_REPLACE_EXISTING | win32file.MOVEFILE_WRITE_THROUGH,
                )
            else:
                os.replace(tmp, path)
            break
        except Exception as exc:
            if attempt == 3 or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            # A reader or scanner can briefly block replacement on Windows.
            time.sleep(0.01 * 4**attempt)
    if os.name == "posix":
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def load(path, default):
    try:
        with history.open_log(Path(path).absolute()) as stream:
            return json.load(stream)
    except FileNotFoundError:
        return default


class Worker:
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = queue.Queue(64)
        self.active = False

    def submit(self, fn, *args, **kwargs):
        with self.lock:
            if self.pending.full():
                return False
            self.pending.put_nowait((fn, args, kwargs))
            if not self.active:
                self.active = True
                threading.Thread(target=self.run, daemon=True, name="天枢通知").start()
            return True

    def run(self):
        while True:
            with self.lock:
                if self.pending.empty():
                    self.active = False
                    return
                fn, args, kwargs = self.pending.get_nowait()
            try:
                fn(*args, **kwargs)
            except Exception:
                pass
            finally:
                self.pending.task_done()


class Notifications:
    def __init__(self, base, protected=()):
        self.base = Path(base).absolute()
        self.library = None
        self.protected = tuple(protected)
        self.channel_secrets = ()
        self.condition = threading.Condition()
        self.streams = threading.BoundedSemaphore(24)
        self.workers = {k: Worker() for k in ("events", "desktop", "webhook")}
        self.push_workers = [Worker() for _ in range(4)]
        self.channels = {"push": "未发送", "desktop": "未发送", "webhook": "未发送"}
        self.revision = 0
        self.rows = []
        self.seq = 0
        self.settings = dict(DEFAULTS, webhook_types=list(TYPES))
        self.subs = {}
        self.vapid = None
        self.available = False
        try:
            data = load(self.base / "notifications.json", {"seq": 0, "items": []})
            self.rows = [r for r in data["items"] if r.get("type") != "relay.received"][-300:]
            self.seq = data["seq"]
            self.settings.update(without_relay(load(self.base / "notification_settings.json", {})))
            self.subs = load(self.base / "push_subscriptions.json", {})
            self.vapid = load(self.base / "vapid.json", None)
            self.available = True
        except Exception:
            self.settings["enabled"] = False
        if self.settings.get("webhook_secret"):
            try:
                self.channel_secrets = tuple(
                    channels.reveal(self.settings["webhook_secret"], base=self.base).values()
                )
            except Exception:
                self.channels["webhook"] = "通知密钥不可用"

    def drain(self):
        for worker in (*self.workers.values(), *self.push_workers):
            worker.pending.join()

    def _safe(self, text, limit):
        if not isinstance(text, str):
            raise ValueError("文字格式不正确")
        for value in (*self.protected, *self.channel_secrets):
            if value:
                text = text.replace(value, "[已隐藏]")
        text = re.sub(r"https?://\S+", "[链接]", text, flags=re.I)
        return " ".join(history.clean(text).split())[:limit]

    def _save(self, rows, seq):
        if not self.available:
            raise OSError("通知存储不可用")
        atomic(self.base / "notifications.json", dict(seq=seq, items=rows))
        self.rows, self.seq = rows, seq
        self.condition.notify_all()

    def _settings(self):
        result = {k: self.settings[k] for k in DEFAULTS}
        result.update(
            webhook_configured=bool(self.settings.get("webhook_secret")),
            webhook_host=self.settings.get("webhook_host", ""),
        )
        return result

    def snapshot(self, since=0):
        with self.condition:
            items = [r for r in reversed(self.rows) if not r["dismissed"]]
            return dict(
                items=[r for r in items if r["seq"] > since],
                seq=self.seq,
                unread=sum(not r["read_at"] for r in items),
                settings=self._settings(),
                channels=self.channels.copy(),
            )

    def change(self, operation, key=None):
        if operation not in ("read", "dismiss", "read-all", "clear-read"):
            raise ValueError("不支持的通知操作")
        if operation in ("read", "dismiss") and not isinstance(key, str):
            raise ValueError("需要通知 ID")
        with self.condition:
            rows = []
            for r in self.rows:
                if operation == "clear-read" and (r["read_at"] or r["dismissed"]):
                    continue
                if operation == "read-all" or (operation == "read" and key == r["id"]):
                    r = dict(r, read_at=r["read_at"] or time.time())
                if operation == "dismiss" and key == r["id"]:
                    r = dict(r, dismissed=True)
                rows.append(r)
            if rows != self.rows:
                self._save(rows, self.seq)
                self.revision += 1

    def update(self, patch):
        if not self.available:
            raise OSError("通知存储不可用")
        patch = without_relay(patch)
        if not isinstance(patch, dict) or set(patch) - DEFAULTS.keys() - {
            "webhook_url",
            "webhook_token",
        }:
            raise ValueError("未知通知设置")
        with self.condition:
            opts = self.settings.copy()
            for k, v in patch.items():
                if k not in DEFAULTS:
                    continue
                if isinstance(DEFAULTS[k], bool) and type(v) is not bool:
                    raise ValueError("请使用布尔开关")
                if k in ("dnd_start", "dnd_end") and (
                    not isinstance(v, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", v)
                ):
                    raise ValueError("请设置正确的免打扰时间")
                if k == "webhook_kind" and v not in channels.KINDS:
                    raise ValueError("未知 Webhook 模板")
                if k == "webhook_types" and (
                    not isinstance(v, list)
                    or len(v) > len(TYPES)
                    or not all(isinstance(t, str) and t in TYPES for t in v)
                ):
                    raise ValueError("订阅类型不正确")
                opts[k] = v
            url = patch.get("webhook_url", "")
            token = patch.get("webhook_token", "")
            if (
                not isinstance(token, str)
                or not isinstance(url, str)
                or len(token) > 2048
                or not re.fullmatch("[!-~]*", token)
            ):
                raise ValueError("Webhook 配置格式错误")
            if url or token:
                if url:
                    host = channels.endpoint(url).hostname
                secret = {}
                if opts.get("webhook_secret"):
                    try:
                        secret = channels.reveal(opts["webhook_secret"], base=self.base)
                    except Exception:
                        if not url:
                            raise OSError("通知密钥不可用，请重新填写 Webhook 地址") from None
                if url and secret.get("url") != url:
                    secret = {"url": url}
                if token:
                    secret["token"] = token
                opts["webhook_host"] = host if url else channels.endpoint(secret.get("url")).hostname
                opts["webhook_secret"] = channels.protect(secret, base=self.base)
            if opts["webhook_enabled"] and not opts.get("webhook_secret"):
                raise ValueError("请先填写 HTTPS Webhook 地址")
            atomic(self.base / "notification_settings.json", opts)
            if url or token:
                self.channel_secrets = tuple(secret.values())
            self.settings = opts
            self.revision += 1
            self.condition.notify_all()

    def public_key(self):
        with self.condition:
            if not self.available:
                raise OSError("通知存储不可用")
            if not self.vapid:
                key = channels.vapid_key(base=self.base)
                atomic(self.base / "vapid.json", key)
                self.vapid = key
            else:
                try:
                    channels.reveal(self.vapid["private"], base=self.base)
                except Exception:
                    raise OSError("推送密钥不可用") from None
            return self.vapid["public"]

    def subscribe(self, device, subscription):
        if not isinstance(device, str) or not DEVICE.fullmatch(device):
            raise ValueError("设备标识不正确")
        sub = channels.validate_subscription(subscription)
        with self.condition:
            self.public_key()
            if device not in self.subs and len(self.subs) >= 32:
                raise ValueError("订阅设备数量已达上限")
            subs = {**self.subs, device: channels.protect(sub, base=self.base)}
            atomic(self.base / "push_subscriptions.json", subs)
            self.subs = subs

    def unsubscribe(self, device, expected=None):
        if not isinstance(device, str) or not DEVICE.fullmatch(device):
            raise ValueError("设备标识不正确")
        with self.condition:
            if device not in self.subs or (expected is not None and self.subs[device] != expected):
                return
            subs = self.subs.copy()
            subs.pop(device)
            atomic(self.base / "push_subscriptions.json", subs)
            self.subs = subs

    def _enabled(self, opts, kind):
        return opts["enabled"] and opts[TYPES[kind][2]]

    def emit(
        self,
        typ,
        *,
        title,
        body="",
        severity=None,
        source="天枢",
        engine="",
        session_id="",
        job_id="",
        cwd="",
        dedupe_key="",
        private=False,
    ):
        category, level, _, _ = TYPES[typ]
        if severity is not None and severity not in ("info", "warning", "error", "success"):
            raise ValueError("通知级别不正确")
        severity = severity or level
        if not isinstance(dedupe_key, str):
            raise ValueError("去重标识不正确")
        action = None
        if session_id and engine:
            action = dict(kind="session", engine=engine, session_id=session_id)
        elif job_id:
            action = dict(kind="task", job_id=job_id)
        with self.condition:
            title = self._safe(title, 100)
            body = self._safe(body, 240)
            source = self._safe(source, 48)
            if not title:
                raise ValueError("请填写通知标题")
            dedupe = hashlib.sha256(
                channels.encode([typ, dedupe_key or [title, body, source, job_id]])
            ).hexdigest()
            settings = self.settings
            if not self._enabled(settings, typ):
                return None
            now = time.time()
            for r in reversed(self.rows):
                if now - r["created_at"] > 20:
                    break
                if r["dedupe_key"] == dedupe:
                    return r
            row = dict(
                id=uuid.uuid4().hex,
                seq=self.seq + 1,
                type=typ,
                category=category,
                severity=severity,
                title=title,
                body=body,
                source=source,
                engine=engine,
                session_id=session_id,
                job_id=job_id,
                cwd=self._safe(cwd, 500),
                action=action,
                created_at=now,
                read_at=None,
                dismissed=False,
                dedupe_key=dedupe,
                silent=silent(settings, typ, severity),
            )
            self._save([*self.rows[-299:], row], row["seq"])
            if not row["silent"]:
                if settings["desktop"]:
                    self._queue("desktop", row)
                outbound = dict(row, title=TYPES[typ][3], body="请打开天枢查看详情") if private else row
                if settings["webhook_enabled"] and typ in settings["webhook_types"]:
                    self._queue("webhook", outbound)
                for i, (device, encrypted) in enumerate(self.subs.items()):
                    self._queue("push", outbound, device, encrypted, lane=i % len(self.push_workers))
            return row

    def _queue(self, channel, row, device="", subscription="", test=False, lane=0):
        worker = self.push_workers[lane] if channel == "push" else self.workers[channel]
        if not worker.submit(self._deliver, channel, row, self.settings, device, subscription, test):
            self.channels[channel] = "繁忙，已跳过"
            self.revision += 1
            self.condition.notify_all()

    def _deliver(self, channel, row, settings, device, subscription, test):
        try:
            with self.condition:
                opts = self.settings
                if not self._enabled(opts, row["type"]) or silent(opts, row["type"], row["severity"]):
                    return
                if channel == "desktop" and not opts["desktop"]:
                    return
                if channel == "webhook" and (
                    not opts["webhook_enabled"]
                    or opts.get("webhook_secret") != settings.get("webhook_secret")
                    or (not test and row["type"] not in opts["webhook_types"])
                ):
                    return
                if channel == "push" and self.subs.get(device) != subscription:
                    return
            if channel == "desktop":
                channels.desktop(row)
                status = 200
            elif channel == "webhook":
                status = channels.webhook(opts, row, base=self.base)
            else:
                data = {
                    k: row[k]
                    for k in ("id", "title", "body", "action", "created_at", "severity", "category")
                }
                data["unread"] = self.snapshot()["unread"]
                status = channels.webpush(
                    channels.reveal(subscription, base=self.base), self.vapid, data, base=self.base
                )
                if status in (404, 410):
                    self.unsubscribe(device, subscription)
            outcome = "已发送" if 200 <= status < 300 else f"HTTP {status}"
        except Exception:
            outcome = "发送失败，请检查服务或网络"
        with self.condition:
            self.channels[channel] = time.strftime("%H:%M:%S") + " · " + outcome
            self.revision += 1
            self.condition.notify_all()

    def test_webhook(self):
        with self.condition:
            if (
                not self.settings["webhook_enabled"]
                or not self._enabled(self.settings, "system.alert")
                or silent(self.settings, "system.alert", "info")
            ):
                raise ValueError("请先启用系统通知与 Webhook 并关闭免打扰")
            row = dict(
                id=uuid.uuid4().hex,
                type="system.alert",
                severity="info",
                category="system",
                title="天枢通道测试",
                body="通知通道连接测试",
                engine="",
                created_at=time.time(),
            )
            self._queue("webhook", row, test=True)

    def observe(self, t, event):
        kind = event.get("type")
        if kind == "result":
            t.notice_ended = True
            return
        if kind == "tool" and event.get("text") in (
            "AskUserQuestion",
            "request_user_input",
            "ask_question",
        ):
            kind = "state"
            event = {"text": "等待用户确认"}
        if kind not in ("text", "error", "state"):
            return
        if t.notice_ended and kind == "text":
            t.notice_first = t.notice_tail = t.notice_error = ""
            t.attention = t.notice_ended = False
        text = event.get("text", "")
        if not isinstance(text, str):
            return
        if kind == "text":
            if "\n" not in t.notice_first and len(t.notice_first) < 160:
                t.notice_first += text[: 160 - len(t.notice_first)]
        if kind == "error":
            t.notice_error = text[:160]
        t.notice_tail = (t.notice_tail + text[-1024:])[-1024:]
        if (
            not t.attention
            and self._enabled(self.settings, "job.needs_attention")
            and needs_attention(t.notice_tail)
        ):
            t.attention_at = time.monotonic()
            t.attention = self.workers["events"].submit(
                self._job, t.meta.copy(), "job.needs_attention", "需要人工确认，请打开会话查看"
            )

    def _job(self, m, typ, detail):
        engine = m.get("engine", "")
        sid = m.get("session") or ("" if m.get("fork") else m.get("resume")) or ""
        title = m.get("title") or "未命名任务"
        if sid and self.library:
            title = next(
                (
                    x["title"]
                    for x in self.library.data.copy().values()
                    if x.get("engine") == engine and x.get("sid") == sid and x.get("title")
                ),
                title,
            )
        self.emit(
            typ,
            title=f"{TYPES[typ][3]} · {title[:70]}",
            body=detail,
            engine=engine,
            session_id=sid,
            job_id=m["id"],
            cwd=m.get("cwd", ""),
            source="任务",
            dedupe_key=m["id"],
            private=m.get("local", False),
        )

    def finished(self, t, interrupted=False):
        m = t.meta
        state = m["status"]
        duration = f"{m.get('seconds', 0)} 秒"
        if state == "succeeded":
            if t.attention and time.monotonic() - t.attention_at < 20:
                return
            typ = "job.completed"
            if t.attention:
                message = t.notice_tail.strip().rsplit("\n", 1)[-1] or "执行结束"
            else:
                message = t.notice_first.strip().split("\n", 1)[0] or "执行结束"
        elif state == "stopped":
            typ = "job.cancelled"
            message = "打断改派" if interrupted else "手动停止"
        else:
            typ = "job.failed"
            message = t.notice_error or t.failure or ("主机服务重启，任务中断" if state == "interrupted" else "执行异常")
            if m.get("code") is not None:
                message = f"退出码 {m['code']} · {message}"
        self._job(m, typ, duration + " · " + message)

    def stream(self, h, since):
        if not self.streams.acquire(False):
            return h.error(429, "通知连接已满，请稍后重试")
        try:
            deadline = time.monotonic() + 25
            # Changes during a reconnect gap can have no new sequence ID.
            rev = -1
            h.close_connection = True
            h.headers_for(
                200,
                "text/event-stream; charset=utf-8",
                extra={"X-Accel-Buffering": "no", "Connection": "close"},
            )
            h.wfile.write(b"retry: 3000\n\n")
            h.wfile.flush()
            while not h.server.closing.is_set():
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                with self.condition:
                    if self.seq <= since and rev == self.revision and not h.server.closing.is_set():
                        self.condition.wait(min(left, 5))
                    rows = [r for r in self.rows if r["seq"] > since and not r["dismissed"]]
                    sync = rev != self.revision or since > self.seq or (self.seq > since and not rows)
                    rev = self.revision
                    since = self.seq
                for row in rows:
                    if h.server.closing.is_set():
                        return
                    h.wfile.write(
                        b"id: " + str(row["seq"]).encode() + b"\ndata: " + channels.encode(row) + b"\n\n"
                    )
                if h.server.closing.is_set():
                    break
                if sync:
                    h.wfile.write(b"id: " + str(since).encode() + b"\nevent: sync\ndata: {}\n\n")
                if not rows and not sync:
                    h.wfile.write(b": keepalive\n\n")
                h.wfile.flush()
        except (ConnectionError, TimeoutError):
            pass
        finally:
            self.streams.release()

    def route(self, h, path, q, post, local=False):
        suffix = path.removeprefix("/api/notifications")
        if not post:
            if suffix == "/vapid-key":
                return h.reply(dict(publicKey=self.public_key()))
            if suffix not in ("", "/stream"):
                return h.error(405, "不支持此请求方式")
            cursor = q.get("since", ["0"])[0]
            if suffix == "/stream":
                cursor = h.headers.get("Last-Event-ID") or cursor
            if not re.fullmatch("[0-9]{1,18}", cursor):
                return h.error(400, "无效通知游标")
            if suffix == "/stream":
                return self.stream(h, int(cursor))
            return h.reply(self.snapshot(int(cursor)))
        lengths = h.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in h.headers
            or len(lengths) != 1
            or not re.fullmatch("[0-9]{1,5}", lengths[0])
            or not 0 < int(lengths[0]) <= 16384
            or h.headers.get_content_type() != "application/json"
        ):
            return h.error(400, "请提交不超过 16 KiB 的 JSON")
        try:
            length = int(lengths[0])
            raw = h.rfile.read(length)
            if len(raw) != length:
                raise ValueError
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
            channels.encode(data)
        except (ValueError, RecursionError):
            return h.error(400, "通知参数不正确")
        if suffix == "/emit":
            if (
                set(data) - {"title", "body", "source", "severity", "dedupe_key", "type"}
                or data.get("type", "system.alert") != "system.alert"
                or data.get("severity", "info") not in ("info", "warning", "error")
            ):
                return h.error(400, "仅允许发送系统消息")
            data.pop("type", None)
            data.setdefault("source", "本机脚本" if local else "网页")
            if "title" not in data:
                return h.error(400, "请填写标题")
            row = self.emit("system.alert", **data)
            return h.reply(dict(ok=True, accepted=bool(row)))
        if suffix == "/settings":
            self.update(data)
        elif suffix == "/test":
            test_item = self.emit(
                "system.alert",
                title="天枢测试通知",
                body="通知中心已连接",
                source="网页",
                dedupe_key=uuid.uuid4().hex,
            )
            return h.reply(dict(self.snapshot(), test_item=test_item))
        elif suffix in ("/read", "/dismiss", "/read-all", "/clear-read"):
            self.change(suffix[1:], data.get("id"))
        elif suffix == "/push/subscribe":
            self.subscribe(data.get("device_id"), data.get("subscription"))
            return h.reply({"ok": True})
        elif suffix == "/push/unsubscribe":
            self.unsubscribe(data.get("device_id"))
            return h.reply({"ok": True})
        elif suffix == "/webhook/test":
            self.test_webhook()
            return h.reply({"ok": True})
        else:
            return h.error(404, "没有此通知入口")
        return h.reply(self.snapshot())
