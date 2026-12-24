import io
import json
import subprocess
import sys
import threading
import time
import tracemalloc
from types import SimpleNamespace
from unittest.mock import Mock, patch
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

    def test_result_releases_queue_while_leader_and_descendant_keep_stdout_open(self):
        queue = jobs.Queue(self.data, None)
        sid = str(uuid4())
        first_id, next_id = uuid4().hex, uuid4().hex
        started, release, descendant, write_after, wrote = (
            self.data / name for name in ("started", "release", "descendant", "write-after", "wrote")
        )
        code = """import json, pathlib, subprocess, sys, time
sid, started, release, descendant, write_after, wrote = sys.argv[1:]
text = json.loads(sys.stdin.buffer.readline())['message']['content']
print(json.dumps(dict(type='system', subtype='init', session_id=sid)))
if text == 'first':
    subprocess.Popen([sys.executable, '-I', '-B', '-c', '''
from pathlib import Path
import os, sys, time
Path(sys.argv[1]).touch()
while not Path(sys.argv[2]).exists():
    time.sleep(.02)
for _ in range(8):
    os.write(1, b'x' * 65536)
Path(sys.argv[3]).touch()
time.sleep(30)
''', descendant, write_after, wrote])
    pathlib.Path(started).touch()
    while not pathlib.Path(release).exists():
        time.sleep(.02)
print(json.dumps(dict(type='result', subtype='success', session_id=sid, result=text)))
if text == 'first':
    time.sleep(30)
"""
        spawn = jobs.Task.spawn

        def headless_agent():
            return [dict(sessionId=sid, kind="interactive", status="busy", pid=queue.tasks[first_id].proc.pid)]

        with patch.object(jobs.Task, "spawn", lambda task, cmd, env: spawn(
            task, self.fixture(code, sid, *map(str, (started, release, descendant, write_after, wrote))), env
        )), patch.object(jobs, "agents", side_effect=headless_agent):
            queue.submit(dict(request=first_id, engine="claude", cwd=str(self.root),
                              prompt="first", confirmed=True), "fixture")
            first = queue.tasks[first_id]
            try:
                deadline = time.monotonic() + 4
                while not started.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(started.exists())
                queue.message(dict(id=first_id, mode="queue", request=next_id, text="next"), "fixture")
                release.touch()
                self.assertTrue(first.finished.wait(4), "terminal result left the queue waiting for CLI exit")
                self.assertEqual(first.meta["status"], "succeeded")
                self.assertTrue(descendant.exists())
                self.assertTrue(next(row for row in queue.snapshot() if row["id"] == first_id)["background"])
                following = queue.tasks[next_id]
                self.assertTrue(following.finished.wait(4))
                self.assertEqual((following.meta["status"], following.meta["code"]), ("succeeded", 0))
                desktop = dict(headless_agent()[0], pid=first.proc.pid + 1)
                self.assertTrue(queue.claude_occupied(sid, [*headless_agent(), desktop]))
                write_after.touch()
                deadline = time.monotonic() + 4
                while not wrote.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(wrote.exists(), "background descendant could not finish writing to stdout")
                self.assertNotIn("x" * 100, first.file.read_text("utf-8"))
                queue.stop(first_id, background=True)
                self.assertEqual(first.meta["status"], "succeeded")
            finally:
                for task in list(queue.tasks.values()):
                    task.stop()
                    if task.tree:
                        task.tree.terminate()
                    self.assertTrue(task.finished.wait(5))

    def test_claude_early_result_followed_by_main_turn_activity(self):
        task = self.task()
        sid = str(uuid4())
        code = """import json, sys, time
sid = sys.argv[1]
sys.stdin.buffer.readline()
def emit(**row):
    print(json.dumps(dict(session_id=sid, **row)))
emit(type='system', subtype='init')
emit(type='result', subtype='success', num_turns=0, result='')
time.sleep(2.1)
emit(type='result', subtype='success', result='early')
time.sleep(1.1)
emit(type='assistant', message=dict(content=[dict(type='text', text='continuing'),
                                         dict(type='tool_use', name='fixture', id='tool')], stop_reason='tool_use'))
emit(type='result', subtype='success', result='tool lookalike')
time.sleep(2.0)
emit(type='user', message=dict(content=[dict(type='tool_result', tool_use_id='tool')]))
emit(type='assistant', message=dict(content=[dict(type='text', text='ready')], stop_reason='end_turn'))
emit(type='result', subtype='success', parent_tool_use_id='subagent', result='nested')
emit(type='result', subtype='success', result='final', usage=dict(output_tokens=42))
time.sleep(30)
"""
        runner = threading.Thread(target=task.run, args=(self.fixture(code, sid), "test"), daemon=True)
        runner.start()
        try:
            self.assertTrue(task.finished.wait(9))
            self.assertEqual((task.meta["status"], task.meta["results"], task.meta["tokens"]),
                             ("succeeded", 1, 42))
            log = task.file.read_text("utf-8")
            self.assertIn("continuing", log)
            self.assertNotIn("nested", log)
            self.assertNotIn("tool lookalike", log)
        finally:
            task.stop()
            if task.tree:
                task.tree.terminate()
            runner.join(5)

    def test_stdout_eof_without_result_keeps_task_stoppable(self):
        task = self.task()
        closed = self.data / "stdout-closed"
        code = """import os, pathlib, sys, time
sys.stdin.buffer.readline()
os.close(1)
os.close(2)
pathlib.Path(sys.argv[1]).touch()
time.sleep(30)
"""
        runner = threading.Thread(target=task.run, args=(self.fixture(code, str(closed)), "test"), daemon=True)
        runner.start()
        try:
            deadline = time.monotonic() + 4
            while not closed.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(closed.exists())
            self.assertFalse(task.finished.wait(.4))
            task.stop()
            self.assertTrue(task.finished.wait(4))
            self.assertEqual(task.meta["status"], "stopped")
            self.assertIsNone(task.tree)
        finally:
            task.stop()
            runner.join(5)

    def test_empty_receipt_only_completes_a_slash_command_on_clean_exit(self):
        code = """import json, sys
sys.stdin.buffer.readline()
print(json.dumps(dict(type='result', subtype='success', num_turns=0, result='', session_id=sys.argv[1])))
"""
        for prompt, expected in (("/compact", "succeeded"), ("fixture", "failed")):
            with self.subTest(prompt=prompt):
                task = self.task()
                task.run(self.fixture(code, str(uuid4())), prompt)
                self.assertEqual((task.meta["status"], task.meta["code"]), (expected, 0))

    def test_quick_nonzero_exit_after_terminal_result_is_preserved(self):
        task = self.task("codex")
        code = """import sys
sys.stdin.buffer.read()
print('{"type":"turn.completed","usage":{"output_tokens":7}}')
sys.exit(23)
"""
        task.run(self.fixture(code), "test")
        self.assertEqual((task.meta["status"], task.meta["code"], task.meta["background"]),
                         ("failed", 23, False))

    def test_pipe_read_error_cleans_up_the_owned_process(self):
        task = self.task()
        with patch.object(jobs._CliOutput, "readinto", side_effect=OSError("fixture pipe error")):
            task.run(self.fixture("import time; time.sleep(30)"), "test")
        self.assertEqual(task.meta["status"], "failed")
        self.assertIsNotNone(task.proc.returncode)
        self.assertIsNone(task.tree)

    def test_claude_early_result_cannot_complete_injected_turn(self):
        task = self.task()
        waiting, release = self.data / "first-result", self.data / "real-second-result"
        code = """import json, pathlib, sys, time
sid, waiting, release = sys.argv[1:]
initial, injected = [json.loads(sys.stdin.buffer.readline()) for _ in range(2)]
assert injected['message']['content'] == 'second'
for row in (initial, injected):
    print(json.dumps(dict(row, isReplay=True)))
def emit(**row):
    print(json.dumps(dict(session_id=sid, **row)))
emit(type='result', subtype='success', result='premature')
time.sleep(1.1)
emit(type='assistant', message=dict(content=[dict(type='text', text='first')], stop_reason='end_turn'))
emit(type='result', subtype='success', result='first', usage=dict(output_tokens=11))
pathlib.Path(waiting).touch()
while not pathlib.Path(release).exists():
    time.sleep(.02)
emit(type='assistant', message=dict(content=[dict(type='text', text='second')], stop_reason='end_turn'))
emit(type='result', subtype='success', result='second', usage=dict(output_tokens=7))
assert sys.stdin.buffer.read() == b''
"""
        runner = threading.Thread(
            target=task.run, args=(self.fixture(code, str(uuid4()), str(waiting), str(release)), "first"), daemon=True
        )
        runner.start()
        try:
            deadline = time.monotonic() + 4
            while not task.accepting and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(task.input("second"))
            deadline = time.monotonic() + 4
            while not waiting.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(waiting.exists())
            self.assertFalse(task.finished.wait(2.1))
            release.touch()
            self.assertTrue(task.finished.wait(4))
            self.assertEqual((task.meta["status"], task.meta["results"], task.meta["tokens"], task.meta["code"]),
                             ("succeeded", 2, 18, 0))
            self.assertNotIn("premature", task.file.read_text("utf-8"))
        finally:
            task.stop()
            if task.tree:
                task.tree.terminate()
            runner.join(5)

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

    def test_stop_can_continue_queue_and_foreground_occupancy_holds_it(self):
        for decision in ("continue", "default", "occupied"):
            with self.subTest(decision=decision):
                self.check_stop_queue(decision)

    def check_stop_queue(self, decision):
        base = self.data / uuid4().hex
        queue = jobs.Queue(base, None)
        sid = str(uuid4())
        first_id, next_id, injected_id = (uuid4().hex for _ in range(3))
        received = self.root / uuid4().hex
        code = """import json, pathlib, sys, time
sid, received = sys.argv[1:]
message = json.loads(sys.stdin.buffer.readline())['message']['content']
print(json.dumps(dict(type='system', session_id=sid)))
if message == 'first':
    injected = json.loads(sys.stdin.buffer.readline())['message']['content']
    pathlib.Path(received).write_text(injected, encoding='utf-8')
    time.sleep(30)
else:
    assert message == 'queued'
    print(json.dumps(dict(type='result', subtype='success', session_id=sid, result=message)))
"""
        spawn = jobs.Task.spawn
        agents = [dict(sessionId=sid, status="active", kind="interactive")] if decision == "occupied" else []
        with patch.object(jobs.Task, "spawn", lambda task, cmd, env: spawn(
            task, self.fixture(code, sid, str(received)), env
        )), patch.object(jobs, "agents", return_value=agents):
            queue.submit(dict(request=first_id, engine="claude", cwd=str(self.root),
                              prompt="first", confirmed=True), "fixture")
            first = queue.tasks[first_id]
            try:
                deadline = time.monotonic() + 4
                while not first.meta.get("session") and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(first.meta.get("session"), sid)
                injected = queue.message(dict(id=first_id, mode="inject", request=injected_id, text="injected"), "fixture")
                self.assertEqual(injected["mode"], "inject")
                deadline = time.monotonic() + 4
                while not received.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(received.read_text("utf-8"), "injected")
                queue.message(dict(id=first_id, mode="queue", request=next_id, text="queued"), "fixture")
                queue.stop(first_id, continue_queue=decision != "default")
                self.assertTrue(first.finished.wait(4))
                self.assertEqual(first.meta["status"], "stopped")
                self.assertIsNone(first.tree)
                self.assertNotIn(injected_id, queue.tasks)
                if decision == "default":
                    self.assertNotIn(next_id, queue.tasks)
                    held = first.held
                else:
                    child = queue.tasks[next_id]
                    self.assertTrue(child.finished.wait(4))
                    self.assertEqual(child.meta["status"], "failed" if agents else "succeeded")
                    if agents:
                        self.assertIsNone(child.proc)
                    held = child.held
                self.assertEqual([item["queue_id"] for item in held], [] if decision == "continue" else [next_id])
                recovered = jobs.Queue(base, None)
                self.assertEqual([item["queue_id"] for row in recovered.snapshot() for item in row["held"]],
                                 [] if decision == "continue" else [next_id])
            finally:
                for task in list(queue.tasks.values()):
                    task.stop()
                    task.stop(background=True)
                    self.assertTrue(task.finished.wait(5))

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
