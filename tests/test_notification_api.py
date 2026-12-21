import http.client
import json
import time
from unittest.mock import patch
from uuid import uuid4

import jobs
from test_server import ServerCase


class NotificationAPI(ServerCase):
    def direct(self, path, data=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            if isinstance(data, dict):
                data = json.dumps(data).encode()
            conn.request(
                "GET" if data is None else "POST",
                "/api/" + path,
                data,
                {"Content-Type": "application/json", **headers},
            )
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_loopback_rejects_browser_and_reverse_proxy_headers(self):
        import hub

        for path, data in (
            ("relay/text", {"text": "example"}),
            ("notifications/emit", {"title": "test"}),
            ("relay/file", b"content"),
        ):
            extra = {"X-File-Name": "report.txt"} if isinstance(data, bytes) else {}
            for key in (
                "Origin",
                "Referer",
                "Cookie",
                "Forwarded",
                "Via",
                "X-Real-IP",
                "X-Forwarded-For",
                "X-Forwarded-Host",
                "Tailscale-User-Login",
                "Sec-Fetch-Site",
                "Sec-CH-UA",
                "CF-Connecting-IP",
                "True-Client-IP",
                "X-Hub-Token",
            ):
                with self.subTest(path=path, header=key):
                    status, _ = self.direct(path, data, **{**extra, key: "untrusted"})
                    self.assertIn(status, (401, 403))
            self.assertEqual(self.direct(path, data, Host=f"localhost:{self.port}", **extra)[0], 403)
        self.assertFalse(hub.direct_loopback("192.0.2.1", f"127.0.0.1:{self.port}", self.port, {}))
        self.assertEqual(self.app.relay.list_items(), [])
        self.assertEqual(self.app.notifications.snapshot()["seq"], 0)

    def test_direct_relay_write_only_and_never_notifies(self):
        with patch("relay.clipboard_text") as clipboard:
            self.assertEqual(self.direct("relay/text", dict(text="test", to_host=True))[0], 403)
            clipboard.assert_not_called()
        code, item = self.direct("relay/text", {"text": "draft"})
        self.assertEqual((code, item["source"], item["text"]), (201, "电脑", "draft"))
        code, file = self.direct("relay/file", b"sample", **{"X-File-Name": "demo.txt"})
        self.assertEqual((code, file["source"]), (201, "电脑"))
        route = "relay/file?id=" + file["id"]
        self.assertEqual(self.direct(route)[0], 401)
        self.assertEqual(self.direct("relay/archive", {"id": item["id"]})[0], 403)
        self.assertEqual(self.direct("relay/host-pull", {})[0], 403)
        self.assertEqual(self.direct("relay/file", b"test", **{"X-File-Name": "../file"})[0], 400)
        self.login()
        self.assertEqual(self.call(route)[2], b"sample")
        self.assertEqual(self.call("relay/text", dict(text="browser"))[2]["source"], "设备")
        self.assertEqual(self.call("notifications")[2]["items"], [])

    def test_emit_and_management_permissions(self):
        self.assertEqual(self.direct("notifications")[0], 401)
        self.assertEqual(self.direct("notifications/settings", dict(muted=True))[0], 403)
        self.assertEqual(self.direct("notifications/emit", dict(title="x", type="job.failed"))[0], 400)
        self.assertEqual(self.direct("notifications/emit", dict(title="x", action={"kind": "url"}))[0], 400)
        self.assertEqual(self.direct("notifications/emit", dict(title="Done"))[0], 200)
        self.login()
        status = self.call("status")[2]
        self.assertIn("notifications", status["capabilities"])
        self.assertEqual(self.call("notifications", **{"Sec-Fetch-Site": "none"})[0], 403)
        self.assertEqual(
            self.call("notifications/emit", dict(title="Done"), Origin="https://other.example")[0], 403
        )
        data = self.call("notifications")[2]
        self.assertEqual(data["unread"], 1)
        self.assertEqual(data["items"][0]["source"], "本机脚本")
        key = data["items"][0]["id"]
        self.assertEqual(self.call("notifications/read", {"id": key})[2]["unread"], 0)
        self.assertEqual(self.call("notifications/dismiss", {"id": key})[2]["items"], [])
        self.assertTrue(self.call("notifications/settings", dict(muted=True))[2]["settings"]["muted"])
        self.assertEqual(self.call("notifications/emit", dict(title="Browser"))[0], 200)
        self.assertTrue(self.call("notifications")[2]["items"][0]["silent"])
        self.assertEqual(self.call("notifications/read-all", {})[2]["unread"], 0)
        self.assertFalse(self.call("notifications/clear-read", {})[2]["items"])

    def test_subscription_api_requires_auth_and_never_returns_private_material(self):
        import notification_channels as channels
        from cryptography.hazmat.primitives.asymmetric import ec

        route = "notifications/push/subscribe"
        device = {"device_id": "browser-fixture"}
        self.assertEqual(self.direct("notifications/vapid-key")[0], 401)
        self.assertEqual(self.direct(route, device)[0], 403)
        self.login()
        self.assertEqual(self.call(route, device)[0], 400)
        key = ec.generate_private_key(ec.SECP256R1())
        sub = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/browser-fixture",
            "keys": {
                "p256dh": channels.b64(channels.public_bytes(key.public_key())),
                "auth": channels.b64(bytes(range(16))),
            },
        }
        with (
            patch.object(channels, "protect", return_value="sealed"),
            patch.object(channels, "reveal", return_value="fixture"),
            patch.object(
                channels, "post", side_effect=AssertionError("Unexpected outbound request")
            ) as outbound,
        ):
            status, _, data = self.call("notifications/vapid-key")
            self.assertEqual(status, 200)
            self.assertEqual(set(data), {"publicKey"})
            self.assertEqual(len(channels.unb64(data["publicKey"])), 65)
            self.assertEqual(self.call(route, dict(device, subscription=sub))[0], 200)
            self.assertIn(device["device_id"], self.app.notifications.subs)
            self.assertNotIn(sub["endpoint"], str(self.call("notifications")[2]))
            self.assertEqual(self.call("notifications/push/unsubscribe", device)[0], 200)
            self.assertFalse(self.app.notifications.subs)
            outbound.assert_not_called()

    def test_unavailable_private_key_does_not_break_inbox(self):
        self.login()
        with patch("notification_channels.vapid_key", side_effect=OSError("unavailable")):
            self.assertEqual(self.call("notifications/vapid-key")[0], 503)
        self.assertEqual(self.call("notifications")[0], 200)

    def test_sse_cursor_sync_live_events_and_prompt_shutdown(self):
        self.login()
        for title in ("earlier", "recent"):
            self.direct("notifications/emit", dict(title=title))
        self.assertEqual(self.call("notifications/stream?since=-1")[0], 400)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        self.addCleanup(conn.close)
        conn.request(
            "GET",
            "/api/notifications/stream?since=0",
            headers={
                "Cookie": self.cookie,
                "Sec-Fetch-Site": "same-origin",
                "Last-Event-ID": "1",
            },
        )
        response = conn.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Accel-Buffering"], "no")

        def event():
            lines = []
            while line := response.readline().strip():
                lines.append(line)
            return b"\n".join(lines)

        self.assertEqual(event(), b"retry: 3000")
        self.assertIn(b'"recent"', event())
        self.assertIn(b"event: sync", event())
        self.direct("notifications/emit", dict(title="live"))
        self.assertIn(b'"live"', event())
        self.assertEqual(self.call("notifications/read-all", {})[2]["unread"], 0)
        self.assertIn(b"id: 3\nevent: sync", event())
        started = time.monotonic()
        self.server.shutdown()
        response.read()
        self.assertLess(time.monotonic() - started, 1)

    def task(self):
        task = jobs.Task(self.data, dict(id=uuid4().hex, engine="codex", status="running", title="Demo"))
        task.owner = self.app.queue
        self.app.queue.tasks[task.meta["id"]] = task
        return task

    def test_queue_signals_and_finish(self):
        queue = self.app.queue
        for state, expected in (
            ("succeeded", "job.completed"),
            ("failed", "job.failed"),
            ("stopped", "job.cancelled"),
            ("attention", "job.needs_attention"),
        ):
            task = self.task()
            task.cancelled = state == "stopped"
            if state == "attention":
                task.emit(dict(type="tool", text="request_user_input"))
            queue.finish(task, state in ("succeeded", "attention"), {})
            self.app.notifications.drain()
            items = self.app.notifications.snapshot()["items"]
            self.assertEqual(items[0]["type"], expected)
            self.assertEqual(items[0]["job_id"], task.meta["id"])
        self.assertEqual(len(items), 4)

    def test_recovered_task_notifies_once(self):
        self.task().status("running")
        for _ in range(2):
            jobs.Queue(self.data, self.app.lib, notifications=self.app.notifications)
        items = self.app.notifications.snapshot()["items"]
        self.assertEqual([r["type"] for r in items], ["job.failed"])
        self.assertIn("中断", items[0]["body"])

    def test_broken_notification_sink_does_not_change_task_outcome(self):
        task = self.task()
        with patch.object(self.app.notifications, "observe", side_effect=OSError), patch.object(
            self.app.notifications, "finished", side_effect=OSError
        ), self.assertLogs(level="WARNING"):
            self.app.queue.finish(task, True, {})
        self.assertEqual(task.meta["status"], "succeeded")
