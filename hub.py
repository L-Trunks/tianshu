import os, time, secrets, hmac, json, threading, socket, subprocess, logging, ipaddress, re
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from collections import deque
from markdown_it import MarkdownIt
import psutil

import config
import commands
import notifications
import notification_channels
import jobs
import history
import media
import speech
import relay
import polish
import session_archive
import engines

VERSION = "17-tianshu"
LOCAL_API = {"/api/notifications/emit", "/api/relay/file", "/api/relay/text"}
WEB = Path(__file__).resolve().parent / "web"
LIFE = 2592000
ASSETS = {
    "index.html": "text/html",
    "app.js": "text/javascript",
    "app.css": "text/css",
    "manifest.webmanifest": "application/manifest+json",
    "icon.svg": "image/svg+xml",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "sw.js": "text/javascript",
}
MD = (
    MarkdownIt("commonmark", {"html": False, "maxNesting": 16})
    .disable(["image", "link", "autolink"])
    .enable("table")
)


def encode(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":")).encode("utf8", "replace")


def gpu_stats():
    try:
        row = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            timeout=4,
            creationflags=jobs.NO_WINDOW,
            stderr=subprocess.DEVNULL,
            text=True,
        ).splitlines()[0]
        name, used, total, temp = row.rsplit(",", 3)
        return {"gpu_name": name.strip(), "gpu": [int(used), int(total), temp.strip()]}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return {}


def projects():
    out = []
    for f in jobs.ROOT.iterdir():
        try:
            if f.is_dir() and not f.name.startswith("_"):
                out.append(jobs.allowed(str(f)))
        except (OSError, ValueError):
            continue
    return [str(jobs.ROOT), *map(str, sorted(out, key=lambda p: -p.stat().st_mtime))]


