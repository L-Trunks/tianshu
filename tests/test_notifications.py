import hashlib
import hmac
import io
import json
import os
import socket
import ssl
import stat
import subprocess
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sandbox import Sandbox


class NotificationSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        for target in (
            "socket.getaddrinfo",
            "socket.socket",
            "subprocess.run",
            "urllib.request.getproxies",
        ):
            guard = patch(target, side_effect=AssertionError(f"意外调用 {target}"))
            guard.start()
            self.addCleanup(guard.stop)

        self.c = __import__("notification_channels")
        if os.name == "nt":
            from cryptography.fernet import Fernet

            cipher = Fernet(Fernet.generate_key())
            dpapi = Mock()
            dpapi.CryptProtectData.side_effect = lambda data, *_: cipher.encrypt(data)
            dpapi.CryptUnprotectData.side_effect = lambda data, *_: (None, cipher.decrypt(data))
            self.enterContext(patch.object(self.c, "win32crypt", dpapi))

    def subscription(self):
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        return key, {
            "endpoint": "https://fcm.googleapis.com/fcm/send/fixture",
            "keys": {
                "p256dh": self.c.b64(self.c.public_bytes(key.public_key())),
                "auth": self.c.b64(bytes(range(16))),
            },
        }


class Notices(NotificationSandbox):
    def setUp(self):
        super().setUp()
        self.module = __import__("notifications")
        self.n = self.module.Notifications(self.data, ("fixture-auth-value",))
        self.post = self.enterContext(patch.object(self.c, "post", return_value=201))
        self.toast = self.enterContext(patch.object(self.c, "desktop"))
        self.addCleanup(self.n.drain)
        self.assertTrue(self.n.available)

    def emit(self, title="系统消息", **kw):
        return self.n.emit("system.alert", title=title, **kw)

    def restart(self):
        return self.module.Notifications(self.data)

    def task(self, **meta):
        return SimpleNamespace(
            meta=dict(
                {
                    "id": "fixture-job",
                    "status": "running",
                    "engine": "engine",
                    "title": "任务标题",
                    "session": "fixture-session",
                    "cwd": str(self.root),
                },
                **meta,
            ),
            notice_ended=False,
            attention=False,
            notice_first="",
            notice_tail="",
            notice_error="",
            failure="",
        )

    def test_persistence_capacity_sequence_and_inbox_mutations(self):
        first = self.emit(dedupe_key="same")
        self.assertEqual(self.emit(dedupe_key="same"), first)
        for index in range(302):
            self.emit(str(index))
        n = self.restart()
        snap = n.snapshot()
        self.assertEqual((snap["seq"], snap["unread"], len(snap["items"])), (303, 300, 300))
        newest, previous = n.snapshot(301)["items"]
        self.assertEqual((newest["seq"], previous["seq"]), (303, 302))
        n.change("read", newest["id"])
        n.change("dismiss", previous["id"])
        self.assertEqual(n.snapshot()["unread"], 298)
        n.change("clear-read")
        self.assertEqual(len(n.snapshot()["items"]), 298)
        n.change("read-all")
        n.change("clear-read")
        self.assertEqual(self.restart().snapshot()["items"], [])
        self.assertEqual(self.restart().emit("system.alert", title="新通知")["seq"], 304)
        self.post.assert_not_called()
        self.toast.assert_not_called()

    def test_concurrent_deduplication(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda i: self.emit(str(i), dedupe_key=str(i % 8)), range(32)))
        self.assertEqual([r["seq"] for r in self.n.snapshot()["items"]], list(range(8, 0, -1)))

    def test_legacy_relay_rows_and_preferences_are_ignored(self):
        first = self.emit()
        self.module.atomic(
            self.data / "notifications.json",
            {
                "seq": 2,
                "items": [first, dict(first, type="relay.received", seq=2)],
            },
        )
        self.module.atomic(
            self.data / "notification_settings.json",
            {
                "relay": True,
                "muted": True,
                "webhook_types": ["system.alert", "relay.received"],
            },
        )
        self.n = self.restart()
        self.assertEqual(self.n.snapshot()["items"], [first])
        self.assertEqual(self.n.snapshot()["settings"]["webhook_types"], ["system.alert"])
        row = self.emit("重启后")
        self.assertEqual((row["seq"], row["silent"]), (3, True))
        self.assertNotIn("relay.received", self.module.TYPES)

    def test_dnd_boundaries_priority_and_category_filters(self):
        opts = dict(self.n.snapshot()["settings"], dnd=True, urgent=False)
        for hour, expected in ((22, False), (23, True), (0, True), (7, True), (8, False)):
            with self.subTest(hour=hour):
                self.assertEqual(
                    self.module.silent(opts, "system.alert", "info", datetime(2026, 1, 1, hour)), expected
                )
        opts.update(dnd_start="08:00", dnd_end="12:00")
        self.assertTrue(self.module.silent(opts, "system.alert", "info", datetime(2026, 1, 1, 9)))
        self.n.update(dict(muted=True, urgent=True, desktop=True, completed=False))
        self.assertIsNone(self.n.emit("job.completed", title="已完成"))
        self.assertTrue(self.emit()["silent"])
        self.assertFalse(self.n.emit("job.needs_attention", title="确认")["silent"])
        self.assertFalse(self.emit("错误", severity="error")["silent"])
        self.n.drain()
        self.assertEqual(self.toast.call_count, 2)
        self.n.update({"urgent": False, "system": False})
        self.assertTrue(self.n.emit("job.failed", title="失败")["silent"])
        self.assertIsNone(self.emit())
        self.n.update({"enabled": False})
        self.assertIsNone(self.n.emit("job.failed", title="未接收"))

    def test_invalid_settings_leave_state_unchanged(self):
        before = self.n.snapshot()
        for invalid in (
            None,
            {"unknown": True},
            {"muted": 1},
            {"dnd_start": "24:00"},
            {"dnd_end": "٠٨:٠٠"},
            {"webhook_kind": []},
            {"webhook_enabled": True},
            {"webhook_types": ["unknown"]},
            {"webhook_token": "bad\r\nheader"},
            {"webhook_url": "https://127.0.0.1/"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.n.update(invalid)
            self.assertEqual(self.n.snapshot(), before)
        self.assertFalse((self.data / "notification_settings.json").exists())

    def test_write_failure_leaves_persisted_and_in_memory_state_unchanged(self):
        row = self.emit()
        with patch.object(self.module, "atomic", side_effect=OSError):
            with self.assertRaises(OSError):
                self.emit("失败的写入")
            with self.assertRaises(OSError):
                self.n.update({"muted": True})
        self.assertEqual(self.n.snapshot()["items"], [row])
        self.assertEqual(self.restart().snapshot(), self.n.snapshot())

    def test_atomic_fallback_persists_and_can_replace_a_snapshot(self):
        with patch.object(self.module, "win32file", None):
            first = self.emit("首条")
            last = self.emit("次条")
        self.assertEqual(self.restart().snapshot()["items"], [last, first])

    def test_atomic_retries_transient_windows_replace_denial(self):
        denied = PermissionError("文件暂时不可替换")
        denied.winerror = 5
        flags = SimpleNamespace(MOVEFILE_REPLACE_EXISTING=1, MOVEFILE_WRITE_THROUGH=8)

        def replace(src, dest, _flags):
            if flags.MoveFileEx.call_count == 1:
                raise denied
            os.replace(src, dest)

        flags.MoveFileEx = Mock(side_effect=replace)
        path = self.data / "snapshot.json"
        with patch.object(self.module, "win32file", flags), patch.object(self.module.time, "sleep"):
            self.module.atomic(path, {"value": 1})
        denied_call, retried_call = flags.MoveFileEx.call_args_list
        self.assertEqual(denied_call, retried_call)
        self.assertEqual(retried_call.args[2], 9)
        self.assertEqual(json.loads(path.read_bytes()), {"value": 1})

    def test_task_attention_resets_on_next_turn_and_uses_library_title(self):
        t = self.task()
        self.n.library = SimpleNamespace(
            data={"key": dict(engine="engine", sid="fixture-session", title="会话标题")}
        )
        for text in ("需要你", "拍板，是否继续？"):
            self.n.observe(t, {"type": "text", "text": text})
        self.n.drain()
        self.assertTrue(t.attention)
        t.meta["status"] = "succeeded"
        self.n.finished(t)
        self.assertEqual(self.n.snapshot()["unread"], 1)
        self.n.observe(t, {"type": "result"})
        self.n.observe(t, {"type": "text", "text": "结果首行\n后续"})
        self.n.finished(t)
        completed, attention = self.n.snapshot()["items"]
        self.assertEqual((completed["type"], attention["type"]), ("job.completed", "job.needs_attention"))
        self.assertIn("会话标题", completed["title"])
        self.assertIn("结果首行", completed["body"])
        self.assertNotIn("后续", completed["body"])
        self.assertEqual(
            completed["action"], {"kind": "session", "engine": "engine", "session_id": "fixture-session"}
        )

    def test_task_permission_denial_emits_attention(self):
        t = self.task()
        self.n.observe(t, {"type": "state", "text": "有工具被权限策略拒绝"})
        self.n.drain()
        self.assertTrue(t.attention)
        self.assertEqual(self.n.snapshot()["items"][0]["type"], "job.needs_attention")

    def test_task_tool_failures_stops_and_fork_action(self):
        t = self.task(session="", resume="parent-session", fork=True, code=7, seconds=2.5)
        self.n.observe(t, {"type": "tool", "text": "request_user_input"})
        self.n.drain()
        self.assertEqual(self.n.snapshot()["items"][0]["type"], "job.needs_attention")
        self.n.observe(t, {"type": "error", "text": "运行超时"})
        t.meta["status"] = "failed"
        self.n.finished(t)
        failed = self.n.snapshot()["items"][0]
        self.assertEqual(failed["body"], "2.5 秒 · 退出码 7 · 运行超时")
        self.assertEqual(failed["action"], {"kind": "task", "job_id": "fixture-job"})
        for interrupted, detail in ((False, "手动停止"), (True, "打断改派")):
            self.n.finished(self.task(id=f"fixture-{interrupted}", status="stopped"), interrupted)
            row = self.n.snapshot()["items"][0]
            self.assertEqual(row["type"], "job.cancelled")
            self.assertIn(detail, row["body"])

    def test_webhook_filters_and_private_payload_and_stored_secrets(self):
        url = "https://hooks.example.org/fixture-hook-path"
        token = "fixture-hook-token"
        self.n.update(dict(webhook_url=url, webhook_token=token, webhook_types=["job.failed"]))
        self.n.emit("job.failed", title="未开启")
        self.n.update({"webhook_enabled": True})
        self.emit(body=f"{url} {token} fixture-auth-value")
        self.n.drain()
        self.post.assert_not_called()
        self.n.finished(self.task(local=True, title="私有标题", status="failed"))
        self.n.drain()
        self.post.assert_called_once()
        sent_url, data, headers = self.post.call_args.args
        self.assertEqual(sent_url, url)
        self.assertEqual(headers["Authorization"], "Bearer " + token)
        self.assertEqual(json.loads(data)["title"], "任务失败")
        self.assertIn("私有标题", self.n.snapshot()["items"][0]["title"])
        for secret in (token, "fixture-hook-path", "fixture-auth-value"):
            self.assertNotIn(secret, str(self.n.snapshot()))
            self.assertNotIn(secret, (self.data / "notification_settings.json").read_text("utf-8"))
        self.assertTrue(self.restart().snapshot()["settings"]["webhook_configured"])
        self.post.side_effect = TimeoutError(token)
        self.n.test_webhook()
        self.n.drain()
        self.assertIn("发送失败", self.n.snapshot()["channels"]["webhook"])
        self.assertNotIn(token, str(self.n.snapshot()))

    def test_queued_delivery_rechecks_preferences_before_sending(self):
        self.n.update({"desktop": True})
        entered, release = threading.Event(), threading.Event()

        def block(_row):
            entered.set()
            release.wait(2)

        self.toast.side_effect = block
        try:
            self.emit("进入通道")
            self.assertTrue(entered.wait(2))
            self.emit("等待发送")
            self.n.update({"desktop": False})
        finally:
            release.set()
            self.n.drain()
        self.toast.assert_called_once()
        self.assertEqual(self.n.snapshot()["unread"], 2)

    def test_existing_vapid_key_with_unavailable_seal_rejects_subscription(self):
        _, sub = self.subscription()
        self.n.public_key()
        with patch.object(self.c, "reveal", side_effect=OSError("密钥不可用")):
            with self.assertRaises(OSError):
                self.n.subscribe("test-device-01", sub)
        self.assertEqual(self.n.subs, {})
        self.assertFalse((self.data / "push_subscriptions.json").exists())
        self.assertIsNotNone(self.emit("站内继续接收"))

    def test_subscription_expiry_does_not_remove_new_registration(self):
        _, sub = self.subscription()
        device = "fixture-device"
        self.n.subscribe(device, sub)
        public = self.n.public_key()
        self.assertEqual(self.restart().public_key(), public)
        self.assertNotIn("/fixture", (self.data / "push_subscriptions.json").read_text("utf-8"))

        def refresh(*args, **kwargs):
            self.n.subscribe(device, sub)
            return 410

        self.post.side_effect = refresh
        self.emit("旧订阅")
        self.n.drain()
        self.assertIn(device, self.n.subs)
        self.post.side_effect = None
        self.post.return_value = 404
        self.emit("新订阅")
        self.n.drain()
        self.assertNotIn(device, self.restart().subs)
        self.emit("已失效")
        self.n.drain()
        self.assertEqual(self.post.call_count, 2)

    def stream_handler(self, writer=None):
        return SimpleNamespace(
            server=SimpleNamespace(closing=threading.Event()),
            wfile=writer or io.BytesIO(),
            headers_for=Mock(),
            error=Mock(),
        )

    def test_stream_replays_cursor_and_resync_then_exits_after_short_cycle(self):
        self.emit("一")
        self.emit("二")
        handler = self.stream_handler()
        with patch.object(self.module.time, "monotonic", side_effect=(0, 0, 25)):
            self.n.stream(handler, 1)
        output = handler.wfile.getvalue()
        self.assertTrue(handler.close_connection)
        self.assertTrue(output.startswith(b"retry: 3000\n\n"))
        self.assertIn(b"id: 2\ndata: ", output)
        self.assertNotIn(b"id: 1\ndata: ", output)
        self.assertIn(b"id: 2\nevent: sync\ndata: {}", output)
        self.n.change("read-all")
        handler = self.stream_handler()
        with patch.object(self.module.time, "monotonic", side_effect=(0, 0, 25)):
            self.n.stream(handler, 2)
        self.assertIn(b"event: sync", handler.wfile.getvalue())
        self.assertNotIn(b'"title"', handler.wfile.getvalue())

    def test_stream_stops_replay_when_shutdown_begins(self):
        self.emit("一")
        self.emit("二")
        handler = self.stream_handler()
        output = handler.wfile
        writer = Mock(wraps=output)

        def write(data):
            output.write(data)
            if data.startswith(b"id: 1\ndata: "):
                handler.server.closing.set()

        writer.write.side_effect = write
        handler.wfile = writer
        self.n.stream(handler, 0)
        self.assertIn(b"id: 1\ndata: ", output.getvalue())
        self.assertNotIn(b"id: 2\n", output.getvalue())

    def test_stream_shutdown_wakes_idle_wait_and_disconnect_releases_slot(self):
        self.n.streams = threading.BoundedSemaphore(1)
        handler = self.stream_handler()
        waiting = threading.Event()
        wait = self.n.condition.wait

        def signal_wait(timeout):
            waiting.set()
            return wait(timeout)

        with patch.object(self.n.condition, "wait", side_effect=signal_wait):
            thread = threading.Thread(target=self.n.stream, args=(handler, 0), daemon=True)
            thread.start()
            try:
                self.assertTrue(waiting.wait(2))
                busy = self.stream_handler()
                self.n.stream(busy, 0)
                self.assertEqual(busy.error.call_args.args[0], 429)
            finally:
                with self.n.condition:
                    handler.server.closing.set()
                    self.n.condition.notify_all()
                thread.join(2)
            self.assertFalse(thread.is_alive())
        writer = Mock()
        writer.write.side_effect = BrokenPipeError
        self.n.stream(self.stream_handler(writer), 0)
        self.assertTrue(self.n.streams.acquire(False))
        self.n.streams.release()


class Channels(NotificationSandbox):
    def test_push_envelope_and_es256_validate_with_receiver_key(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, utils
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        c = self.c
        key, sub = self.subscription()
        vapid = c.vapid_key(base=self.data)
        payload = {"id": "fixture", "body": "后台测试"}
        subject = "mailto:push@example.invalid"
        with patch.dict(os.environ, {"TIANSHU_VAPID_SUBJECT": subject}), patch.object(
            c, "post", return_value=201
        ) as post, patch.object(c.time, "time", return_value=100):
            self.assertEqual(c.webpush(sub, vapid, payload, base=self.data), 201)
        url, content, headers = post.call_args.args
        self.assertEqual(
            (url, post.call_args.kwargs, headers["Content-Encoding"], headers["TTL"]),
            (sub["endpoint"], {"push": True}, "aes128gcm", "600"),
        )
        token, advertised = headers["Authorization"].removeprefix("vapid t=").split(", k=")
        self.assertEqual(advertised, vapid["public"])
        head, claims, signature = token.split(".")
        self.assertEqual(json.loads(c.unb64(head))["alg"], "ES256")
        self.assertEqual(
            json.loads(c.unb64(claims)), {"aud": "https://fcm.googleapis.com", "exp": 43300, "sub": subject}
        )
        raw = c.unb64(signature)
        self.assertEqual(len(raw), 64)
        public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), c.unb64(advertised))
        public.verify(
            utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
            f"{head}.{claims}".encode("ascii"),
            ec.ECDSA(hashes.SHA256()),
        )

        self.assertEqual(content[16:21], b"\x00\x00\x10\x00\x41")
        salt, sender = content[:16], content[21:86]
        shared = key.exchange(
            ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender)
        )

        def derive(secret, salt, info, size):
            prk = hmac.digest(salt, secret, hashlib.sha256)
            return hmac.digest(prk, info + b"\x01", hashlib.sha256)[:size]

        ikm = derive(
            shared, bytes(range(16)), b"WebPush: info\0" + c.public_bytes(key.public_key()) + sender, 32
        )
        cek = derive(ikm, salt, b"Content-Encoding: aes128gcm\0", 16)
        nonce = derive(ikm, salt, b"Content-Encoding: nonce\0", 12)
        plaintext = AESGCM(cek).decrypt(nonce, content[86:], None)
        self.assertEqual(plaintext[-1], 2)
        self.assertEqual(json.loads(plaintext[:-1]), payload)

    def test_subscription_validation_rejects_invalid_keys_and_endpoints(self):
        _, sub = self.subscription()
        self.assertEqual(self.c.validate_subscription(sub), sub)
        for key, value in (
            ("p256dh", self.c.b64(b"\x04" + bytes(64))),
            ("auth", "A"),
            ("auth", self.c.b64(bytes(15))),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.c.validate_subscription(dict(sub, keys=dict(sub["keys"], **{key: value})))
        fcm = "fcm.googleapis.com"
        for address in (
            "https://fcm.googleapis.com.example.org/",
            "https://fcm.googleapis.com:8443/",
            "http://fcm.googleapis.com/",
            "https://user@" + fcm + "/",
            "https://example.org/",
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                self.c.validate_subscription(dict(sub, endpoint=address))

    def test_proxy_is_only_used_for_official_push_and_redirects_are_rejected(self):
        c = self.c
        proxy = {"https": "http://127.0.0.1:12345"}
        with patch("urllib.request.getproxies", return_value=proxy) as get_proxy, patch(
            "urllib.request.build_opener"
        ) as build, patch(
            "ssl.create_default_context", side_effect=lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ):
            build.return_value.open.return_value.__enter__.return_value.status = 201
            for host in c.PUSH_DOMAINS:
                self.assertEqual(c.post(f"https://{host}:443/fixture", b"fixture", {}, push=True), 201)
                handlers = build.call_args.args
                self.assertEqual(
                    next(h for h in handlers if isinstance(h, urllib.request.ProxyHandler)).proxies, proxy
                )
                tls = next(h for h in handlers if type(h) is urllib.request.HTTPSHandler)
                self.assertTrue(tls._context.check_hostname)
                self.assertEqual(tls._context.verify_mode, ssl.CERT_REQUIRED)
            build.reset_mock()
            with self.assertRaises(ValueError):
                c.post("https://other.example.org/fixture", b"fixture", {}, push=True)
            build.assert_not_called()
            get_proxy.reset_mock()
            response = urllib.error.HTTPError(
                "https://fcm.googleapis.com/fixture", 302, "redirect", {}, io.BytesIO()
            )
            build.return_value.open.side_effect = response
            self.assertEqual(c.post("https://fcm.googleapis.com/fixture", b"fixture", {}), 302)
            get_proxy.assert_not_called()
            handlers = build.call_args.args
            self.assertEqual(
                next(h for h in handlers if isinstance(h, urllib.request.ProxyHandler)).proxies, {}
            )
            redirect = next(h for h in handlers if isinstance(h, c.NoRedirect))
            self.assertIsNone(redirect.redirect_request(None, None, 302, "", {}, "https://example.org/"))
            self.assertTrue(any(isinstance(h, c.HTTPSHandler) for h in handlers))
            self.assertEqual(build.return_value.open.call_args.kwargs["timeout"], 5)

    def test_direct_connection_rejects_non_public_and_pins_checked_sockaddr(self):
        c = self.c
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))
        for family, addr in (
            (socket.AF_INET, ("127.0.0.1", 443)),
            (socket.AF_INET6, ("::ffff:127.0.0.1", 443, 0, 0)),
        ):
            with patch(
                "socket.getaddrinfo", return_value=[public, (family, socket.SOCK_STREAM, 6, "", addr)]
            ), patch(
                "ssl._create_default_https_context", return_value=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ), patch(
                "socket.socket"
            ) as sock:
                with self.assertRaises(OSError):
                    c.DirectHTTPS("hooks.example.org", timeout=5).connect()
                sock.assert_not_called()
        context = Mock()
        with patch("socket.getaddrinfo", return_value=[public]) as dns, patch("socket.socket") as sock:
            conn = c.DirectHTTPS("hooks.example.org", timeout=5, context=context)
            conn.connect()
            dns.assert_called_once_with("hooks.example.org", 443, type=socket.SOCK_STREAM)
            sock.return_value.connect.assert_called_once_with(public[4])
            context.wrap_socket.assert_called_once_with(
                sock.return_value, server_hostname="hooks.example.org"
            )

    def test_webhook_templates_and_ntfy_request_target(self):
        c = self.c
        row = dict(
            id="fixture",
            title="标题",
            body="正文",
            type="system.alert",
            category="system",
            severity="info",
            engine="",
            created_at=1,
        )
        address = "https://hooks.example.org/fixture-topic"
        for kind, expected in {
            "generic": row,
            "bark": dict(title="标题", body="正文"),
            "feishu": dict(msg_type="text", content={"text": "标题\n正文"}),
            "wecom": dict(msgtype="text", text={"content": "标题\n正文"}),
            "dingtalk": dict(msgtype="text", text={"content": "标题\n正文"}),
            "ntfy": dict(topic="fixture-topic", title="标题", message="正文"),
        }.items():
            self.assertEqual(c.webhook_payload(kind, row, address), expected)
        settings = {"webhook_kind": "ntfy", "webhook_secret": c.protect({"url": address}, base=self.data)}
        with patch.object(c, "post", return_value=204) as post:
            self.assertEqual(c.webhook(settings, row, base=self.data), 204)
        self.assertEqual(post.call_args.args[0], "https://hooks.example.org/")

    def test_platform_specific_toast_and_missing_windows_crypto(self):
        c = self.c
        row = {"title": "<fixture>", "body": "正文"}
        with patch.object(subprocess, "run") as run:
            if os.name == "nt":
                c.desktop(row)
                self.assertEqual(json.loads(run.call_args.kwargs["input"])["title"], "天枢 · <fixture>")
                self.assertEqual(run.call_args.kwargs["timeout"], 8)
                with patch.object(c, "win32crypt", None):
                    with self.assertRaises(OSError):
                        c.protect(row, base=self.data)
                    n = __import__("notifications").Notifications(self.data)
                    self.assertIsNotNone(n.emit("system.alert", title="站内可用"))
            else:
                with self.assertRaises(OSError):
                    c.desktop(row)
                run.assert_not_called()

    def test_posix_keystore_checks_descriptor_mode_and_owner_on_all_platforms(self):
        from cryptography.fernet import Fernet

        c = self.c
        key = Fernet.generate_key()
        calls = Mock()
        calls.open.return_value = 123

        def read_key(fd, mode):
            self.assertEqual(mode, "rb")
            stream = io.BytesIO(key)
            stream.fileno = lambda: fd
            return stream

        calls.fdopen.side_effect = read_key
        calls.geteuid.return_value = 1000
        mode = dict(O_RDONLY=0, O_NOFOLLOW=1, O_NONBLOCK=2)
        fake_os = SimpleNamespace(
            name="posix", **mode, **{k: getattr(calls, k) for k in ("open", "fdopen", "fstat", "geteuid")}
        )
        with patch.object(c, "os", fake_os):
            valid = dict(st_mode=stat.S_IFREG | 0o600, st_nlink=1, st_uid=1000)
            calls.fstat.return_value = SimpleNamespace(**valid)
            blob = "fernet:" + Fernet(key).encrypt(b'{"fixture":true}').decode("ascii")
            self.assertEqual(c.reveal(blob, base=self.data), {"fixture": True})
            calls.open.assert_called_once_with(self.data / "notification.key", 3)
            for invalid in (
                {"st_mode": stat.S_IFREG | 0o644},
                {"st_uid": 1001},
                {"st_mode": stat.S_IFIFO | 0o600},
                {"st_nlink": 2},
            ):
                calls.fstat.return_value = SimpleNamespace(**(valid | invalid))
                with self.subTest(invalid=invalid), self.assertRaises(PermissionError):
                    c.reveal(blob, base=self.data)

    def test_platform_keystore_roundtrip_and_storage_protection(self):
        from cryptography.fernet import InvalidToken

        c = self.c
        value = {"sample": "sample ciphertext sentinel"}
        first = c.protect(value, base=self.data)
        second = c.protect(value, base=self.data)
        self.assertNotEqual(first, second)
        self.assertEqual(c.reveal(first, base=self.data), value)
        self.assertEqual(c.reveal(second, base=self.data), value)
        key = self.data / "notification.key"
        if os.name == "nt":
            with self.assertRaises(InvalidToken):
                c.reveal(c.b64(b"damaged ciphertext"), base=self.data)
            self.assertFalse(key.exists())
        else:
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            key.chmod(0o644)
            with self.assertRaises(OSError):
                c.reveal(first, base=self.data)
