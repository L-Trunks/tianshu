import http.client
import json
import os
import re
from contextlib import closing
from pathlib import Path
import threading
from unittest.mock import patch
from urllib.parse import urlencode

from sandbox import Sandbox


class Configuration(Sandbox):
    def test_precedence(self):
        from config import load

        folder = self.home / ".tianshu"
        folder.mkdir()
        (folder / "config.json").write_text(json.dumps(dict(port=3456, domain="hub.example.org")), "utf8")
        self.assertEqual(load([]).port, 3456)
        os.environ["TIANSHU_PORT"] = "4567"
        self.assertEqual(load([]).port, 4567)
        args = [
            "--root",
            str(self.home),
            "--host",
            "localhost",
            "--port",
            "5678",
            "--domain",
            "app.example.org",
            "--data-dir",
            str(self.data / "x"),
            "--trash-dir",
            str(self.trash / "y"),
        ]
        c = load(args)
        self.assertEqual(
            (c.root, c.host, c.port, c.domain, c.data_dir, c.trash_dir),
            (self.home, "localhost", 5678, "app.example.org", self.data / "x", self.trash / "y"),
        )

    def test_invalid(self):
        from config import load

        for args in (
            ["--port", "65536"],
            ["--domain", "https://bad/"],
            ["--root", str(self.root / "missing")],
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                load(args)

    def test_defaults_and_optional_domain(self):
        from config import load

        with patch.dict(
            os.environ, {k: v for k, v in os.environ.items() if not k.startswith("TIANSHU_")}, clear=True
        ):
            c = load([])
            self.assertEqual((c.root, c.host, c.port, c.domain), (Path.cwd(), "127.0.0.1", 8795, ""))
            self.assertEqual(c.data_dir, self.home / ".tianshu")
            with patch(
                "config.subprocess.check_output", return_value=b'{"Self":{"DNSName":"node.example.org."}}'
            ):
                self.assertEqual(load(["--domain", "auto"]).domain, "node.example.org")


class ServerCase(Sandbox):
    def setUp(self):
        super().setUp()
        import hub
        from config import load

        for name, result in [
            ("speech.available", False),
            ("engines.discover", []),
            ("relay.clipboard_status", {"available": False}),
        ]:
            mock = patch(name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        app = self.app = hub.App(load([]))
        self.server = hub.listen(app, "127.0.0.1", 0)
        self.port = self.server.server_port
        self.origin = f"http://127.0.0.1:{self.port}"
        self.cookie = ""
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            opts = {
                "Origin": self.origin,
                "Sec-Fetch-Site": "same-origin",
                "Cookie": self.cookie,
                "Content-Type": "application/json",
                **headers,
            }
            if isinstance(body, dict):
                body = json.dumps(body).encode()
            conn.request("GET" if body is None else "POST", "/api/" + path, body, opts)
            resp = conn.getresponse()
            data = resp.read()
            if resp.getheader("Set-Cookie"):
                self.cookie = resp.getheader("Set-Cookie").split(";")[0]
            return (
                resp.status,
                resp.headers,
                json.loads(data) if resp.headers.get_content_type() == "application/json" else data,
            )
        finally:
            conn.close()

    def login(self):
        status, headers, _ = self.call("login", {"code": self.app.auth["pin"]})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])