class App:
    def __init__(self, settings):
        self.config = settings
        jobs.ROOT = settings.root
        jobs.EXCLUDED = (settings.data_dir, settings.trash_dir)
        base = self.base = settings.data_dir
        base.mkdir(exist_ok=True, parents=True, mode=0o700)
        auth = base / "auth.json"
        if not auth.exists():
            with open(auth, "x", encoding="utf8", opener=lambda p, flags: os.open(p, flags, 0o600)) as g:
                json.dump(
                    dict(
                        pin=f"{secrets.randbelow(1000000):06d}",
                    ),
                    g,
                    indent=2,
                )
        with media.open_regular(auth) as stream:
            pin = json.load(stream)["pin"]
        if not isinstance(pin, str) or not re.fullmatch("[0-9]{6}", pin):
            raise ValueError("Invalid PIN file")
        self.auth = dict(pin=pin, token=secrets.token_urlsafe(40), sign=secrets.token_hex(32))
        self.fail = deque()
        self.guard = threading.Lock()
        self.lib = history.Library(Path.home(), archive_log=base / "audit.jsonl")
        self.relay = relay.Relay(base / "relay", settings.trash_dir)
        self.studio = polish.Studio(base, settings.trash_dir, (self.auth["token"], self.auth["sign"]))
        self.speech_ready = False
        self.notifications = notifications.Notifications(base, tuple(self.auth.values()))
        self.notifications.library = self.lib
        self.queue = jobs.Queue(base, self.lib, notifications=self.notifications)
        self.commands = commands.Commands(self)
        self.agents = None
        self.agents_at = 0
        self.agy = {}
        self.stats = {}
        self.page_slots = threading.BoundedSemaphore(3)
        self.voice_slots = threading.BoundedSemaphore(2)

    def verify(self, code):
        with self.guard:
            now = time.monotonic()
            while self.fail and now - self.fail[0] > 300:
                self.fail.popleft()
            if len(self.fail) >= 6:
                return 429
            if isinstance(code, str) and code.isascii() and hmac.compare_digest(code, self.auth["pin"]):
                return 200
            self.fail.append(now)
            return 401

    def sign(self, msg):
        return hmac.digest(self.auth["sign"].encode(), msg.encode(), "sha256").hex()

    def issue(self, host):
        s = f"{int(time.time())+LIFE}.{secrets.token_hex(16)}"
        return s + "." + self.sign(host + s)

    def valid(self, cookie, host):
        try:
            c = SimpleCookie(cookie)["hub"].value
            a, b, sig = c.split(".")
            return int(a) > time.time() and hmac.compare_digest(sig, self.sign(host + a + "." + b))
        except Exception:
            return False

    def monitor(self):
        self.speech_ready = speech.available()
        while True:
            try:
                self.stats = dict(
                    cpu=psutil.cpu_percent(), ram=psutil.virtual_memory().percent, **gpu_stats()
                )
            except Exception:
                logging.exception("monitor")
            time.sleep(10)

    def monitor_agents(self, engine):
        while True:
            try:
                if engine == "claude":
                    self.agents = jobs.agents()
                    self.agents_at = time.monotonic()
                else:
                    self.agy = self.lib.agy = jobs.agy_sessions()
            except Exception:
                logging.exception("monitor %s", engine)
            time.sleep(6 if engine == "claude" else 10)

    def sessions(self, include_empty=False):
        agents = self.queue.external_agents(self.agents)
        live = {a["sessionId"]: a for a in agents or [] if jobs.occupied(a["sessionId"], [a])}
        workdirs = {}
        items = []
        blocked = session_archive.busy_sessions(self.queue)
        hidden = 0
        for x in self.lib.data.copy().values():
            if not include_empty and not x.get("indexOnly") and not x["count"]:
                hidden += 1
                continue
            if x["cwd"] not in workdirs:
                workdirs[x["cwd"]] = jobs.default_dir(x["cwd"])
            a = live.get(x["sid"], {}) if x["engine"] == "claude" else {}
            if x["engine"] == "antigravity":
                state = self.agy.get(x["sid"], {}).get("state")
                if state in ("active", "busy", "running"):
                    a = {"kind": "agy", "state": state}
            items.append(
                {
                    **x,
                    "workdir": workdirs[x["cwd"]],
                    "commandSettings": self.commands.options.get(f"{x['engine']}:{x['sid']}", {}),
                    "resumable": not x.get("indexOnly")
                    and not x.get("resumeBlocked")
                    and (x["engine"] != "dsh" or bool(history.DSH_ID.fullmatch(x["sid"]))),
                    "occupied": bool(a) and x["engine"] == "claude",
                    "recent": x["engine"] == "antigravity" and time.time() - x["time"] < 15,
                    "kind": a.get("kind", ""),
                    "state": a.get("status") or a.get("state", ""),
                    "unknown": x["engine"] == "claude" and self.agents is None,
                    "deleteBlocked": session_archive.ACTIVE if (x["engine"], x["sid"]) in blocked else "",
                }
            )
        return dict(
            items=sorted(items, key=lambda x: -x["time"]),
            ready=self.lib.ready,
            errors=self.lib.errors,
            hidden=hidden,
        )


class Server(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, *args, **kwargs):
        self.closing = threading.Event()
        self.app = None
        super().__init__(*args, **kwargs)

    def stop_streams(self):
        self.closing.set()
        if self.app:
            with self.app.notifications.condition:
                self.app.notifications.condition.notify_all()

    def shutdown(self):
        self.stop_streams()
        super().shutdown()

    def server_close(self):
        self.stop_streams()
        super().server_close()

    def get_request(self):
        s, a = super().get_request()
        s.settimeout(18)
        return s, a

    def handle_error(self, *args):
        logging.exception("connection")


DICTATION = {
    "/api/transcribe",
    "/api/polish",
    "/api/dictation",
    "/api/dictation/settings",
    "/api/dictation/archive",
}


def direct_loopback(peer, host, port, headers):
    # A local reverse proxy shares the loopback address, but is not a local script.
    if peer != "127.0.0.1" or host != f"127.0.0.1:{port}":
        return False
    prefixes = ("x-forwarded-", "tailscale-", "sec-", "proxy-", "cf-", "x-original-", "x-proxy-")
    excluded = {
        "origin",
        "forwarded",
        "referer",
        "cookie",
        "via",
        "x-real-ip",
        "true-client-ip",
        "x-client-ip",
    }
    return not any(k.lower().startswith(prefixes) or k.lower() in excluded for k in headers)


