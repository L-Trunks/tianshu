import io
import json
import subprocess
import sys
import threading
import time
import tracemalloc
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from uuid import uuid4

from sandbox import Sandbox

import jobs


class OvernightTests(Sandbox):
    def setUp(self):
        super().setUp()
        for mock in (
            patch.object(jobs, "ROOT", self.root),
            patch.object(jobs.engines, "command_prefix", return_value=[sys.executable]),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def task(self, engine="claude"):
        return jobs.Task(self.data, dict(id=uuid4().hex, engine=engine, cwd=str(self.root)))

    def fixture(self, code, *args):
        return [sys.executable, "-I", "-B", "-u", "-c", code, *args]

    def test_guard_keeps_stdin_open_after_twelve_hours_on_first_and_later_turns(self):
        for engine in ("claude", "antigravity"):
            for results in (0, 1):
                with self.subTest(engine=engine, results=results):
                    task = self.task(engine)
                    task.tree = Mock()
                    task.tree.exited.return_value = False
                    task.last_output = 0
                    task.sent, task.results = results + 1, results
                    task.accepting = True
                    def finish_after_two_ticks(*_):
                        ticks.append(None)
                        if len(ticks) == 3:
                            task.finished.set()
                        return task.finished.is_set()

                    ticks = []
                    with patch.object(task.finished, "wait", side_effect=finish_after_two_ticks), patch.object(
                        jobs.time, "monotonic", return_value=12 * 3600
                    ):
                        task.guard()
                    self.assertTrue(task.accepting)
                    self.assertTrue(task.pipe.empty())
                    task.tree.terminate.assert_not_called()

    def test_closing_guard_logs_once_and_keeps_monitoring_leader(self):
        task = self.task()
        task.tree = Mock()
        task.tree.exited.side_effect = [False, False, True]
        task.accepting = True
        task.sent = 1
        task.result({"ok": True})
        self.assertFalse(task.accepting)
        terminated = []
        task.tree.terminate.side_effect = lambda: terminated.append(task.tree.exited.call_count)
        with patch.object(task.finished, "wait", return_value=False), patch.object(
            jobs.time, "monotonic", return_value=task.closing + 120
        ):
            with self.assertLogs(level="INFO") as log:
                task.guard()
        self.assertEqual(terminated, [3])
        self.assertEqual(len(log.output), 1)
        self.assertIn(task.meta["id"], log.output[0])
        self.assertEqual(task.failure, "")

    def mock_process(self, task, stdout):
        proc = Mock(returncode=None)
        proc.stdout = stdout
        proc.stdin = io.BytesIO()
        tree = Mock(job=object(), proc=proc)
        tree.exited.return_value = False

        def spawn(*args):
            task.proc, task.tree = proc, tree
            return proc

        return proc, tree, patch.object(task, "spawn", side_effect=spawn)

    def test_stdout_eof_timeout_keeps_task_stoppable_until_real_exit(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                task = self.task()
                proc, tree, spawn = self.mock_process(
                    task, io.BytesIO(b'{"type":"result","result":"done"}\n')
                )
                waiting, released = threading.Event(), threading.Event()

                def wait(timeout=None):
                    if timeout == 60:
                        raise subprocess.TimeoutExpired("fixture", timeout)
                    if timeout is not None:
                        raise subprocess.TimeoutExpired("fixture repeated wait", timeout)
                    waiting.set()
                    if not released.wait(3):
                        raise AssertionError("fixture did not release wait")
                    proc.returncode = 1 if stop else 0
                    return proc.returncode

                proc.wait.side_effect = wait
                tree.terminate.side_effect = released.set
                with spawn, patch.object(task, "guard"), patch.object(task.process_exited, "wait", return_value=True):
                    runner = threading.Thread(target=task.run, args=(["fixture"], "input"), daemon=True)
                    runner.start()
                    try:
                        self.assertTrue(waiting.wait(2))
                        self.assertEqual(task.meta["status"], "running")
                        tree.terminate.assert_not_called()
                        tree.close.assert_not_called()
                        if stop:
                            task.stop()
                        else:
                            released.set()
                        self.assertTrue(task.finished.wait(2))
                    finally:
                        released.set()
                        runner.join(4)
                self.assertEqual(proc.wait.call_args_list, [call(timeout=60), call()])
                tree.close.assert_called_once_with()
                self.assertEqual(task.meta["status"], "stopped" if stop else "succeeded")

    def test_posix_group_cleanup_precedes_leader_reap_even_after_eof_grace(self):
        task = self.task()
        proc, tree, spawn = self.mock_process(task, io.BytesIO(b'{"type":"result"}\n'))
        tree.job = None
        grace_elapsed, leader_exited = threading.Event(), threading.Event()
        tree.exited.side_effect = leader_exited.is_set
        actual_wait = task.process_exited.wait

        def wait_for_guard(timeout=None):
            if timeout == 60:
                grace_elapsed.set()
                return False
            return actual_wait(timeout)

        def reap():
            tree.terminate.assert_called_once_with()
            proc.returncode = 0
            return 0

        proc.wait.side_effect = reap
        with spawn, patch.object(task.process_exited, "wait", side_effect=wait_for_guard):
            runner = threading.Thread(target=task.run, args=(["fixture"], "input"), daemon=True)
            runner.start()
            try:
                self.assertTrue(grace_elapsed.wait(2))
                proc.wait.assert_not_called()
                tree.terminate.assert_not_called()
                leader_exited.set()
                self.assertTrue(task.finished.wait(2))
            finally:
                leader_exited.set()
                runner.join(4)
        proc.wait.assert_called_once_with()
        self.assertEqual(task.meta["status"], "succeeded")

    def test_exception_cleanup_wait_timeout_still_reaps_and_finishes(self):
        task = self.task()
        stdout = Mock()
        stdout.__enter__ = Mock(side_effect=OSError("closed"))
        stdout.__exit__ = Mock()
        proc, tree, spawn = self.mock_process(task, stdout)
        proc.wait.side_effect = [subprocess.TimeoutExpired("fixture", 5), 1]
        with spawn, patch.object(task, "guard"), self.assertLogs(level="WARNING"):
            task.run(["fixture"], "input")
        self.assertTrue(task.finished.is_set())
        self.assertEqual(task.meta["status"], "failed")
        self.assertEqual(proc.wait.call_args_list, [call(timeout=5), call()])
        tree.close.assert_called_once_with()

    def test_claude_replays_unique_input_uuids_and_finishes_merged_or_separate_turns(self):
        self.assertIn("--replay-user-messages", jobs.command("claude", {}, "", []))
        code = """import json, sys, uuid
one, two = [json.loads(sys.stdin.buffer.readline()) for _ in range(2)]
assert [row['message']['content'] for row in (one, two)] == ['one', 'two']
assert all(str(uuid.UUID(row['uuid'])) == row['uuid'] for row in (one, two))
assert one['uuid'] != two['uuid']
print(json.dumps(dict(one, isReplay=True)))
print(json.dumps(dict(one, isReplay=True)))
print(json.dumps(dict(two, isReplay=True)))
print(json.dumps(dict(type='result', result='first', usage=dict(output_tokens=11))))
if sys.argv[1] == 'separate':
    print(json.dumps(dict(type='assistant', message=dict(content=[dict(type='text', text='next')]))))
    print(json.dumps(dict(type='result', result='next', usage=dict(output_tokens=7))))
assert sys.stdin.buffer.read() == b''
"""
        for mode, results in (("merged", 1), ("separate", 2)):
            with self.subTest(mode=mode):
                task = self.task()
                runner = threading.Thread(target=task.run, args=(self.fixture(code, mode), "one"), daemon=True)
                runner.start()
                try:
                    deadline = time.monotonic() + 4
                    while not task.accepting and not task.finished.is_set() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(task.input("two"))
                    self.assertTrue(task.finished.wait(5))
                    self.assertEqual((task.meta["status"], task.meta["results"]), ("succeeded", results))
                    self.assertEqual(task.meta["tokens"], 11 if results == 1 else 18)
                    self.assertEqual(task.meta.get("coalesced", 0), 2 - results)
                    self.assertEqual(task.acknowledged, 2)
                    self.assertTrue(task.proc.stdin.closed)
                    self.assertNotIn("isReplay", task.file.read_text("utf-8"))
                finally:
                    task.stop()
                    runner.join(5)

    def test_merge_requires_both_replay_and_completed_write(self):
        for acknowledged, flushed in ((1, 2), (2, 1), (2, 2)):
            with self.subTest(acknowledged=acknowledged, flushed=flushed):
                task = self.task()
                task.sent, task.acknowledged, task.flushed = 2, acknowledged, flushed
                task.accepting = True
                task.result({"ok": True})
                self.assertEqual(task.accepting, (acknowledged, flushed) != (2, 2))

    def test_oversized_result_keeps_terminal_and_next_frame(self):
        sid = str(uuid4())
        code = """import json, sys
sys.stdin.buffer.readline()
print('malformed json')
print(json.dumps(dict(type='stream_event', event=None)))
result = 'x' * 65000 + '\\\\"' * 5000
print(json.dumps(dict(type='result', result=result, session_id=sys.argv[1], usage=dict(output_tokens=44))))
"""
        task = self.task()
        with patch.object(jobs, "FRAME_LIMIT", 4096):
            task.run(self.fixture(code, sid), "test")
        self.assertEqual(task.meta["status"], "succeeded")
        self.assertEqual((task.meta["session"], task.meta["results"], task.meta["tokens"]), (sid, 1, 44))
        self.assertIn("超长", task.file.read_text("utf-8"))

        with patch.object(jobs, "FRAME_LIMIT", 1024):
            stream = io.BytesIO(b"x" * 69000 + b'\n{"type":"result"}\n')
            self.assertIsNone(jobs.read_frame(stream))
            self.assertEqual(json.loads(jobs.read_frame(stream)), {"type": "result"})
            self.assertEqual(jobs.read_frame(stream), b"")

    def test_malformed_oversized_object_is_drained_with_bounded_memory(self):
        stream = io.BytesIO(b"{" + b"x" * (2 * 1024**2) + b'\n{"type":"result"}\n')
        with patch.object(jobs, "FRAME_LIMIT", 4096):
            tracemalloc.start()
            try:
                self.assertIsNone(jobs.read_frame(stream, cli=True))
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertLess(peak, 512 * 1024)
            self.assertEqual(json.loads(jobs.read_frame(stream)), {"type": "result"})

    def test_log_chunks_and_recovery_skips_malformed_and_output_records(self):
        task = self.task()
        task.status("running")
        text = "输出" * 33000 + "8" * 65000 + "!"
        task.output(dict(type="text", text=text))
        task.output(None)
        records = [json.loads(line) for line in task.file.read_bytes().splitlines()]
        chunks = [row["text"] for row in records if row["type"] == "text"]
        self.assertEqual([len(chunk) for chunk in chunks[:-1]], [32768] * 3)
        self.assertEqual("".join(chunks), text)
        with task.file.open("ab") as stream:
            stream.write(b'[]\n{"type":"user","request":[]}\n{"type":"queue","queue_id":{},"action":"held"}\n')
            stream.write(b'[[[\n{"type":"text","text":"' + b"x" * 69000 + b'"}\n')
            stream.write(b'{ "text": "skip this", "type": "tool" }\n')
        task.status("succeeded", code=0)
        with patch.object(jobs, "FRAME_LIMIT", 4096):
            with task.file.open("rb") as stream:
                self.assertEqual([row["type"] for row in jobs.recovery_records(stream)], ["job", "user", "queue", "job"])
            recovered = jobs.Queue(self.data, None)
        self.assertEqual(recovered.tasks[task.meta["id"]].meta["status"], "succeeded")

    def test_output_disk_error_preserves_result_and_sets_log_incomplete(self):
        task = self.task()
        append = jobs.append

        def busy(file, row):
            if row.get("type") == "text":
                with file.open("ab") as stream:
                    stream.write(b'{"type":"text","text":"torn')
                raise OSError("fixture disk busy")
            append(file, row)

        code = "import sys; sys.stdin.buffer.readline(); print('{\"type\":\"result\",\"result\":\"ok\"}')"
        with patch.object(jobs, "append", side_effect=busy), self.assertLogs(level="WARNING"):
            task.run(self.fixture(code), "test")
        self.assertEqual(task.meta["status"], "succeeded")
        self.assertTrue(task.meta["log_incomplete"])
        with task.file.open("rb") as stream:
            self.assertIn("result", [row["type"] for row in jobs.recovery_records(stream)])
        self.assertTrue(jobs.Queue(self.data, None).tasks[task.meta["id"]].meta["log_incomplete"])

    def test_unlogged_inject_does_not_reach_stdin(self):
        queue = jobs.Queue(self.data, None)
        task = self.task()
        task.status("running", session=str(uuid4()))
        queue.tasks[task.meta["id"]] = task
        task.tree = Mock()
        task.tree.exited.return_value = False
        task.proc = Mock(stdin=io.BytesIO())
        task.accepting = True
        rid = uuid4().hex
        with patch.object(jobs, "append", side_effect=OSError("fixture disk busy")), self.assertLogs(level="WARNING"):
            with self.assertRaises(OSError):
                queue.message(dict(id=task.meta["id"], mode="inject", request=rid, text="hold"), "fixture")
        self.assertTrue(task.pipe.empty())
        self.assertNotIn(rid, queue.requests)

    def test_interrupt_reaps_old_process_before_starting_replacement(self):
        queue = jobs.Queue(self.data, None)
        sid = str(uuid4())
        code = """import json, sys
row = json.loads(sys.stdin.buffer.readline())
print(json.dumps(dict(type='system', session_id=sys.argv[1])))
if row['message']['content'] == 'first':
    sys.stdin.buffer.read()
else:
    print(json.dumps(dict(type='result', result=row['message']['content'])))
"""
        spawn = jobs.Task.spawn
        first_id, queued_id, replacement_id = (uuid4().hex for _ in range(3))

        def run_fixture(task, cmd, env):
            if task.meta["id"] == replacement_id:
                first = queue.tasks[first_id]
                self.assertIsNotNone(first.proc.returncode)
                self.assertIsNone(first.tree)
                self.assertIn("--resume", cmd)
            return spawn(task, self.fixture(code, sid), env)

        with patch.object(jobs.Task, "spawn", run_fixture), patch.object(jobs, "agents", return_value=[]):
            queue.submit(dict(engine="claude", cwd=str(self.root), request=first_id, prompt="first", confirmed=True), "fixture")
            first = queue.tasks[first_id]
            try:
                deadline = time.monotonic() + 4
                while not first.meta.get("session") and not first.finished.is_set() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(first.meta.get("session"), sid)
                queue.message(dict(id=first_id, mode="queue", request=queued_id, text="hold"), "fixture")
                queue.message(
                    dict(id=first_id, mode="interrupt", request=replacement_id, text="replacement"), "fixture"
                )
                replacement = queue.tasks[replacement_id]
                self.assertTrue(replacement.finished.wait(5))
                self.assertEqual(first.meta["status"], "stopped")
                self.assertEqual([item["queue_id"] for item in first.held], [queued_id])
                self.assertEqual(replacement.meta["status"], "succeeded")
                self.assertEqual(replacement.meta["resume"], sid)
            finally:
                for task in queue.tasks.copy().values():
                    task.stop()
                    self.assertTrue(task.finished.wait(5))

    def test_interrupt_timeout_holds_replacement_and_does_not_launch_late(self):
        queue = jobs.Queue(self.data, None)
        task = self.task()
        task.status("running", session=str(uuid4()))
        task.owner = queue
        queue.tasks[task.meta["id"]] = task
        rid = uuid4().hex
        with patch.object(task.finished, "wait", return_value=False) as wait:
            with self.assertRaisesRegex(ValueError, "未并行改派"):
                queue.message(dict(id=task.meta["id"], mode="interrupt", request=rid, text="保留此条"), "fixture")
        wait.assert_called_once_with(12)
        self.assertEqual([(item["queue_id"], item["text"]) for item in task.held], [(rid, "保留此条")])
        queue.finish(task, False, {})
        self.assertEqual(len(queue.tasks), 1)
        self.assertEqual(queue.snapshot()[0]["held"], jobs.Queue(self.data, None).snapshot()[0]["held"])

    def test_agy_query_retries_timeout_and_preflight_warns_after_two_failures(self):
        sid = str(uuid4())
        with patch.object(jobs, "_probe_output", side_effect=[subprocess.TimeoutExpired("fixture", 5), f"{sid} 12:10 IDLE fixture".encode()]) as probe:
            self.assertEqual(jobs.agy_states(), {sid: "idle"})
            self.assertEqual(probe.call_count, 2)
        lib = SimpleNamespace(data={}, paths={}, archived=set())
        queue = jobs.Queue(self.data, lib)
        task = self.task("antigravity")
        task.status("succeeded", session=sid, cwd=str(self.root))
        queue.tasks[task.meta["id"]] = task
        with patch.object(jobs, "_probe_output", side_effect=subprocess.TimeoutExpired("fixture", 5)) as probe:
            plan = queue.prepare(dict(engine="antigravity", parent=task.meta["id"]))
        self.assertEqual(probe.call_count, 2)
        self.assertTrue(any("状态查询重试" in warning for warning in plan["warnings"]))