class Server(ServerCase):
    def test_stop_flags_require_booleans_and_advertise_capabilities(self):
        import jobs
        from uuid import uuid4

        self.login()
        capabilities = self.call("status")[2]["capabilities"]
        self.assertTrue({"background-jobs", "queue-handoff"}.issubset(capabilities))
        rid = uuid4().hex
        task = jobs.Task(self.data, dict(id=rid, engine="claude", cwd=str(self.root), started=1))
        task.status("running")
        self.app.queue.tasks[rid] = task
        self.assertIs(self.call("jobs")[2][0]["background"], False)
        for fields in (dict(background="true"), dict(continue_queue=1), dict(background=True, continue_queue=True)):
            self.assertEqual(self.call("stop", dict(id=rid, **fields))[0], 400)
        self.assertEqual(self.call("stop", dict(id=rid, background=True))[0], 400)
        self.assertFalse(task.cancelled)
        self.assertEqual(self.call("stop", dict(id=rid, continue_queue=True))[2], {"ok": True})
        self.assertTrue(task.cancelled)
        self.assertTrue(task.continue_queue)

    def test_sse_ends_and_background_stop_keeps_the_result(self):
        import sys
        import time
        import jobs
        from uuid import uuid4

        self.login()
        job_id, sid = uuid4().hex, str(uuid4())
        queue = self.app.queue
        task = jobs.Task(self.data, dict(id=job_id, engine="codex", cwd=str(self.root), started=time.time()))
        script = """import json, sys, time
sys.stdin.read()
print(json.dumps(dict(type='thread.started', thread_id=sys.argv[1])))
print(json.dumps(dict(type='turn.completed', usage=dict(output_tokens=9))))
time.sleep(30)
"""
        queue._launch(task, [sys.executable, "-I", "-B", "-u", "-c", script, sid], "fixture")
        try:
            status, _, body = self.call("events?id=" + job_id)
            self.assertEqual(status, 200)
            self.assertIn(b'"status":"succeeded"', body)
            self.assertIn(b"event: end", body)
            self.assertIs(self.call("jobs")[2][0]["background"], True)
            self.assertEqual(self.call("stop", dict(id=job_id, background=True))[2], {"ok": True})
            deadline = time.monotonic() + 4
            while self.call("jobs")[2][0]["background"] and time.monotonic() < deadline:
                time.sleep(.02)
            row = self.call("jobs")[2][0]
            self.assertEqual((row["status"], row["tokens"], row["background"]), ("succeeded", 9, False))
        finally:
            task.stop()
            task.stop(background=True)
            self.assertTrue(task.finished.wait(4))

    def test_confirmation_assets_match_advertised_version(self):
        self.login()
        version = self.call("status")[2]["version"]
        self.assertEqual(version, "17-tianshu")
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)) as conn:
            for route in ("/", "/app.js", "/sw.js", "/manifest.webmanifest"):
                conn.request("GET", route)
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                text = response.read().decode("utf8")
                self.assertEqual(set(re.findall(r"\d+-tianshu", text)), {version}, route)
                if route == "/":
                    for field in ("confirmed", "replyConfirm"):
                        control = re.search(rf'<input [^>]*id="{field}"[^>]*>', text)
                        self.assertIsNotNone(control, field)
                        self.assertIn('type="checkbox"', control[0])
                        self.assertNotIn("required", control[0])
                        self.assertNotIn("checked", control[0])

    def test_auth_and_origin(self):
        self.assertEqual(self.call("status")[0], 401)
        self.assertEqual(self.call("login", {"code": "bad"})[0], 401)
        self.login()
        self.assertEqual(self.call("status", Host="elsewhere.example")[0], 403)
        self.assertEqual(self.call("relay/text", {"text": "x"}, Origin="https://elsewhere.example")[0], 403)
        self.assertEqual(self.call("relay", **{"Sec-Fetch-Site": "cross-site"})[0], 403)
        status, headers, info = self.call("status")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("gpu", info)
        self.assertNotIn("transcribe", info["capabilities"])
        self.assertEqual(info["engines"], [])
        self.assertEqual(self.call("logout", {})[0], 200)
        self.assertEqual(self.call("status")[0], 401)

    def test_sse_replay_starts_at_complete_events(self):
        from types import SimpleNamespace

        self.login()
        path = self.data / "replay.jsonl"
        first, second = b'{"text":"first"}\n', b'{"text":"second"}\n'
        path.write_bytes(first + second)
        self.app.queue.tasks["demo"] = SimpleNamespace(file=path, meta={"status": "succeeded"})
        endpoint = "events?id=demo"
        status, headers, body = self.call(endpoint, **{"Last-Event-ID": str(len(first))})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/event-stream")
        self.assertNotIn(first, body)
        self.assertIn(b"data: " + second, body)
        self.assertIn(b"event: end", body)
        self.assertEqual(self.call(endpoint + "&after=2")[0], 400)
        self.assertEqual(self.call(endpoint + "&after=9999")[0], 400)

    def test_gpu_optional(self):
        import hub

        with patch("hub.subprocess.check_output", side_effect=FileNotFoundError):
            self.assertEqual(hub.gpu_stats(), {})
        with patch("hub.subprocess.check_output", return_value="Demo GPU, 200, 4000, 42\n"):
            self.assertEqual(hub.gpu_stats(), {"gpu_name": "Demo GPU", "gpu": [200, 4000, "42"]})

    def test_rate_limit(self):
        for _ in range(6):
            self.assertEqual(self.call("login", {"code": "wrong"})[0], 401)
        self.assertEqual(self.call("login", {"code": "wrong"})[0], 429)

    def test_speech_audit_excludes_content(self):
        self.login()
        headers = {"Content-Type": "audio/wav"}
        self.assertEqual(self.call("transcribe", b"audio", **headers)[0], 503)
        self.app.speech_ready = True
        with patch("speech.transcribe", return_value=("local sample", "cpu")):
            status, _, data = self.call("transcribe", b"audio", **headers)
        self.assertEqual((status, data), (200, {"text": "local sample"}))
        log = (self.data / "audit.jsonl").read_text("utf8")
        self.assertIn("transcribe", log)
        self.assertNotIn("local sample", log)

    def test_media(self):
        self.login()
        image = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
        for f in (
            self.home / "private.png",
            self.root / ".hidden.png",
            self.root / "fake.jpg",
            self.root / "x.svg",
        ):
            f.write_bytes(image)
            self.assertEqual(self.call("media?" + urlencode({"path": f}))[0], 403)
        path = self.root / "天空.png"
        path.write_bytes(image)
        route = "media?" + urlencode({"path": path})
        status, headers, data = self.call(route, Range="bytes=2-6")
        self.assertEqual((status, data), (206, image[2:7]))
        self.assertEqual(headers["Content-Range"], "bytes 2-6/72")
        self.assertEqual(self.call(route, Range="bytes=-4")[2], image[-4:])
        self.assertEqual(self.call(route, Range="bytes=80-")[0], 416)
        self.assertEqual(self.call(route, Range="bytes=0-1,3-4")[0], 416)

    def test_relay(self):
        self.login()
        self.assertEqual(self.call("relay/text", {"text": "   "})[0], 400)
        self.assertEqual(self.call("relay/file", b"x", **{"X-File-Name": "../a"})[0], 400)
        text = self.call("relay/text", {"text": "跨设备传送"})[2]
        self.assertEqual(self.call("relay")[2]["items"][0]["text"], "跨设备传送")
        for name in ("unsafe.html", "unsafe.svg", "disguised.png"):
            content = b"<script>alert(1)</script>"
            status, _, row = self.call("relay/file", content, **{"X-File-Name": name})
            self.assertEqual(status, 201)
            status, headers, data = self.call("relay/file?id=" + row["id"] + "&inline=1")
            self.assertEqual((status, data), (200, content))
            self.assertEqual(headers["Content-Type"], "application/octet-stream")
            self.assertTrue(headers["Content-Disposition"].startswith("attachment"))
        self.assertEqual(self.call("relay/archive", {"id": text["id"]})[0], 200)
        self.assertNotIn(text["id"], [r["id"] for r in self.call("relay")[2]["items"]])
        (manifest,) = self.trash.glob("????-??-??/relay/*/restore.json")
        info = json.loads(manifest.read_text("utf8"))
        self.assertEqual(Path(info["destination"]).read_text("utf8"), "跨设备传送")
        self.assertEqual(info["item"]["id"], text["id"])
        self.assertFalse(Path(info["source"]).exists())
