import http.client
import io
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from uuid import uuid4

from sandbox import Sandbox
from test_server import ServerCase


class IndexRetry(Sandbox):
    def test_incremental_checkpoint_is_not_a_committed_snapshot(self):
        import history

        sid = str(uuid4())
        log = self.home / ".claude/projects/example" / (sid + ".jsonl")
        log.parent.mkdir(parents=True)

        def line(number):
            message = dict(id=str(number), content="text", usage={"output_tokens": 7})
            return json.dumps(dict(type="assistant", message=message)).encode() + b"\n"

        lib = history.Library(self.home)
        log.write_bytes(line(1))
        lib.scan()
        key = history.session_key("claude", log)
        original = lib.data[key].copy()
        with log.open("ab") as stream:
            stream.write(line(2) + line(3))
        # Lower the progress threshold so a transient failure follows the first checkpoint.
        with patch.object(history, "MB", 8), patch.object(
            history, "parse", side_effect=[history.parse(line(2), "claude"), OSError("busy")]
        ):
            lib.scan()
        self.assertEqual(lib.errors, 1)
        self.assertEqual(lib.data[key], original)
        self.assertEqual(lib.cache[key][2], {"1"})
        lib.scan()
        self.assertEqual((lib.data[key]["tokens"], lib.data[key]["count"]), (21, 3))
        self.assertEqual(lib.cache[key][2], {"1", "2", "3"})
        with log.open("ab") as stream:
            stream.write(line(3)[:10])
        lib.scan()
        with log.open("ab") as stream:
            stream.write(line(3)[10:])
        lib.scan()
        self.assertEqual((lib.data[key]["tokens"], lib.data[key]["count"]), (21, 4))