def local_client(peer, host, port, headers, token):
    if not token or not direct_loopback(peer, host, port, headers):
        return False
    supplied = headers.get("X-Hub-Token", "")
    return supplied.isascii() and hmac.compare_digest(token, supplied)


class Handler(BaseHTTPRequestHandler):
    server_version = "Hub"
    sys_version = ""

    def log_message(self, *args):
        pass

    def headers_for(self, status, mime, length=None, cookie=None, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store, no-transform")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; img-src 'self'; media-src 'self'; connect-src 'self'",
        )
        if length is not None:
            self.send_header("Content-Length", str(length))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def reply(self, obj, status=200, cookie=None):
        data = encode(obj)
        self.headers_for(status, "application/json; charset=utf-8", len(data), cookie)
        self.wfile.write(data)

    def error(self, code, msg):
        self.reply({"error": msg}, code)
        # Windows may reset the socket if a rejected POST's body arrives after close.
        if (
            code in (401, 403)
            and self.command == "POST"
            and (
                self.path in LOCAL_API
                or self.path in ("/api/sessions/delete", "/api/command")
                or self.path.startswith("/api/notifications/")
            )
        ):
            size = self.headers.get("Content-Length", "")
            if re.fullmatch("[0-9]{1,4}", size) and 0 < int(size) <= 1024:
                self.connection.settimeout(0.2)
                try:
                    self.rfile.read(int(size))
                except OSError:
                    pass

    def do_GET(self):
        self.handle_api(False)

    def do_POST(self):
        self.handle_api(True)

    def handle_api(self, post):
        try:
            self.route(post)
        except (ConnectionError, TimeoutError):
            return
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as e:
            self.error(400, str(e)[:180] if isinstance(e, ValueError) else "请求参数不正确")
        except Exception:
            logging.exception("handler")
            self.error(500, "服务异常，请核对主机日志")

    def route(self, post):
        app = self.server.app
        host = self.headers.get("Host", "").lower()
        secure = bool(app.config.domain) and host == app.config.domain
        port = self.server.server_port
        address = self.connection.getsockname()[0]
        literal = f"[{address}]" if ":" in address else address
        suffix = f":{port}" if port != 80 else ""
        allowed = {literal + suffix}
        if ipaddress.ip_address(address).is_loopback:
            allowed.add("localhost" + suffix)
        if len(self.headers.get_all("Host", [])) != 1 or not (secure or host in allowed):
            return self.error(403, "主机名不匹配")
        if (
            len(self.headers.get_all("Origin", [])) > 1
            or len(self.headers.get_all("Sec-Fetch-Site", [])) > 1
            or len(self.headers.get_all("Content-Length", [])) > 1
            or "Transfer-Encoding" in self.headers
        ):
            return self.error(400, "请求头无效")
        origin = ("https://" if secure else "http://") + host
        url = urlsplit(self.path)
        path = url.path
        local = (
            post
            and path in LOCAL_API
            and self.server.server_address[0] == "127.0.0.1"
            and direct_loopback(self.client_address[0], host, port, self.headers)
        )
        if "X-Hub-Token" in self.headers:
            local = (
                path in DICTATION
                and self.server.server_address[0] == "127.0.0.1"
                and len(self.headers.get_all("Host")) == len(self.headers.get_all("X-Hub-Token")) == 1
                and local_client(self.client_address[0], host, port, self.headers, app.auth["token"])
            )
            if not local:
                return self.error(403, "仅限本机语修客户端")
        if (
            not local
            and (post or path.startswith("/api/"))
            and (
                self.headers.get("Origin", None if post else origin) != origin
                or self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")
            )
        ):
            return self.error(403, "来源不匹配")
        q = parse_qs(url.query, max_num_fields=6, keep_blank_values=path in DICTATION)
        peer = self.client_address[0]
        if secure:
            peer = self.headers.get("X-Forwarded-For", peer).split(",")[-1].strip()[:64]
        is_relay = path == "/api/relay" or path.startswith("/api/relay/")
        command_route = path in ("/api/commands", "/api/command")
        is_notice = path == "/api/notifications" or path.startswith("/api/notifications/")
        if (
            is_relay
            or is_notice
            or command_route
            or path in DICTATION
            or path in ("/api/media", "/api/sessions/delete")
        ):
            if not local and not app.valid(self.headers.get("Cookie", ""), host):
                return self.error(401, "请先解锁")
            if not local and self.headers.get("Sec-Fetch-Site") != "same-origin":
                return self.error(403, "须通过同源页面访问")
            if is_notice:
                try:
                    return app.notifications.route(self, path, q, post, local=local)
                except (ConnectionError, TimeoutError):
                    raise
                except relay.STORAGE_ERRORS:
                    return self.error(503, "通知存储或密钥暂不可用，请检查主机配置")
            if command_route:
                if path == "/api/commands" and not post:
                    if set(q) - {"engine"} or len(q.get("engine", ["claude"])) != 1:
                        raise ValueError("请指定一个引擎")
                    engine = q.get("engine", ["claude"])[0]
                    return self.reply({"commands": commands.catalog(app.lib.home, engine)})
                if path == "/api/command" and post:
                    if url.query:
                        raise ValueError("请在 JSON 正文中提交命令")
                    data = self.read_json_body()
                    try:
                        result = app.commands.execute(data)
                    except OSError:
                        return self.error(503, "本机文件暂不可用，命令未完成")
                    return self.reply(result)
                return self.error(405, "不支持此请求方式")
            if path == "/api/sessions/delete":
                if not post:
                    return self.error(405, "请使用 POST")
                if self.headers.get_all("Origin") != [origin] or self.headers.get_all("Sec-Fetch-Site") != [
                    "same-origin"
                ]:
                    return self.error(403, "须通过同源页面访问")
                return self.delete_session(url.query)
            if is_relay:
                return app.relay.route(self, path, q, post, local=local)
            if path in DICTATION:
                try:
                    peer = str(ipaddress.ip_address(peer))
                except ValueError:
                    peer = "unknown"
                return self.dictation(path, q, post, peer)
            if not post and path == "/api/media":
                return self.serve_media(q)
            return self.error(405, "不支持该请求方式")
        if not post:
            if path == "/api/health":
                return self.reply({"ok": True})
            if path == "/api/unlocked":
                return self.reply({"ok": app.valid(self.headers.get("Cookie", ""), host)})
            asset = "index.html" if path == "/" else path[1:]
            if asset in ASSETS:
                data = (WEB / asset).read_bytes()
                self.headers_for(200, ASSETS[asset], len(data))
                return self.wfile.write(data)
        else:
            d = self.read_json_body()
            suffix = "; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if secure else "")
            if path == "/api/login":
                code = app.verify(d.get("code"))
                if code != 200:
                    return self.error(code, "尝试过多，请 5 分钟后重试" if code == 429 else "解锁码不正确")
                return self.reply({"ok": True}, cookie=f"hub={app.issue(host)}; Max-Age={LIFE}" + suffix)
            if path == "/api/logout":
                return self.reply({"ok": True}, cookie="hub=; Max-Age=0" + suffix)
        if not app.valid(self.headers.get("Cookie", ""), host):
            return self.error(401, "请先解锁")
        if post:
            if path in ("/api/jobs", "/api/jobs/message"):
                commands.guard_dispatch(d.get("prompt" if path == "/api/jobs" else "text"))
            if path in ("/api/jobs/message", "/api/jobs/cancel-queued"):
                if self.headers.get("Sec-Fetch-Site") != "same-origin":
                    return self.error(403, "须通过同源页面发送")
                try:
                    if path == "/api/jobs/message":
                        return self.dispatch(app.queue.message, d, peer, 200)
                    return self.reply(app.queue.cancel_queued(d["id"], d["queue_id"], peer))
                except (ValueError, TypeError, KeyError, AttributeError):
                    jobs.append(
                        app.base / "audit.jsonl",
                        dict(at=time.time(), peer=peer, status="rejected", path=path),
                    )
                    raise
            if path == "/api/prepare":
                plan = app.queue.prepare(d)
                plan["memory_warn"] = app.stats.get("ram", 0) >= 90
                plan.pop("cmd")
                return self.reply(plan)
            if path == "/api/jobs":
                try:
                    return self.dispatch(app.queue.submit, d, peer, 201)
                except (ValueError, TypeError, KeyError, AttributeError):
                    jobs.append(
                        app.base / "audit.jsonl", dict(at=time.time(), peer=peer, status="rejected")
                    )
                    raise
            if path == "/api/stop":
                if "background" in d and (self.headers.get_all("Sec-Fetch-Site") != ["same-origin"]
                                           or self.headers.get_all("Origin") != [origin]):
                    return self.error(403, "请从同源页面操作")
                flags = {key: d.get(key, False) for key in ("continue_queue", "background")}
                if set(d) - {"id", *flags} or not isinstance(d.get("id"), str) or any(
                    type(value) is not bool for value in flags.values()
                ):
                    raise ValueError("停止参数不正确")
                if d["id"] not in app.queue.tasks:
                    raise ValueError("任务不存在")
                jobs.append(
                    app.base / "audit.jsonl",
                    dict(at=time.time(), peer=peer, id=d["id"], status="stop-request", **flags),
                )
                app.queue.stop(d["id"], **flags)
                return self.reply({"ok": True})
            if path == "/api/markdown":
                return self.reply({"html": MD.render(d["text"][:40000])})
        else:
            if path == "/api/status":
                stats = app.stats
                return self.reply(
                    {
                        **stats,
                        "agents": len(app.agents) if app.agents is not None else None,
                        "max_concurrent": app.queue.max_concurrent,
                        "hostname": socket.gethostname(),
                        "engines": engines.discover(app.lib),
                        "version": VERSION,
                        "capabilities": [
                            "notifications",
                            *(["host-toast"] if notification_channels.DESKTOP_AVAILABLE else []),
                            *(["transcribe"] if app.speech_ready else []),
                            *(["clipboard"] if relay.clipboard is not None else []),
                            *(["hotkey"] if getattr(app.studio, "helper", None) is not None else []),
                            "media",
                            "relay",
                            "polish",
                            "session-delete",
                            "commands",
                            "background-jobs",
                            "queue-handoff",
                        ],
                        "memory_warn": stats.get("ram", 0) >= 90,
                        "running": app.queue.running(),
                    }
                )
            if path == "/api/projects":
                return self.reply(projects())
            if path == "/api/sessions":
                return self.reply(app.sessions(q.get("empty") == ["1"]))
            if path == "/api/jobs":
                rows = app.queue.snapshot()
                for row in rows:
                    sid = row.get("session") or (not row.get("fork") and row.get("resume"))
                    if not sid:
                        continue
                    ref = f"{row['engine']}:{sid}"
                    row["displayTitle"] = (app.lib.overrides or {}).get(ref)
                    row["commandSettings"] = app.commands.options.get(ref, {})
                    if history.session_ref(row["engine"], sid) in app.lib.archived:
                        row["sessionArchived"] = True
                return self.reply(sorted(rows, key=lambda v: -v["started"]))
            if path == "/api/events":
                return self.stream(
                    app.queue.tasks[q["id"][0]], int(self.headers.get("Last-Event-ID") or q.get("after", ["0"])[0])
                )
            if path == "/api/history":
                x, f = app.lib.get(q["key"][0])
                e = x["engine"]
                with app.page_slots:
                    if "ref" in q:
                        return self.reply(history.fragment(f, e, q["ref"][0]))
                    result = history.page(f, e, int(q["before"][0]) if "before" in q else None)
                    return self.reply(
                        {
                            **result,
                            "rows": [
                                {**r, "html": MD.render(r["text"])} if r["role"] == "assistant" else r
                                for r in (
                                    history.timeline(result["rows"])
                                    if q.get("timeline") == ["1"]
                                    else result["rows"]
                                )
                            ],
                        }
                    )
        self.error(404, "没有此入口")

    def read_json_body(self):
        length = self.headers.get("Content-Length", "")
        if (
            not re.fullmatch(r"[0-9]{1,6}", length)
            or not 0 < int(length) <= 150000
            or self.headers.get_content_type() != "application/json"
        ):
            raise ValueError("请用 JSON 提交")
        try:
            data = json.loads(self.rfile.read(int(length)))
            if not isinstance(data, dict):
                raise ValueError
            json.dumps(data, ensure_ascii=False).encode("utf8")
        except (ValueError, RecursionError):
            raise ValueError("请求格式不正确") from None
        return data

    def delete_session(self, query):
        lengths = self.headers.get_all("Content-Length", [])
        if (
            query
            or "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,4}", lengths[0])
            or not 0 < int(lengths[0]) <= 1024
            or self.headers.get_content_type() != "application/json"
        ):
            return self.error(400, "仅接受会话 key")
        try:
            pairs = json.loads(self.rfile.read(int(lengths[0])), object_pairs_hook=tuple)
            if not isinstance(pairs, tuple) or len(pairs) != 1:
                raise ValueError
            name, key = pairs[0]
            if name != "key" or not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key):
                raise ValueError
        except (ValueError, RecursionError):
            return self.error(400, "仅接受会话 key")
        app = self.server.app
        try:
            result = session_archive.archive(app, key)
        except session_archive.Missing:
            return self.error(404, "会话不存在或已移出")
        except session_archive.Busy as exc:
            return self.error(409, str(exc))
        except ValueError:
            raise
        except Exception:
            return self.error(500, "归档未完成，已停止操作。请核对主机恢复清单，勿重复提交。")
        self.reply(result)

    def dispatch(self, submit, data, peer, status):
        return self.reply(submit(data, peer), status)

    def dictation(self, path, q, post, peer):
        app = self.server.app
        studio = app.studio
        if not post and path == "/api/dictation":
            return self.reply(studio.snapshot(q.get("settings") == ["1"]))
        if not post or path == "/api/dictation":
            return self.error(405, "不支持该请求方式")
        if path == "/api/transcribe":
            if set(q) - {"style", "provider", "source", "save", "polish"} or any(
                len(v) != 1 for v in q.values()
            ):
                return self.error(400, "转写参数不正确")
            opts = {k: v[0] for k, v in q.items()}
            for key in ("save", "polish"):
                if opts.get(key, "0") not in ("0", "1"):
                    return self.error(400, "请用 0 或 1 设置开关")
            opts["save"] = opts.get("save") == "1"
            flag = opts.pop("polish", None)
            options = studio.options(opts, "web")
            enabled = options["source"] == "web" and studio.settings["auto_polish"]
            if flag is not None:
                enabled = flag == "1"
            return self.voice(options, enabled, peer, bool(q))
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or not re.fullmatch("[0-9]{1,6}", lengths[0])
            or not 0 < int(lengths[0]) <= 150000
            or "Transfer-Encoding" in self.headers
            or self.headers.get_content_type() != "application/json"
        ):
            return self.error(400, "请用 JSON 提交")
        try:
            data = json.loads(self.rfile.read(int(lengths[0])))
            if not isinstance(data, dict):
                raise ValueError
            json.dumps(data, ensure_ascii=False).encode("utf8")
        except (ValueError, RecursionError):
            return self.error(400, "请求格式不正确")
        if path == "/api/dictation/settings":
            studio.update(data)
            return self.reply(studio.snapshot())
        if path == "/api/dictation/archive":
            studio.archive(data.get("id"))
            return self.reply({"ok": True})
        body = studio.process(data.get("text"), peer=peer, **studio.options(data))
        self.audit_voice("polish", body, 200, body["polish_seconds"])
        return self.reply(body)

    def audit_voice(self, event, row, status, seconds, extended=True, stats=None):
        fields = (
            {k: row.get(k) for k in ("style", "provider", "degraded", "asr_seconds", "polish_seconds")}
            if extended
            else {}
        )
        try:
            jobs.append(
                self.server.app.base / "audit.jsonl",
                dict(
                    type=event,
                    at=time.time(),
                    status=status,
                    seconds=round(seconds, 3),
                    chars=len(row.get("raw", "")),
                    device=row.get("device"),
                    **fields,
                    **(stats or {}),
                ),
            )
        except OSError:
            logging.warning("voice audit unavailable")

    def voice(self, options, enabled, peer, extended):
        app = self.server.app
        started = time.monotonic()
        mime = self.headers.get_content_type()
        stats = dict(
            audio_bytes=0,
            mime=mime if mime in speech.MIMES else "unsupported",
            pcm_bytes=0,
            reason="ok",
        )

        def reject(code, reason, message):
            stats["reason"] = reason
            self.audit_voice("transcribe", {}, code, time.monotonic() - started, extended, stats)
            return self.error(code, message)

        if not app.speech_ready:
            return reject(503, "unavailable", "主机未启用离线语音")
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,12}", lengths[0])
            or "Transfer-Encoding" in self.headers
        ):
            return reject(400, "invalid_length", "请提供有效的音频长度")
        length = int(lengths[0])
        if length > speech.MAX_BYTES:
            return reject(413, "oversize", "录音过大，请分段录制（最多 15 MiB）")
        if not length:
            return reject(400, "empty_upload", "录音为空，请重新录制")
        if mime not in speech.MIMES:
            return reject(415, "unsupported_mime", "不支持此录音格式")
        if not app.voice_slots.acquire(blocking=False):
            return reject(429, "busy", "转写繁忙，请稍后重试")
        status = 503
        try:
            data = self.rfile.read(length)
            stats["audio_bytes"] = len(data)
            if len(data) != length:
                raise speech.InvalidAudio("录音上传不完整，请重试", "incomplete_upload")
            text, device = speech.transcribe(data, with_device=True, stats=stats)
            status = 200
        except speech.InvalidAudio as exc:
            stats["reason"] = exc.reason
            status, body = 422, {"error": str(exc)}
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            if not stats["audio_bytes"]:
                stats["reason"] = "upload_error"
            elif stats["pcm_bytes"]:
                stats["reason"] = "asr_error"
            elif isinstance(exc, subprocess.TimeoutExpired):
                stats["reason"] = "decode_timeout"
            else:
                stats["reason"] = "decode_error"
            body = {"error": "主机离线语音引擎不可用，请稍后重试"}
        finally:
            app.voice_slots.release()
        if status == 200:
            try:
                body = app.studio.process(
                    text,
                    device=device,
                    peer=peer,
                    enabled=enabled,
                    asr_seconds=round(time.monotonic() - started, 3),
                    **options,
                )
                if body["degraded"]:
                    stats["reason"] = "polish_degraded"
            except ValueError as exc:
                stats["reason"] = "text_rejected"
                status, body = 400, {"error": str(exc)}
        self.audit_voice("transcribe", body, status, time.monotonic() - started, extended, stats)
        self.reply(body if extended or status != 200 else {"text": body["text"]}, status)

    def serve_media(self, query):
        paths = query.get("path", [])
        if len(paths) != 1:
            return self.error(400, "请指定一个媒体文件")
        try:
            stream, mime, size = media.open_media(paths[0])
        except FileNotFoundError:
            return self.error(404, "文件不存在")
        except (OSError, ValueError):
            return self.error(403, "媒体路径或格式不允许")
        return self.send_file(stream, mime, size, "attachment" if query.get("download") == ["1"] else None)

    def send_file(self, stream, mime, size, disposition):
        with stream:
            extra = {"Accept-Ranges": "bytes", "Cross-Origin-Resource-Policy": "same-origin"}
            ranges = self.headers.get_all("Range", [])
            try:
                start, end = media.byte_range(",".join(ranges) if ranges else None, size)
            except ValueError:
                extra["Content-Range"] = f"bytes */{size}"
                return self.headers_for(416, mime, 0, extra=extra)
            if ranges:
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            if disposition:
                extra["Content-Disposition"] = disposition
            remaining = end - start + 1
            stream.seek(start)
            self.headers_for(206 if ranges else 200, mime, remaining, extra=extra)
            while remaining:
                chunk = stream.read(min(remaining, relay.CHUNK))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def stream(self, t, offset):
        def reject_constant(value):
            # Python accepts NaN and Infinity; the browser's JSON.parse rejects both.
            raise ValueError(value)

        with t.file.open("rb") as f:
            if not 0 <= offset <= os.fstat(f.fileno()).st_size:
                raise ValueError("游标无效")
            if offset:
                f.seek(offset - 1)
                if f.read(1) != b"\n":
                    raise ValueError("游标不在事件边界")
            self.headers_for(200, "text/event-stream; charset=utf-8", extra={"X-Accel-Buffering": "no"})
            self.wfile.write(b"retry: 1800\n\n")
            tick = time.monotonic()
            while not self.server.closing.is_set():
                pos = f.tell()
                line = jobs.read_frame(f)
                if line is None:
                    # Only advertise byte offsets that can be resumed at a line boundary.
                    f.seek(-1, os.SEEK_CUR)
                    if f.read(1) == b"\n":
                        line = encode(dict(type="state", text="超大记录已跳过，请查看原生历史")) + b"\n"
                    else:
                        line = b""
                if line.endswith(b"\n"):
                    try:
                        if not isinstance(json.loads(line.decode("utf8"), parse_constant=reject_constant), dict):
                            continue
                    except (ValueError, RecursionError):
                        continue
                    self.wfile.write(b"id: " + str(f.tell()).encode() + b"\ndata: " + line + b"\n")
                    self.wfile.flush()
                    tick = time.monotonic()
                    continue
                # Re-read a partial frame only when more bytes arrive, even across long silences.
                end = f.tell()
                while not self.server.closing.is_set():
                    done = t.meta["status"] in jobs.DONE
                    if os.fstat(f.fileno()).st_size > end:
                        f.seek(pos)
                        break
                    if done:
                        self.wfile.write(b"event: end\ndata: {}\n\n")
                        return
                    if time.monotonic() - tick >= 10:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        tick = time.monotonic()
                    self.server.closing.wait(0.15)


