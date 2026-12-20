import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import zstandard

import engines
import history
from test_server import ServerCase


class CommandTests(ServerCase):
    def setUp(self):
        super().setUp()
        sid = str(uuid4())
        self.files = {
            "claude": (
                f".claude/projects/example/{sid}.jsonl",
                [
                    dict(type="user", message=dict(content="第一条提问")),
                    dict(type="assistant", message=dict(content="示例回答")),
                    dict(type="custom-title", sessionId=sid, customTitle="原生标题"),
                ],
            ),
            "codex": (
                f".codex/sessions/2025/01/02/rollout-2025-01-02T03-04-05-{sid}.jsonl",
                [
                    dict(type="session_meta", payload=dict(id=sid, cwd=str(self.root))),
                    dict(type="response_item", payload=dict(type="message", role="user", content="问题")),
                ],
            ),
            "antigravity": (
                f".gemini/antigravity-cli/brain/{sid}/.system_generated/logs/transcript.jsonl",
                [
                    dict(type="USER_INPUT", content="问题"),
                ],
            ),
            "dsh": (
                f".dsh/sessions/group/{sid}/session.v4.jsonl.zstd",
                [
                    dict(type="session", id=sid, cwd=str(self.root), version=4),
                    dict(
                        type="user/message",
                        seq=1,
                        data=dict(message=dict(content=[dict(type="text", text="压缩记录")])),
                    ),
                ],
            ),
        }
        self.originals = {}
        for engine, (relative, rows) in self.files.items():
            path = self.home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            lines = [(json.dumps(row, ensure_ascii=False) + "\n").encode() for row in rows]
            if engine == "dsh":
                lines = [zstandard.ZstdCompressor().compress(line) for line in lines]
            self.originals[path] = b"".join(lines)
            path.write_bytes(self.originals[path])
        self.app.lib.scan()
        self.keys = {r["engine"]: k for k, r in self.app.lib.data.items()}
        self.assertEqual(set(self.keys), set(self.files))
        self.sid = sid
        self.login()

    def command(self, text, engine="claude", status=200, **extra):
        code, _, result = self.call(
            "command", dict(key=self.keys[engine], engine=engine, text=text, **extra)
        )
        self.assertEqual(code, status, (text, result))
        return result

    def test_auth_origin_and_method(self):
        for endpoint, body in [("commands?engine=claude", None), ("command", {"text": "/help"})]:
            self.assertEqual(self.call(endpoint, body, Cookie="")[0], 401)
            self.assertEqual(self.call(endpoint, body, Origin="https://other.example")[0], 403)
            self.assertEqual(self.call(endpoint, body, **{"Sec-Fetch-Site": "none"})[0], 403)
        self.assertEqual(self.call("command")[0], 405)
        self.assertEqual(self.call("commands", {})[0], 405)
        self.assertEqual(self.call("commands?engine=unknown")[0], 400)
        self.assertIn("commands", self.call("status")[2]["capabilities"])

    def test_catalog_for_all_engines_is_names_only(self):
        for folder in (
            ".agents/skills/shared-demo",
            ".claude/skills/private-demo",
            ".agents/skills/vim",
            ".codex/skills/codex-demo",
            ".gemini/skills/gemini-demo",
            ".agents/skills/Rename",
        ):
            path = self.home / folder / "SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_text("never return this content", "utf8")
        for engine in engines.RUNNERS:
            code, _, response = self.call("commands?engine=" + engine)
            self.assertEqual(code, 200)
            self.assertNotIn("never return", str(response))
            self.assertNotIn(str(self.home), str(response))
            rows = response["commands"]
            skills = {r["name"] for r in rows if r["kind"] == "skill"}
            self.assertIn("shared-demo", skills)
            self.assertEqual("private-demo" in skills, engine == "claude")
            self.assertEqual("codex-demo" in skills, engine == "codex")
            self.assertEqual("gemini-demo" in skills, engine in ("gemini", "antigravity"))
            self.assertFalse({"vim", "Rename"} & skills)
            self.assertEqual("model" in {r["name"] for r in rows}, engine == "claude")

    def test_native_and_skill_passthrough(self):
        for text in (
            "/compact keep tests",
            "/review",
            "/init",
            "/plan",
            "/custom-skill arg",
            "/plugin:check",
        ):
            self.assertEqual(self.command(text)["kind"], "passthrough")
        with patch.object(self.app.queue, "submit", return_value={"ok": True}) as submit:
            payload = {"prompt": "/compact keep tests"}
            self.assertEqual(self.call("jobs", payload)[0], 201)
            self.assertEqual(submit.call_args.args[0], payload)

    def test_no_local_or_terminal_command_can_reach_a_job(self):
        import commands

        self.assertEqual(len(commands.LOCAL), 19)
        self.assertEqual(len(commands.TERMINAL), 12)
        for name in commands.TERMINAL:
            self.assertEqual(self.command("/" + name)["kind"], "blocked")
        with patch.object(self.app.queue, "submit") as submit, patch.object(
            self.app.queue, "message"
        ) as message:
            for name in (*commands.LOCAL, *commands.TERMINAL):
                text = "  /" + name.upper() + "\targ"
                self.assertEqual(self.call("jobs", {"prompt": text})[0], 400)
                self.assertEqual(self.call("jobs/message", {"text": text})[0], 400)
            submit.assert_not_called()
            message.assert_not_called()

    def test_rename_survives_rescan_and_restart_without_native_writes(self):
        for engine in self.keys:
            title = engine + " 试验"
            self.assertEqual(self.command("/rename " + title, engine)["title"], title)
        self.app.lib.scan()
        expected = {k + ":" + self.sid: k + " 试验" for k in self.keys}
        self.assertEqual(json.loads((self.data / "titles.json").read_text("utf8")), expected)
        other = history.Library(self.home, archive_log=self.data / "audit.jsonl")
        other.scan()
        for lib in (self.app.lib, other):
            for k, key in self.keys.items():
                self.assertEqual(lib.get(key)[0]["title"], k + " 试验")
        for path, raw in self.originals.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(len(list(self.home.rglob("titles.json"))), 0)

    def test_rename_before_history_is_indexed_preserves_replay_prompt(self):
        meta = dict(engine="codex", session=str(uuid4()), title="original prompt", started=1)
        self.app.queue.tasks["demo"] = SimpleNamespace(meta=meta, pending=[], held=[])
        for text in ("/rename Release notes", "/sandbox read-only"):
            self.assertEqual(self.call("command", dict(jobId="demo", text=text))[0], 200)
        (row,) = self.call("jobs")[2]
        self.assertEqual(row["displayTitle"], "Release notes")
        self.assertEqual(row["commandSettings"], {"sandbox": "read-only"})
        self.assertEqual(row["title"], "original prompt")

    def test_title_file_changed_after_startup_is_not_clobbered(self):
        path = self.data / "titles.json"
        path.write_text("{", "utf8")
        self.command("/rename no", status=400)
        self.assertEqual(path.read_text("utf8"), "{")

    def test_invalid_inputs_do_not_mutate_files(self):
        for text in (
            "/rename",
            "/rename " + "a" * 81,
            "/help arg",
            "/theme neon",
            "/cwd ..",
            "/cwd " + str(self.home),
            "/sandbox read-only",
            "/model unknown",
            "/fork yes",
        ):
            self.command(text, status=400)
        self.command("/rename no", status=400, syncClaude=True)
        self.command("/status", status=400, settings={"cwd": str(self.home)})
        self.command("/rename no", status=400, jobId="missing")
        self.assertEqual(
            self.call("command", dict(text="/rename no", engine="codex", key=self.keys["claude"]))[0], 400
        )
        self.assertFalse((self.data / "titles.json").exists())

    def test_damaged_title_file_is_preserved(self):
        path = self.data / "titles.json"
        path.write_text("{", "utf8")
        self.app.lib = history.Library(self.home, archive_log=self.data / "audit.jsonl")
        self.app.lib.scan()
        self.command("/rename no", status=400)
        self.assertEqual(path.read_text("utf8"), "{")

    def test_settings_match_dispatch_and_session_listing(self):
        (self.root / "child").mkdir()
        for engine, name, value, expected in [
            ("claude", "model", "opus", "opus"),
            ("claude", "effort", "high", "high"),
            ("claude", "fork", "on", True),
            ("claude", "cwd", "child", str(self.root / "child")),
            ("codex", "sandbox", "read-only", "read-only"),
            ("antigravity", "mode", "plan", "plan"),
            ("antigravity", "effort", "xhigh", "xhigh"),
        ]:
            result = self.command(f"/{name} {value}", engine)
            self.assertEqual(result["settings"], {name: expected})
            self.assertIn(value, self.command("/" + name, engine)["message"])
        sessions = self.call("sessions?empty=1")[2]["items"]
        self.assertEqual(
            next(r for r in sessions if r["engine"] == "claude")["commandSettings"]["fork"], True
        )
        self.assertEqual(self.command("/model default")["settings"], {"model": ""})
        self.command("/mode auto", "antigravity", 400)
        self.command("/cwd child", "dsh", 400)

    def test_status_cost_and_help(self):
        self.assertIn("CPU", self.command("/status")["message"])
        self.assertIn("/rename", self.command("/help")["message"])
        task = SimpleNamespace(meta=dict(engine="claude", session=self.sid, usd=0.25, status="succeeded"))
        self.app.queue.tasks["done"] = task
        for name in ("cost", "usage"):
            self.assertIn("$0.250000", self.command("/" + name)["message"])

    def test_actions_do_not_archive_or_dispatch(self):
        for name, action in [
            ("theme light", "theme"),
            ("resume", "resume"),
            ("clear", "new"),
            ("new", "new"),
            ("delete", "delete"),
        ]:
            self.assertEqual(self.command("/" + name)["action"], action)
        self.assertEqual(self.app.queue.tasks, {})
        self.assertTrue(all(p.exists() for p in self.originals))

    def test_stop_only_current_session(self):
        for engine in ("claude", "codex"):
            self.app.queue.tasks[engine] = SimpleNamespace(
                meta=dict(engine=engine, session=self.sid, status="running"), stop=Mock()
            )
        for name in ("stop", "cancel"):
            self.assertEqual(self.command("/" + name)["action"], "stop")
        self.assertEqual(self.app.queue.tasks["claude"].stop.call_count, 2)
        self.app.queue.tasks["codex"].stop.assert_not_called()

    def test_export_to_relay(self):
        for engine, expected in [("claude", "示例回答"), ("dsh", "压缩记录")]:
            url = self.command("/export", engine)["download"]
            status, headers, data = self.call(url.removeprefix("/api/"))
            self.assertEqual(status, 200)
            self.assertTrue(headers["Content-Disposition"].startswith("attachment"))
            self.assertIn(expected, data.decode("utf8"))

    def test_slash_history_only_collapses_command_lines(self):
        self.assertEqual(history.structured("/demo:check input")[0]["text"], "⌘ /demo:check")
        self.assertEqual(history.structured("/tmp/example.txt")[0]["role"], "user")