class LongSessionAPI(ServerCase):
    def test_old_attention_does_not_hide_completion(self):
        import jobs

        task = jobs.Task(self.data, dict(id=uuid4().hex, engine="codex", status="running"))
        task.owner = self.app.queue
        with patch("notifications.time.monotonic", return_value=10):
            task.emit(dict(type="text", text="请确认是否继续？"))
            self.app.notifications.drain()
        with patch("notifications.time.monotonic", return_value=10 + 8 * 3600):
            task.emit(dict(type="text", text="\n全部渲染完成。\n"))
            task.owner.finish(task, True, dict(seconds=28800, code=0))
        rows = self.app.notifications.snapshot()["items"]
        self.assertEqual([r["type"] for r in rows], ["job.completed", "job.needs_attention"])
        self.assertIn("全部渲染完成", rows[0]["body"])
        self.assertNotIn("请确认", rows[0]["body"])

    def test_recovery_ignores_corrupt_job_metadata_and_keeps_legacy_tasks_visible(self):
        import jobs

        self.login()
        directory = self.data / "jobs"
        directory.mkdir(exist_ok=True)
        for started in (None, 42):
            job_id = uuid4().hex
            task = dict(id=job_id, engine="codex", status="succeeded")
            if started is not None:
                task["started"] = started
            with (directory / (job_id + ".jsonl")).open("x", encoding="utf8") as stream:
                for meta in (task, dict(task, started=[]), dict(task, status="invalid")):
                    stream.write(json.dumps(dict(type="job", job=meta)) + "\n")
        self.app.queue = jobs.Queue(self.data, self.app.lib)
        status, _, rows = self.call("jobs")
        self.assertEqual(status, 200)
        self.assertEqual([(r["started"], r["status"]) for r in rows], [(42, "succeeded"), (0, "succeeded")])

    def test_agent_probes_do_not_wait_for_one_another_or_gpu(self):
        with (
            patch("jobs.agents", return_value=[]) as claude,
            patch("jobs.agy_sessions", return_value={"test": {"state": "idle"}}) as agy,
            patch("hub.gpu_stats") as gpu,
            patch("hub.time.sleep", side_effect=InterruptedError),
        ):
            with self.assertRaises(InterruptedError):
                self.app.monitor_agents("claude")
            claude.assert_called_once_with()
            self.assertGreater(self.app.agents_at, 0)
            agy.assert_not_called()
            with self.assertRaises(InterruptedError):
                self.app.monitor_agents("antigravity")
            claude.assert_called_once_with()
            agy.assert_called_once_with()
            self.assertEqual(self.app.lib.agy["test"]["state"], "idle")
            gpu.assert_not_called()
            with self.assertRaises(InterruptedError):
                self.app.monitor()
            gpu.assert_called_once_with()
            claude.assert_called_once_with()
            agy.assert_called_once_with()

    def stream(self, raw, status, offset=0):
        self.login()
        path = self.data / "output.jsonl"
        path.write_bytes(raw)
        self.app.queue.tasks["demo"] = SimpleNamespace(file=path, meta=dict(status=status))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        self.addCleanup(conn.close)
        conn.request(
            "GET",
            "/api/events?id=demo&after=0",
            headers={"Cookie": self.cookie, "Last-Event-ID": str(offset)},
        )
        response = conn.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        return response

    def test_completed_stream_finishes_after_corrupt_and_partial_frames(self):
        import jobs

        start = b'{"text":"before"}\n'
        end = b'{"text":"after"}\n'
        raw = start + b"broken\nnull\n[]\n" + b"x" * 800 + b"\n" + end
        with patch.object(jobs, "FRAME_LIMIT", 512):
            response = self.stream(raw + b'{"type":', "succeeded", len(start))
            body = response.read()
        self.assertEqual(body.count(b"event: end"), 1)
        self.assertIn(f"id: {len(raw)}\n".encode() + b"data: " + end, body)
        self.assertIn("超大记录".encode(), body)
        for bad in (b"before", b"broken", b"data: null", b"data: []"):
            self.assertNotIn(bad, body)

    def test_incomplete_oversized_tail_waits_without_rereading_or_publishing_a_bad_cursor(self):
        import jobs
        import threading

        raw = b"x" * 2048
        read = jobs.read_frame
        drained = threading.Event()
        reads = []

        def observe(stream):
            reads.append(stream.tell())
            line = read(stream)
            if line is None:
                drained.set()
            return line

        with patch.object(jobs, "FRAME_LIMIT", 512), patch.object(jobs, "read_frame", observe):
            response = self.stream(raw, "running")
            self.assertTrue(drained.wait(1))
            time.sleep(0.35)
            self.assertEqual(reads.count(0), 1)
            with (self.data / "output.jsonl").open("ab") as stream:
                stream.write(b'\n{"text":"next"}\n')
            self.app.queue.tasks["demo"].meta["status"] = "succeeded"
            body = response.read()
        self.assertIn(b"id: 2049\n", body)
        self.assertNotIn(b"id: 2048\n", body)
        self.assertIn(b"next", body)
        self.assertIn(b"event: end", body)

    def test_nonstandard_json_never_reaches_browser_parser(self):
        raw = b'{"bad":NaN}\n{"bad":Infinity}\n{"text":"OK"}\n'
        response = self.stream(raw, "succeeded")
        body = response.read()
        self.assertNotIn(b"bad", body)
        self.assertIn(b"OK", body)

    def test_running_stream_retains_partial_then_shutdown_wakes_reader(self):
        raw = b'{"text":"first"}\n'
        response = self.stream(raw + b'{"text":"sec', "running", len(raw))
        self.assertEqual(response.readline().strip(), b"retry: 1800")
        response.readline()
        with (self.data / "output.jsonl").open("ab") as stream:
            stream.write(b'ond"}\n')
        end = (self.data / "output.jsonl").stat().st_size
        self.assertEqual(response.readline().strip(), f"id: {end}".encode())
        self.assertIn(b"second", response.readline())
        started = time.monotonic()
        self.server.shutdown()
        response.read()
        self.assertLess(time.monotonic() - started, 1)


class RequestBudgets(Sandbox):
    def test_ollama_only_gets_longer_budget(self):
        import polish

        for provider, seconds in (("ollama", 60), ("openai", 12), ("ark", 12), ("deepseek", 12)):
            with self.subTest(provider=provider), patch("polish._api_key", return_value="fixture"), patch(
                "polish.http.client.HTTPConnection"
            ) as connection:
                response = connection.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
                config = dict(model="demo", base_url="http://127.0.0.1:8080/v1")
                self.assertEqual(polish.complete(provider, config, []), "ok")
                self.assertEqual(connection.call_args.kwargs["timeout"], seconds)

    def test_speech_watchdog_joins_on_success_and_decode_error(self):
        import speech

        child = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(b'{"device":"cpu","text":"ok"}\n{\n'))
        with patch.object(speech, "_worker", child), patch.object(speech.threading, "Timer") as timer:
            self.assertEqual(speech._exchange("cpu", b"test"), "ok")
            with self.assertRaises(ValueError):
                speech._exchange("cpu", b"test")
            self.assertEqual(
                timer.return_value.method_calls, [call.start(), call.cancel(), call.join()] * 2
            )

    def test_hotkey_waits_for_transcription_and_polishing(self):
        import hotkey

        helper = hotkey.Helper("fixture", lambda: {}, port=8080)
        with patch("hotkey.http.client.HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"text":"ok"}'
            self.assertEqual(helper.request("transcribe", b"demo", "audio/wav"), {"text": "ok"})
            self.assertEqual(connection.call_args.kwargs["timeout"], 300)