def listen(app, ip, port):
    class Listener(Server):
        address_family = socket.AF_INET6 if ":" in ip else socket.AF_INET

    server = Listener((ip, port), Handler)
    server.app = app
    return server


def main():
    settings = config.load()
    settings.data_dir.mkdir(mode=0o700, exist_ok=True, parents=True)
    logging.basicConfig(
        filename=settings.data_dir / "service.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf8",
    )
    # Bind before recovering jobs so a second launch cannot interrupt the live queue.
    with listen(None, settings.host, settings.port) as server:
        app = server.app = App(settings)
        for target in (app.lib.loop, app.monitor):
            threading.Thread(target=target, daemon=True).start()
        for engine in ("claude", "antigravity"):
            threading.Thread(target=app.monitor_agents, args=(engine,), daemon=True).start()
        helper = None
        if relay.clipboard is not None and settings.host in ("127.0.0.1", "localhost"):
            import hotkey

            helper = app.studio.helper = hotkey.Helper(
                app.auth["token"], lambda: app.studio.settings, port=settings.port
            )
            helper.start()
        host = f"[{settings.host}]" if ":" in settings.host else settings.host
        print(
            f'Tianshu  http://{host}:{settings.port}  |  PIN in {app.base / "auth.json"} (pin)', flush=True
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if helper:
                helper.close()
            speech.close_worker()


if __name__ == "__main__":
    main()
