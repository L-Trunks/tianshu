import json
import os
import sqlite3
import time
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from uuid import uuid4

import zstandard

import engines
import history
import session_archive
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

    def test_local_only_rename_survives_rescan_and_restart(self):
        for engine in self.keys:
            title = engine + " 试验"
            response = self.command("/rename " + title, engine, syncNative=False)
            self.assertEqual(response["title"], title)
            self.assertFalse(response["synced"])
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
        self.assertFalse((self.home / ".gemini/antigravity-cli/annotations").exists())
        self.assertFalse((self.home / ".codex/session_index.jsonl").exists())

    def test_claude_default_sync_appends_and_refreshes_cache(self):
        path = self.home / self.files["claude"][0]
        before = path.read_bytes()
        old = time.time() - 5
        os.utime(path, (old, old))
        self.app.lib.scan()
        self.app.agents = []
        self.app.agents_at = time.monotonic()

        response = self.command("/rename 桌面标题")
        self.assertTrue(response["synced"], response)
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(before))
        self.assertEqual(
            json.loads(raw[len(before) :]),
            dict(type="custom-title", customTitle="桌面标题", sessionId=self.sid),
        )
        key = self.keys["claude"]
        self.assertEqual(self.app.lib.cache[key][1], len(raw))
        self.assertEqual(self.app.lib.titles[key][0], "桌面标题")
        fresh = history.Library(self.home)
        fresh.scan()
        self.assertEqual(fresh.get(key)[0]["title"], "桌面标题")
        self.assertEqual(fresh.get(key)[0]["count"], 2)

        self.assertFalse(self.command("/rename 本地最高", syncClaude=False)["synced"])
        self.app.lib.scan()
        self.assertEqual(self.app.lib.get(key)[0]["title"], "本地最高")
        self.assertEqual(path.read_bytes(), raw)

    def test_claude_conflicts_keep_original_log(self):
        path = self.home / self.files["claude"][0]
        before = path.read_bytes()
        self.app.agents = []
        self.app.agents_at = time.monotonic()
        os.utime(path, None)
        self.app.lib.scan()
        self.assertIn("2 秒", self.command("/rename 刚写完")["sync_detail"])
        old = time.time() - 5
        os.utime(path, (old, old))
        self.app.lib.scan()
        self.app.agents_at = time.monotonic() - 30
        self.assertIn("空闲", self.command("/rename 旧状态")["sync_detail"])
        self.app.agents_at = time.monotonic()
        self.app.agents = [dict(kind="interactive", sessionId=self.sid)]
        self.assertIn("占用", self.command("/rename 桌面会话")["sync_detail"])
        self.app.agents = []
        task = SimpleNamespace(
            meta=dict(engine="claude", resume=self.sid, status="succeeded"), pending=[{}]
        )
        with patch.dict(self.app.queue.tasks, demo=task):
            self.assertIn("排队", self.command("/rename 排队会话")["sync_detail"])
        with session_archive.locked_reader(path):
            self.assertIn("忙", self.command("/rename 文件锁定")["sync_detail"])
        self.assertEqual(path.read_bytes(), before)
        path.write_bytes(before + b'{"type":')
        os.utime(path, (old, old))
        self.app.lib.scan()
        self.assertFalse(self.command("/rename 尾行未完成")["synced"])
        self.assertEqual(path.read_bytes(), before + b'{"type":')

    def test_agy_sync_replaces_only_top_level_title_and_backs_up(self):
        target = self.home / ".gemini/antigravity-cli/annotations" / f"{self.sid}.pbtxt"
        self.assertTrue(self.command("/rename 新建标注", "antigravity")["synced"])
        self.assertEqual(history.annotation_title(self.home, self.sid), "新建标注")
        prefix = b'\xef\xbb\xbf# title:"ignored"\r\nother:{title:"nested"} enum_value:title title: '
        suffix = b" pinned:true\r\n"
        before = prefix + rb'"\344\270\255"' + suffix
        target.write_bytes(before)
        self.assertEqual(history.annotation_title(self.home, self.sid), "中")
        name = '/review "引用" \\路径'
        response = self.command("/rename " + name, "antigravity")
        self.assertTrue(response["synced"], response)
        expected = prefix + json.dumps(name, ensure_ascii=False).encode() + suffix
        self.assertEqual(target.read_bytes(), expected)
        self.assertEqual(history.annotation_title(self.home, self.sid), name)
        self.assertIn(before, [p.read_bytes() for p in self.trash.rglob("*.pbtxt")])

    def test_agy_active_locked_and_malformed_annotations_are_preserved(self):
        target = self.home / ".gemini/antigravity-cli/annotations" / f"{self.sid}.pbtxt"
        target.parent.mkdir()
        original = b'title:"old"'
        target.write_bytes(original)
        self.app.agy = {self.sid: {"state": "active"}}
        self.assertFalse(self.command("/rename 活跃", "antigravity")["synced"])
        self.app.agy = {}
        with session_archive.locked_reader(target):
            self.assertFalse(self.command("/rename 文件锁定", "antigravity")["synced"])
        self.assertEqual(target.read_bytes(), original)
        damaged = b'title:"unfinished'
        target.write_bytes(damaged)
        self.assertFalse(self.command("/rename 破损文件", "antigravity")["synced"])
        self.assertEqual(target.read_bytes(), damaged)

    def make_codex_db(self, name_column=""):
        db = self.home / ".codex/state_5.sqlite"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA journal_mode=PERSIST")
            conn.execute(f"CREATE TABLE threads(id TEXT PRIMARY KEY, title TEXT{name_column})")
            conn.executemany(
                "INSERT INTO threads(id, title) VALUES (?, ?)", [(self.sid, "old"), ("other", "keep")]
            )
            conn.commit()
        return db

    def test_codex_sync_appends_index_and_updates_both_database_names(self):
        db = self.make_codex_db(", name TEXT")
        index = db.with_name("session_index.jsonl")
        prior = b'{"id":"other","thread_name":"keep"}'
        index.write_bytes(prior)
        response = self.command("/rename Codex 标题", "codex")
        self.assertTrue(response["synced"], response)
        self.assertEqual(index.read_bytes().splitlines()[0], prior)
        entry = json.loads(index.read_bytes().splitlines()[1])
        self.assertEqual((entry["id"], entry["thread_name"]), (self.sid, "Codex 标题"))
        self.assertTrue(entry["updated_at"].endswith("Z"))
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(
                dict(conn.execute("SELECT id, title FROM threads")), {self.sid: "Codex 标题", "other": "keep"}
            )
            self.assertEqual(
                conn.execute("SELECT name FROM threads WHERE id=?", (self.sid,)).fetchone(), ("Codex 标题",)
            )

    def test_codex_busy_database_keeps_index_and_local_title(self):
        db = self.make_codex_db()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            response = self.command("/rename 索引仍生效", "codex")
            self.assertFalse(response["synced"])
            self.assertIn("索引已更新", response["sync_detail"])
            self.assertEqual(
                conn.execute("SELECT title FROM threads WHERE id=?", (self.sid,)).fetchone(), ("old",)
            )
        self.assertEqual(history.codex_titles(self.home)[self.sid], "索引仍生效")
        self.assertEqual(self.app.lib.get(self.keys["codex"])[0]["title"], "索引仍生效")
        self.assertTrue(self.command("/rename 旧版数据库", "codex")["synced"])

    def test_codex_locked_index_skips_database_update(self):
        db = self.make_codex_db()
        index = db.with_name("session_index.jsonl")
        index.write_bytes(b"{}\n")
        with session_archive.locked_reader(index):
            self.assertFalse(self.command("/rename 索引锁定", "codex")["synced"])
        self.assertEqual(index.read_bytes(), b"{}\n")
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(
                conn.execute("SELECT title FROM threads WHERE id=?", (self.sid,)).fetchone(), ("old",)
            )

    def test_native_paths_reject_traversal_and_hardlinks(self):
        key = self.keys["antigravity"]
        row = self.app.lib.data[key]
        with patch.dict(self.app.lib.data, {key: {**row, "sid": "../escape"}}):
            self.command("/rename 拒绝", "antigravity", status=400)
        victim = self.root / "untouched"
        victim.write_bytes(b"protected")
        index = self.home / ".codex/session_index.jsonl"
        os.link(victim, index)
        self.assertFalse(self.command("/rename 不能跟随硬链接", "codex")["synced"])
        self.assertEqual(victim.read_bytes(), b"protected")

    def test_agy_annotation_directory_cannot_escape_mock_home(self):
        alias = self.home / ".gemini/antigravity-cli/annotations"
        outside = self.root / "outside"
        outside.mkdir()
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(outside), str(alias))
        else:
            alias.symlink_to(outside, target_is_directory=True)
        response = self.command("/rename 隔离目录", "antigravity")
        self.assertFalse(response["synced"])
        self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows 原生组件")
    def test_unavailable_windows_native_sync_keeps_local_title(self):
        with patch("commands.win32file", None):
            response = self.command("/rename 组件缺失", "codex")
        self.assertFalse(response["synced"])
        self.assertIn("组件不可用", response["sync_detail"])
        self.assertFalse((self.home / ".codex/session_index.jsonl").exists())
        self.assertEqual(self.app.lib.get(self.keys["codex"])[0]["title"], "组件缺失")

    def test_dsh_reports_local_only(self):
        path = self.home / self.files["dsh"][0]
        response = self.command("/rename 仅天枢", "dsh")
        self.assertFalse(response["synced"])
        self.assertIn("DSH", response["sync_detail"])
        self.assertEqual(path.read_bytes(), self.originals[path])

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
        self.command("/rename no", status=400, syncClaude="true")
        self.command("/rename no", status=400, syncNative=1)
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
        self.assertEqual(self.app.queue.tasks["claude"].stop.call_args_list,
                         [call(continue_queue=True), call(continue_queue=False)])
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
