import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from sandbox import Sandbox

import engines
import jobs


ALL = {
    "claude": "claude",
    "codex": "codex",
    "antigravity": "agy",
    "dsh": "dsh",
    "gemini": "gemini",
    "opencode": "opencode",
    "cursor": "cursor-agent",
    "aider": "aider",
}
ORIGINAL = {"claude", "codex", "antigravity", "dsh"}


class JobTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.lib = SimpleNamespace(home=self.home, data={}, paths={}, archived=set())
        self.lib.get = lambda key: (self.lib.data[key], self.lib.paths.get(key))
        self.found = {}
        for mock in (
            patch.object(jobs, "ROOT", self.root),
            patch.object(jobs, "EXCLUDED", ("blocked", self.root / "nested" / "reserved")),
            patch.object(engines.os, "get_exec_path", return_value=[str(self.home)]),
            patch.object(engines.shutil, "which", side_effect=self.find),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def find(self, name, *args, **kwargs):
        return self.found.get(Path(name).name)

    def install(self, *keys):
        for key in keys:
            name = ALL[key]
            path = self.home / (name + (".exe" if os.name == "nt" else ""))
            path.touch()
            if os.name != "nt":
                path.chmod(0o700)
            self.found[name] = str(path)

    def request(self, engine="codex", **fields):
        return dict(
            engine=engine,
            cwd=str(self.root),
            request=uuid4().hex,
            prompt="--help & 中文\n第二行",
            confirmed=True,
            **fields
        )

    def test_no_cli_hides_stale_history(self):
        self.lib.data["fixture"] = {"engine": "claude"}
        self.assertEqual(engines.discover(self.lib), [])

    def test_claude_only(self):
        self.install("claude")
        self.assertEqual([row["id"] for row in engines.discover(self.lib)], ["claude"])

    def test_four_native_engines(self):
        self.install(*ORIGINAL)
        rows = engines.discover(self.lib)
        self.assertEqual([row["id"] for row in rows], ["claude", "codex", "antigravity", "dsh"])
        self.assertTrue(all(row["can_dispatch"] and row["can_resume"] for row in rows))

    @unittest.skipUnless(os.name == "nt", "Windows npm entry point")
    def test_claude_npm_install(self):
        npm = self.home / "AppData/Roaming/npm"
        entry = npm / "node_modules/@anthropic-ai/claude-code/cli.js"
        entry.parent.mkdir(parents=True)
        for path in (entry, npm / "claude.cmd", npm / "node.exe"):
            path.touch()
        self.assertEqual(engines.command_prefix("claude"), [str(npm / "node.exe"), str(entry)])

    def test_discovery_only_lists_installed_and_refreshes(self):
        self.assertEqual(engines.discover(self.lib), [])
        self.install("dsh")
        self.lib.data["fixture"] = {"engine": "dsh"}
        rows = engines.discover(self.lib)
        self.assertEqual([r["id"] for r in rows], ["dsh"])
        self.assertTrue(rows[0]["has_sessions"])
        self.install(*ALL)
        rows = engines.discover(self.lib)
        self.assertEqual({r["id"] for r in rows if r["installed"] and r["can_dispatch"]}, set(ALL))
        self.assertEqual({r["id"] for r in rows if r["can_resume"]}, ORIGINAL)
        self.assertEqual({r["id"] for r in rows if r["can_inject"]}, {"claude", "antigravity"})
        self.assertNotIn(str(self.home), str(rows))

    @unittest.skipUnless(os.name == "nt", "Windows npm entry point")
    def test_npm_gemini_uses_node_and_rejects_unmapped_shell_wrappers(self):
        npm = self.home / "AppData" / "Roaming" / "npm"
        entry = npm / "node_modules" / "@google" / "gemini-cli" / "dist" / "index.js"
        entry.parent.mkdir(parents=True)
        for path in (entry, npm / "gemini.cmd", npm / "node.exe", npm / "cursor-agent.cmd"):
            path.touch()
        self.assertEqual(engines.command_prefix("gemini"), [str(npm / "node.exe"), str(entry)])
        with self.assertRaises(ValueError):
            engines.command_prefix("cursor")

    def test_path_lookup_rejects_relative_and_working_directory_programs(self):
        for path in ("codex.exe", str(Path.cwd() / "codex.exe")):
            self.found["codex"] = path
            self.assertIsNone(engines.which("codex"))
            self.assertFalse(engines.resolve("codex"))

    def test_workspace_rejects_escape_protected_and_excluded_directories(self):
        for name in ("child", "blocked", "nested/reserved", "nested/blocked", ".private"):
            (self.root / name).mkdir(parents=True)
        self.assertEqual(jobs.allowed("child"), self.root / "child")
        self.assertEqual(jobs.allowed(str(self.root)), self.root)
        for name in (
            "../home",
            str(self.home),
            "child/../nested",
            "blocked",
            "nested/reserved",
            "nested/blocked",
            ".private",
            "none",
            "x\x00",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                jobs.allowed(name)
        self.assertEqual(jobs.default_dir(str(self.home)), str(self.root))

    def test_workspace_rejects_link_even_when_target_is_inside(self):
        target = self.root / "target"
        target.mkdir()
        link = self.root / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # A junction exercises the same reparse guard without SeCreateSymbolicLinkPrivilege.
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        with self.assertRaises(ValueError):
            jobs.allowed(str(link))

    def test_original_commands_resume_and_enforce_permission_modes(self):
        self.install(*ORIGINAL)
        sid = str(uuid4())
        for key, args in {
            "claude": ["--permission-mode", "default", "--resume", sid],
            "codex": [
                "--sandbox",
                "workspace-write",
                "resume",
                "--json",
                "--skip-git-repo-check",
                sid,
                "-",
            ],
            "antigravity": ["--resume", sid],
            "dsh": ["--session-id", "session-" + sid, "-"],
        }.items():
            with self.subTest(key=key):
                argv = jobs.command(key, {}, "session-" + sid if key == "dsh" else sid, [])
                start = argv.index(args[0])
                self.assertEqual(argv[start : start + len(args)], args)
                for flag in ("bypassPermissions", "always-proceed", "--yolo", "--force"):
                    self.assertNotIn(flag, " ".join(argv))
        with self.assertRaises(ValueError):
            jobs.command("codex", {"sandbox": "danger-full-access"}, "", [])
        with self.assertRaises(ValueError):
            jobs.command("antigravity", {"mode": "auto"}, "", [])
        with self.assertRaises(ValueError):
            jobs.command("claude", {"permission_mode": "bypassPermissions"}, "", [])

    def test_claude_stdin_uses_uuid_and_other_input_protocols_stay_compatible(self):
        prompt = "--help & 中文\n第二行"
        message_id = str(uuid4())
        one = json.loads(jobs.stdin_data("claude", prompt, message_id))
        two = json.loads(jobs.stdin_data("claude", prompt))
        self.assertEqual(one, dict(type="user", uuid=message_id, message=dict(role="user", content=prompt)))
        self.assertEqual(str(UUID(two["uuid"])), two["uuid"])
        self.assertNotEqual(one["uuid"], two["uuid"])
        self.assertEqual(
            json.loads(jobs.stdin_data("antigravity", prompt)), dict(event="user", message=dict(content=prompt))
        )
        for engine in set(ALL) - {"claude", "antigravity"}:
            self.assertEqual(jobs.stdin_data(engine, prompt), prompt.encode("utf-8"))

    def test_new_commands_only_start_and_keep_option_shaped_prompt_literal(self):
        self.install("gemini", "opencode", "cursor", "aider")
        text = "--help & 中文"
        for key, required in {
            "gemini": ["--approval-mode", "default"],
            "opencode": ["run", "--format", "json"],
            "cursor": ["--", text],
            "aider": ["--message=" + text],
        }.items():
            with self.subTest(key=key):
                argv = jobs.command(key, {"prompt": text}, "", [])
                start = argv.index(required[0])
                self.assertEqual(argv[start : start + len(required)], required)
                with self.assertRaises(ValueError):
                    jobs.command(key, {}, str(uuid4()), [])

    @unittest.skipUnless(os.name == "nt", "Windows command-line size limit")
    def test_preflight_rejects_an_escaped_prompt_larger_than_createprocess_limit(self):
        self.install("cursor")
        queue = jobs.Queue(data_dir=self.data, lib=self.lib)
        request = self.request("cursor")
        request["prompt"] = '"' * 20000
        with self.assertRaises(ValueError):
            queue.prepare(request)

    def test_preflight_rejects_client_supplied_resume_and_new_only_parent(self):
        self.install("gemini", "codex")
        queue = jobs.Queue(data_dir=self.data, lib=self.lib)
        self.lib.data["new"] = {"engine": "gemini", "sid": str(uuid4()), "cwd": str(self.root)}
        for request in (self.request("gemini", source="new"), self.request(resume=str(uuid4()))):
            with self.assertRaises(ValueError):
                queue.prepare(request)
        req = self.request()
        req["confirmed"] = False
        with self.assertRaises(ValueError):
            queue.submit(req, "fixture")
        self.assertEqual(queue.snapshot(), [])

    def test_recovery_holds_unsent_intents_without_dispatching(self):
        self.check_recovered_intent(started=False)
        self.check_recovered_intent(started=True)

    def check_recovered_intent(self, *, started):
        job_id, rid = uuid4().hex, uuid4().hex
        file = self.data / "jobs" / (job_id + ".jsonl")
        file.parent.mkdir(exist_ok=True)
        saved = [
            {"type": "job", "job": {"id": job_id, "engine": "codex", "status": "running"}},
            {
                "type": "user",
                "request": rid,
                "receipt": {"mode": "queue"},
                "mode": "queue",
                "text": "pending",
            },
        ]
        if started:
            saved.append({"type": "queue", "queue_id": rid, "action": "started"})
        file.write_text("\n".join(map(json.dumps, saved)), "utf-8")
        for _ in range(2):
            queue = jobs.Queue(base=self.data, lib=self.lib)
            row = next(row for row in queue.snapshot() if row["id"] == job_id)
            self.assertEqual(row["status"], "interrupted")
            self.assertEqual([item["text"] for item in row["held"]], ["pending"])
            self.assertEqual(queue.running(), 0)
        log = [json.loads(line) for line in file.read_text("utf-8").splitlines()]
        self.assertEqual([item["action"] for item in log if item["type"] == "queue"].count("held"), 1)

    @unittest.skipUnless(os.name == "nt", "Windows suspended process enrollment")
    def test_failed_job_enrollment_never_runs_the_suspended_program(self):
        self.install("aider")
        queue = jobs.Queue(self.data, self.lib)
        spawn = jobs.Task.spawn
        stamp = self.data / "executed"
        script = "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()"
        with patch.object(jobs, "_assign_job", return_value=False), patch.object(
            jobs.Task,
            "spawn",
            lambda task, cmd, env: spawn(
                task,
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    script,
                    str(stamp),
                ],
                env,
            ),
        ):
            task = queue.tasks[queue.submit(self.request("aider"), "fixture")["id"]]
            try:
                self.assertTrue(task.finished.wait(6))
                self.assertEqual(task.meta["status"], "failed")
                self.assertFalse(stamp.exists())
            finally:
                task.stop()

    def test_fixture_queue_runs_and_resumes_dsh_with_persistent_events(self):
        self.install("dsh")
        queue = jobs.Queue(self.data, self.lib)
        sid = "session-" + str(uuid4())
        script = """import json, sys
assert sys.stdin.buffer.read().decode('utf8') == sys.argv[2]
for value in [dict(type='session', sessionId=sys.argv[1]),
              dict(type='text', text='fixture answer'),
              dict(type='final', sessionId=sys.argv[1], text='fixture answer', reason=dict(kind='completed'))]:
    print(json.dumps(value), flush=True)
"""
        spawn = jobs.Task.spawn

        def fixture(task, cmd, env):
            with_resume = ["--session-id", sid] if task.meta["parent"] else []
            self.assertEqual(cmd[cmd.index("--json") + 1 :], with_resume + ["-"])
            return spawn(task, [sys.executable, "-I", "-B", "-c", script, sid, request["prompt"]], env)

        with patch.object(jobs.Task, "spawn", fixture):
            request = self.request("dsh")
            first = self.run_request(queue, request)
            request = self.request("dsh", parent=first.meta["id"])
            second = self.run_request(queue, request)
        rows = [json.loads(line) for line in second.file.read_text("utf-8").splitlines()]
        self.assertEqual("".join(row["text"] for row in rows if row["type"] == "text"), "fixture answer")
        self.assertEqual(second.meta["session"], sid)
        self.assertEqual(second.meta["resume"], sid)
        self.assertEqual(jobs.Queue(self.data, self.lib).running(), 0)

    def run_request(self, queue, request):
        meta = queue.submit(request, "fixture")
        task = queue.tasks[meta["id"]]
        try:
            self.assertTrue(task.finished.wait(10))
            self.assertEqual(task.meta["status"], "succeeded", task.file.read_text("utf-8"))
        finally:
            task.stop()
        return task

    def test_new_cli_event_formats_and_one_shot_completion(self):
        self.install("gemini", "opencode", "cursor", "aider")
        fixtures = {
            "gemini": [
                {"type": "message", "role": "assistant", "content": "answer"},
                {"type": "result", "status": "success", "stats": {"total_tokens": 7}},
            ],
            "opencode": [
                {"type": "text", "part": {"text": "answer"}},
                {"type": "step_finish", "part": {"tokens": {"total": 7}}},
            ],
            "cursor": [
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "answer"}]}},
                {"type": "result", "subtype": "success", "result": "answer"},
            ],
            "aider": ["answer"],
        }
        queue = jobs.Queue(self.data, self.lib)
        spawn = jobs.Task.spawn
        for key, rows in fixtures.items():
            with self.subTest(key=key):
                wire = "\n".join(row if isinstance(row, str) else json.dumps(row) for row in rows)
                request = self.request(key)

                def fixture(task, cmd, env):
                    if key == "opencode":
                        self.assertEqual(json.loads(env["OPENCODE_PERMISSION"])["*"], "ask")
                    stdin = request["prompt"] if key in {"gemini", "opencode"} else ""
                    script = "import sys; assert sys.stdin.buffer.read().decode('utf8') == sys.argv[1]; print(sys.argv[2])"
                    return spawn(task, [sys.executable, "-I", "-B", "-c", script, stdin, wire], env)

                with patch.object(jobs.Task, "spawn", fixture):
                    task = self.run_request(queue, request)
                log = [json.loads(line) for line in task.file.read_text("utf-8").splitlines()]
                self.assertEqual("".join(r["text"] for r in log if r["type"] == "text").strip(), "answer")
                self.assertEqual(task.meta["results"], 1)
                with self.assertRaises(ValueError):
                    queue.message(
                        dict(id=task.meta["id"], request=uuid4().hex, text="next", mode="queue"), "fixture"
                    )

    def test_zero_exit_after_structured_error_does_not_report_success(self):
        self.install("opencode")
        queue = jobs.Queue(self.data, self.lib)
        spawn = jobs.Task.spawn
        with patch.object(
            jobs.Task,
            "spawn",
            lambda task, cmd, env: spawn(
                task,
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    'print(\'{"type":"error","error":{"data":{"message":"denied"}}}\')',
                ],
                env,
            ),
        ):
            task = queue.tasks[queue.submit(self.request("opencode"), "fixture")["id"]]
            try:
                self.assertTrue(task.finished.wait(10))
                self.assertEqual(task.meta["status"], "failed")
                self.assertIn("denied", task.file.read_text("utf-8"))
            finally:
                task.stop()

    def test_exited_leader_retains_descendant_holding_the_output_pipe(self):
        self.install("aider")
        queue = jobs.Queue(self.data, self.lib)
        spawn = jobs.Task.spawn
        script = "import subprocess,sys; subprocess.Popen([sys.executable, '-I', '-B', '-c', 'import time; time.sleep(30)']); print('answer', flush=True)"
        with patch.object(
            jobs.Task,
            "spawn",
            lambda task, cmd, env: spawn(
                task,
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    script,
                ],
                env,
            ),
        ):
            task = self.run_request(queue, self.request("aider"))
            try:
                self.assertEqual((task.meta["status"], task.meta["code"]), ("succeeded", 0))
                self.assertTrue(task.background)
                queue.stop(task.meta["id"], background=True)
            finally:
                task.stop(background=True)

    def test_stop_terminates_descendants_and_marks_task_stopped(self):
        self.install("aider")
        queue = jobs.Queue(self.data, self.lib)
        spawn = jobs.Task.spawn
        script = """import os, pathlib, subprocess, sys, time
subprocess.Popen([sys.executable, '-I', '-B', '-c', 'import time; time.sleep(30)'])
pathlib.Path(sys.argv[1]).touch()
time.sleep(30)
"""
        stamp = self.data / "started"
        with patch.object(
            jobs.Task,
            "spawn",
            lambda task, cmd, env: spawn(
                task,
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    script,
                    str(stamp),
                ],
                env,
            ),
        ):
            task = queue.tasks[queue.submit(self.request("aider"), "fixture")["id"]]
            try:
                from time import monotonic, sleep

                deadline = monotonic() + 6
                while not stamp.exists() and monotonic() < deadline:
                    sleep(0.02)
                self.assertTrue(stamp.exists())
                task.stop()
                self.assertTrue(task.finished.wait(6))
                self.assertEqual(task.meta["status"], "stopped")
            finally:
                task.stop()
