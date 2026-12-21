import errno
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import patch

from sandbox import Sandbox


SID = "12345678-1234-1234-1234-123456789abc"
OTHER = "87654321-1234-1234-1234-123456789abc"


def records(*rows):
    return b"".join((json.dumps(row, ensure_ascii=False) + "\n").encode() for row in rows)


def dsh(event, text, seq):
    return dict(type=event, seq=seq, data={"message": {"content": [{"type": "text", "text": text}]}})


class HistoryTests(Sandbox):
    def setUp(self):
        super().setUp()
        for target in ("shutil.which", "subprocess.run", "subprocess.Popen", "os.system"):
            guard = patch(target, side_effect=AssertionError(f"unexpected process probe: {target}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.jobs = SimpleNamespace(
            DONE={"succeeded", "failed", "stopped", "interrupted"},
            agents=lambda: [],
            occupied=lambda sid, agents: bool(agents),
            agy_states=lambda: {},
        )
        jobs = patch.dict(sys.modules, {"jobs": self.jobs})
        jobs.start()
        self.addCleanup(jobs.stop)

        import history
        import session_archive

        self.history = history
        self.archive = session_archive
        self.audit = self.data / "audit.jsonl"
        self.lib = history.Library(self.home, archive_log=self.audit)
        self.queue = SimpleNamespace(lock=RLock(), tasks={}, archiving=set())
        self.app = SimpleNamespace(
            lib=self.lib, queue=self.queue, base=self.data, config=SimpleNamespace(trash_dir=self.trash)
        )

    def put(self, relative, data):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        old = time.time() - 120
        os.utime(path, (old, old))
        return path

    def claude(self):
        return self.put(
            f".claude/projects/example/{SID}.jsonl",
            records(
                {"type": "user", "message": {"content": "<user_request>问题</user_request>"}},
                {
                    "type": "assistant",
                    "message": {
                        "id": "m1",
                        "usage": {"input_tokens": 5},
                        "content": [
                            {"type": "tool_use", "name": "read", "input": {"path": "example.txt"}},
                            {"type": "text", "text": "回答"},
                        ],
                    },
                },
                {"type": "custom-title", "sessionId": SID, "customTitle": "Claude 标题"},
            ),
        )

    def codex(self):
        return self.put(
            f".codex/sessions/2025/01/02/rollout-2025-01-02T03-04-05-{SID}.jsonl",
            records(
                {"type": "session_meta", "payload": {"id": SID, "cwd": str(self.root)}},
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "Codex 问题"},
                        ],
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {"total_tokens": 9},
                        },
                    },
                },
            ),
        )

    def agy(self):
        return self.put(
            f".gemini/antigravity-cli/brain/{SID}/.system_generated/logs/transcript.jsonl",
            records(
                {"type": "USER_INPUT", "content": "AGY 问题"},
                {"type": "PLANNER_RESPONSE", "content": "AGY 回答"},
            ),
        )

    def compressed(self, version=4, sid=SID):
        import zstandard

        compress = zstandard.ZstdCompressor().compress
        raw = [
            records({"type": "session", "id": sid, "cwd": str(self.root), "version": version}),
            records(dsh("user/message", "DSH 问题", 1)),
        ]
        raw.extend(records(dsh("user/message", f"第 {seq} 轮", seq)) for seq in range(2, 43))
        raw.append(records(dsh("assistant/message", "字" * 13000, 43)))
        # The first record split crosses independent zstd frame boundaries.
        return self.put(
            f".dsh/sessions/group/{sid}/session.v{version}.jsonl.zstd",
            compress(raw[0][:20]) + compress(b"".join(raw)[20:]),
        )

    def key(self, engine):
        return next(k for k, row in self.lib.data.items() if row["engine"] == engine)

    def test_engine_metadata_and_history_contract(self):
        claude = self.claude()
        self.codex()
        self.agy()
        self.put(f".gemini/antigravity-cli/annotations/{SID}.pbtxt", b'title: "AGY title"\n')
        self.put(f".dsh/sessions/{SID}.jsonl", records(dsh("user/message", "DSH 问题", 1)))
        self.put(".codex/state_5.sqlite", b"")
        with sqlite3.connect(self.home / ".codex/state_5.sqlite") as db:
            db.execute("PRAGMA journal_mode=MEMORY")
            db.execute("CREATE TABLE threads (id, title)")
            db.execute("INSERT INTO threads VALUES (?, ?)", (SID, "Codex title"))
        db.close()
        self.lib.scan()
        for engine, title, count, tokens in (
            ("claude", "Claude 标题", 2, 5),
            ("codex", "Codex title", 1, 9),
            ("antigravity", "AGY title", 2, 0),
            ("dsh", "DSH 问题", 1, 0),
        ):
            with self.subTest(engine=engine):
                row, path = self.lib.get(self.key(engine))
                self.assertEqual((row["title"], row["count"], row["tokens"]), (title, count, tokens))
                self.assertTrue(path.is_relative_to(self.home))
        rows = self.history.page(claude, "claude")["rows"]
        self.assertEqual(
            [row["role"] for row in self.history.timeline(rows)], ["user", "tools", "assistant"]
        )
        self.assertEqual(rows[0]["text"], "问题")

    def test_compressed_v3_v4_pages_and_fragments(self):
        path_v3 = self.compressed(3)
        self.compressed(4, OTHER)
        self.lib.scan()
        self.assertEqual({row["sid"]: row["count"] for row in self.lib.data.values()}, {SID: 43, OTHER: 43})
        latest = self.history.page(path_v3, "dsh")
        self.assertGreater(latest["before"], 0)
        self.assertEqual(latest["rows"][0]["text"], "第 3 轮")
        original = self.history.page(path_v3, "dsh", latest["before"])
        self.assertEqual([row["text"] for row in original["rows"]], ["DSH 问题", "第 2 轮"])
        self.assertEqual(original["before"], 0)
        self.assertEqual(
            self.history.fragment(path_v3, "dsh", latest["rows"][-1]["more"]),
            {"text": "字" * 1000, "more": ""},
        )

    def test_truncated_dsh_frame_invalidates_previously_indexed_file(self):
        path = self.compressed()
        self.lib.scan()
        self.assertEqual(len(self.lib.data), 1)
        import zstandard

        with path.open("ab") as stream:
            stream.write(zstandard.ZstdCompressor().compress(records(dsh("user/message", "尾帧", 44)))[:-2])
        self.lib.scan()
        self.assertEqual(self.lib.errors, 1)
        self.assertFalse(self.lib.data)

    def test_registration_adds_a_generic_engine_without_touching_builtin_decoders(self):
        path = self.put(".extension/session.jsonl", records({"role": "user", "text": "扩展问题"}))
        self.history.register_engine(
            "test_extension", sources=lambda home: [(home / ".extension/session.jsonl", "example")]
        )
        self.lib.scan()
        row, indexed = self.lib.get(self.key("test_extension"))
        self.assertEqual((indexed, row["title"]), (path, "扩展问题"))
        self.assertEqual(self.history.page(indexed, "test_extension")["rows"][0]["role"], "user")

    def test_archive_restores_from_durable_manifest_and_suppresses_index_only_dsh(self):
        path = self.compressed()
        self.put(".dsh-tui/session-index.json", json.dumps({"entries": {SID: {"title": "索引标题"}}}).encode())
        raw = path.read_bytes()
        self.lib.scan()
        key = self.key("dsh")
        result = self.archive.archive(self.app, key)
        self.assertEqual(
            (result["ok"], result["key"], result["sid"], result["archived"]), (True, key, SID, 1)
        )
        archived = Path(result["archive_dir"])
        self.assertEqual(archived.relative_to(self.trash).parts[0], time.strftime("%Y-%m-%d"))
        journal = [
            json.loads(line)
            for line in (archived / "restore-manifest.jsonl").read_text("utf8").splitlines()
        ]
        entry = next(row for row in journal if row["status"] == "ok")
        self.assertEqual(Path(entry["source"]), path.parent)
        self.assertEqual((Path(entry["destination"]) / path.name).read_bytes(), raw)
        self.assertFalse(path.exists())
        self.assertFalse(self.lib.data)
        restarted = self.history.Library(self.home, archive_log=self.audit)
        restarted.scan()
        self.assertFalse(restarted.data)
        self.assertIn(self.history.session_ref("dsh", SID), restarted.archived)

    def test_repeated_archive_allocates_distinct_operations(self):
        path = self.codex()
        self.lib.scan()
        first = self.archive.archive(self.app, self.key("codex"))
        self.codex()
        self.lib.scan()
        second = self.archive.archive(self.app, self.key("codex"))
        self.assertNotEqual(first["archive_dir"], second["archive_dir"])
        for result in (first, second):
            self.assertTrue((Path(result["archive_dir"]) / "files" / path.relative_to(self.home)).is_file())

    def test_active_or_unknown_sessions_stay_in_place(self):
        path = self.claude()
        self.lib.scan()
        key = self.key("claude")
        self.queue.tasks["pending"] = SimpleNamespace(
            meta={"status": "succeeded", "engine": "claude", "resume": SID}, pending=["message"]
        )
        with self.assertRaises(self.archive.Busy):
            self.archive.archive(self.app, key)
        self.queue.tasks.clear()
        self.jobs.agents = lambda: None
        with self.assertRaises(self.archive.Busy):
            self.archive.archive(self.app, key)
        self.assertTrue(path.is_file())
        self.assertFalse(self.queue.archiving)

    def test_archive_with_unsafe_target_does_not_move_other_attachments(self):
        path = self.agy()
        base = self.home / ".gemini/antigravity-cli"
        db = self.put(f".gemini/antigravity-cli/conversations/{SID}.db", b"fixture")
        annotation = base / "annotations" / f"{SID}.pbtxt"
        annotation.parent.mkdir()
        os.link(db, annotation)
        self.lib.scan()
        with self.assertRaises(ValueError):
            self.archive.archive(self.app, self.key("antigravity"))
        self.assertTrue(path.is_file())
        self.assertTrue(db.is_file())
        self.assertTrue(annotation.is_file())

    def test_target_change_during_archive_rejects_before_any_move(self):
        path = self.claude()
        attachment = self.put(f".claude/projects/example/{SID}/agent.jsonl", b"before\n")
        self.lib.scan()
        key = self.key("claude")

        new_file = attachment.with_name("new-agent.jsonl")
        calls = 0

        def changes_during_probe():
            nonlocal calls
            calls += 1
            if calls == 2:
                new_file.write_bytes(b"new\n")
            return []

        self.jobs.agents = changes_during_probe
        with self.assertRaises(self.archive.Busy):
            self.archive.archive(self.app, key)
        self.assertTrue(path.is_file())
        self.assertEqual(attachment.read_bytes(), b"before\n")
        self.assertEqual(new_file.read_bytes(), b"new\n")
        self.assertFalse(self.queue.archiving)

    def test_partial_move_keeps_originals_and_records_recovery_locations(self):
        path = self.claude()
        attachment = self.put(f".claude/projects/example/{SID}/agent.jsonl", b"attachment\n")
        self.lib.scan()
        original_move = self.archive.move

        def fail_main_log(src, dest):
            if src == path:
                raise PermissionError("simulated sharing violation")
            original_move(src, dest)

        with patch.object(self.archive, "move", side_effect=fail_main_log):
            with self.assertRaises(self.archive.Busy):
                self.archive.archive(self.app, self.key("claude"))
        (journal,) = self.trash.glob("*/*/restore-manifest.jsonl")
        rows = [json.loads(line) for line in journal.read_text("utf8").splitlines()]
        self.assertEqual([row["status"] for row in rows], ["planned", "planned", "ok", "incomplete"])
        moved = Path(rows[2]["destination"]) / attachment.name
        self.assertEqual(moved.read_bytes(), b"attachment\n")
        self.assertTrue(path.is_file())
        self.assertFalse(self.audit.read_bytes())
        self.assertFalse(self.queue.archiving)

    def test_open_file_blocks_archive(self):
        path = self.codex()
        self.lib.scan()
        with path.open("rb") as open_file:
            if os.name == "posix":
                import fcntl

                fcntl.flock(open_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(self.archive.Busy):
                self.archive.archive(self.app, self.key("codex"))
        self.assertTrue(path.is_file())

    def agy_archive_fixture(self):
        log = self.agy()
        relative = f".gemini/antigravity-cli/conversations/{SID}.db"
        db = self.put(relative, b"")
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA journal_mode=MEMORY")
            conn.execute("CREATE TABLE fixture (message TEXT)")
            conn.execute("INSERT INTO fixture VALUES ('archived')")
            conn.commit()
        old = time.time() - 120
        os.utime(db, (old, old))
        wal = self.put(relative + "-wal", b"")
        shm = self.put(relative + "-shm", bytes(32768))
        annotation = self.put(f".gemini/antigravity-cli/annotations/{SID}.pbtxt", b'title: "title"\n')
        self.jobs.agy_states = lambda: {SID: "idle"}
        self.lib.scan()
        return db, wal, shm, annotation, log

    def agy_manifest(self):
        (journal,) = self.trash.glob("*/*/restore-manifest.jsonl")
        return [json.loads(line) for line in journal.read_text("utf8").splitlines()]

    def test_agy_archive_moves_sqlite_group_annotation_and_transcript_tree(self):
        db, wal, shm, annotation, log = self.agy_archive_fixture()
        brain = log.parents[2]
        attachment = self.put(brain.relative_to(self.home) / "attachment.txt", b"attachment\n")
        originals = {src: src.read_bytes() for src in (db, wal, shm, annotation, log, attachment)}
        result = self.archive.archive(self.app, self.key("antigravity"))
        self.assertEqual(result["archived"], 5)
        rows = self.agy_manifest()
        self.assertEqual([row["status"] for row in rows], ["planned"] * 5 + ["ok"] * 5)
        self.assertEqual(len({row["operation"] for row in rows}), 1)
        self.assertEqual({Path(row["source"]) for row in rows[:5]}, {db, wal, shm, annotation, brain})
        for source, data in originals.items():
            dest = Path(result["archive_dir"]) / "files" / source.relative_to(self.home)
            self.assertEqual(dest.read_bytes(), data)
            self.assertFalse(source.exists())
        self.assertFalse(self.lib.data)

    def test_agy_requires_explicit_idle(self):
        sources = self.agy_archive_fixture()
        key = self.key("antigravity")
        for states in (None, {}, {OTHER: "idle"}, {SID: "active"}, {SID: "waiting"}):
            with self.subTest(states=states):
                self.jobs.agy_states = lambda: states
                with self.assertRaises(self.archive.Busy):
                    self.archive.archive(self.app, key)
                self.assertTrue(all(src.is_file() for src in sources))
        self.assertFalse(list(self.trash.iterdir()))

    def test_agy_wal_blocks_archive(self):
        db, wal, shm, annotation, log = self.agy_archive_fixture()
        self.put(wal.relative_to(self.home), b"WAL frame")
        with self.assertRaises(self.archive.Busy):
            self.archive.archive(self.app, self.key("antigravity"))
        self.assertTrue(all(src.is_file() for src in (db, wal, shm, annotation, log)))
        self.assertFalse(list(self.trash.iterdir()))

    def test_agy_journal_blocks_archive_even_when_empty(self):
        sources = self.agy_archive_fixture()
        relative = sources[0].relative_to(self.home).as_posix() + "-journal"
        for data in (b"", b"rollback journal"):
            with self.subTest(data=data):
                journal = self.put(relative, data)
                with self.assertRaises(self.archive.Busy):
                    self.archive.archive(self.app, self.key("antigravity"))
                self.assertEqual(journal.read_bytes(), data)
                self.assertTrue(all(src.is_file() for src in sources))
        self.assertFalse(list(self.trash.iterdir()))

    def test_idle_agy_locked_files_block_before_any_move(self):
        sources = self.agy_archive_fixture()
        for path in sources:
            with self.subTest(path=path.name), path.open("rb") as held:
                if os.name == "posix":
                    import fcntl

                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(self.archive.Busy):
                    self.archive.archive(self.app, self.key("antigravity"))
                self.assertTrue(all(src.is_file() for src in sources))
        self.assertFalse(list(self.trash.iterdir()))

    def test_agy_wal_growth_at_move_boundary_keeps_group_in_place(self):
        db, wal, shm, annotation, log = self.agy_archive_fixture()
        original_reader = self.archive.locked_reader
        original_validate = self.archive.validate

        def reader(path, **kwargs):
            # Model a writer that can bypass the WAL lease and change the real file.
            return wal.open("rb") if path == wal else original_reader(path, **kwargs)

        def validate(home, path, folder):
            info = original_validate(home, path, folder)
            if home == self.trash:
                with wal.open("ab") as stream:
                    stream.write(b"new WAL frame")
            return info

        with (
            patch.object(self.archive, "locked_reader", side_effect=reader),
            patch.object(self.archive, "validate", side_effect=validate),
        ):
            with self.assertRaises(self.archive.Busy):
                self.archive.archive(self.app, self.key("antigravity"))
        self.assertEqual(wal.read_bytes(), b"new WAL frame")
        self.assertTrue(all(src.is_file() for src in (db, shm, annotation, log)))
        self.assertTrue(all(not Path(row["destination"]).exists() for row in self.agy_manifest()))

    def test_agy_new_sidecar_after_manifest_aborts_before_any_move(self):
        log = self.agy()
        base = ".gemini/antigravity-cli/conversations"
        db = self.put(f"{base}/{SID}.db", b"database")
        self.jobs.agy_states = lambda: {SID: "idle"}
        self.lib.scan()
        original_write = self.archive.write_entries

        def write_entries(stream, entries):
            rows = list(entries)
            original_write(stream, rows)
            if rows[0]["status"] == "planned":
                self.put(f"{base}/{SID}.db-shm", bytes(32768))

        with patch.object(self.archive, "write_entries", side_effect=write_entries):
            with self.assertRaises(self.archive.Busy):
                self.archive.archive(self.app, self.key("antigravity"))
        self.assertTrue(db.is_file() and log.is_file())
        self.assertEqual(db.with_suffix(".db-shm").read_bytes(), bytes(32768))
        self.assertTrue(all(not Path(row["destination"]).exists() for row in self.agy_manifest()))

    def test_agy_failure_mid_move_rolls_back_in_reverse_order(self):
        db, wal, shm, annotation, log = sources = self.agy_archive_fixture()
        before = {src: src.read_bytes() for src in sources}
        key = self.key("antigravity")
        original_move = self.archive.move
        restored = []

        def move(src, dest):
            if src == annotation:
                raise PermissionError("injected sharing violation")
            original_move(src, dest)
            if dest.is_relative_to(self.home):
                restored.append(dest)

        with patch.object(self.archive, "move", side_effect=move):
            with self.assertRaises(self.archive.Busy):
                self.archive.archive(self.app, key)
        self.assertEqual(restored, [shm, wal, db])
        self.assertEqual({src: src.read_bytes() for src in sources}, before)
        rows = self.agy_manifest()
        self.assertEqual(
            [Path(row["source"]) for row in rows if row["status"] == "rolled-back"], restored
        )
        self.assertTrue(all(not Path(row["destination"]).exists() for row in rows))
        self.assertEqual(self.lib.paths[key], log)
        self.assertFalse(self.lib.archived)
        self.assertFalse(self.audit.read_bytes())
        self.assertFalse(self.queue.archiving)

    def test_agy_rollback_preserves_both_copies_if_original_path_is_reoccupied(self):
        db, wal, shm, annotation, log = self.agy_archive_fixture()
        before = {src: src.read_bytes() for src in (db, wal, shm)}
        original_move = self.archive.move

        def move(src, dest):
            if src == annotation:
                with db.open("xb") as stream:
                    stream.write(b"new database")
                raise PermissionError("injected sharing violation")
            original_move(src, dest)

        with patch.object(self.archive, "move", side_effect=move):
            with self.assertRaisesRegex(OSError, "回滚未完成"):
                self.archive.archive(self.app, self.key("antigravity"))
        self.assertEqual(db.read_bytes(), b"new database")
        incomplete = {
            Path(row["source"]): Path(row["destination"])
            for row in self.agy_manifest()
            if row["status"] == "incomplete"
        }
        self.assertEqual({src: incomplete[src].read_bytes() for src in before}, before)
        self.assertFalse(wal.exists() or shm.exists())
        self.assertTrue(annotation.is_file() and log.is_file())
        self.assertFalse(self.audit.read_bytes())
        self.assertFalse(self.queue.archiving)

    def test_agy_failure_after_rename_also_restores_that_file(self):
        sources = self.agy_archive_fixture()
        db = sources[0]
        before = db.read_bytes()
        original_sync = self.archive.sync_directory
        failed = False

        def sync(path):
            nonlocal failed
            if path == db.parent and not failed:
                self.assertFalse(db.exists())
                failed = True
                raise OSError(errno.EIO, "injected sync failure after rename")
            original_sync(path)

        with patch.object(self.archive, "sync_directory", side_effect=sync):
            with self.assertRaises(OSError):
                self.archive.archive(self.app, self.key("antigravity"))
        self.assertTrue(failed)
        self.assertEqual(db.read_bytes(), before)
        self.assertTrue(all(src.is_file() for src in sources))
        rows = self.agy_manifest()
        self.assertIn(db, [Path(row["source"]) for row in rows if row["status"] == "rolled-back"])
        self.assertTrue(all(not Path(row["destination"]).exists() for row in rows))

    def test_cross_filesystem_rename_does_not_fall_back_to_copy_and_remove(self):
        path = self.codex()
        self.lib.scan()
        with patch.object(self.archive, "move", side_effect=OSError(errno.EXDEV, "cross-device")):
            with self.assertRaises(ValueError):
                self.archive.archive(self.app, self.key("codex"))
        self.assertTrue(path.is_file())
        (journal,) = self.trash.glob("*/*/restore-manifest.jsonl")
        rows = [json.loads(line) for line in journal.read_text("utf8").splitlines()]
        self.assertEqual([row["status"] for row in rows], ["planned", "incomplete"])
        self.assertFalse(Path(rows[0]["destination"]).exists())

    def test_invalid_cursor_and_hard_link_are_rejected(self):
        path = self.claude()
        self.lib.scan()
        key = self.key("claude")
        with self.assertRaises(ValueError):
            self.history.fragment(path, "claude", "1:0:0")
        os.link(path, self.root / "second-name.jsonl")
        with self.assertRaises(ValueError):
            self.lib.get(key)
        with self.assertRaises(ValueError):
            self.archive.archive(self.app, key)
        self.assertTrue(path.is_file())
