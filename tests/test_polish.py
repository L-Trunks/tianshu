import importlib
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock, patch

from sandbox import Sandbox


class IsolatedCase(Sandbox):
    def setUp(self):
        super().setUp()
        self.allowed_address = None
        connect = socket.create_connection

        def loopback_only(address, *args, **kwargs):
            if address != self.allowed_address:
                raise AssertionError("测试仅允许连接本次 mock HTTP 服务")
            return connect(address, *args, **kwargs)

        guard = patch("socket.create_connection", side_effect=loopback_only)
        guard.start()
        self.addCleanup(guard.stop)

    def module(self, name):
        self.assertIsNotNone(importlib.util.find_spec(name), f"缺少 {name}.py")
        return importlib.import_module(name)

    def mock_http(self, replies):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.path, self.headers, payload))
                status, row = replies.get(self.path, (404, {}))
                data = json.dumps(row, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.assertNotEqual(server.server_port, 8795)
        self.allowed_address = server.server_address
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}", requests


def completion(text, finish_reason="stop"):
    return 200, {"choices": [{"finish_reason": finish_reason, "message": {"content": text}}]}


class PolishTests(IsolatedCase):
    def config(self, base, **settings):
        base.mkdir(parents=True, exist_ok=True)
        (base / "polish.json").write_text(json.dumps(settings, ensure_ascii=False), "utf-8")

    def test_openai_protocol_hotwords_and_home_settings(self):
        polish = self.module("polish")
        url, requests = self.mock_http({"/test/v1/chat/completions": completion("请更新术语表。")})
        os.environ["OPENAI_API_KEY"] = "test-only-openai"
        home_config = self.home / ".tianshu"
        self.config(
            home_config,
            provider="openai",
            hotwords=[" 术语表 ", "术语表", "FFmpeg"],
            providers={"openai": {"base_url": url + "/test/v1/", "model": "mock-editor"}},
        )
        studio = polish.Studio()
        row = studio.process("嗯，请更新术语表", save=True)
        self.assertEqual((row["text"], row["provider"], row["degraded"]), ("请更新术语表。", "openai", False))
        self.assertEqual(row["raw"], "嗯，请更新术语表")
        self.assertEqual(len(requests), 1)
        path, headers, body = requests[0]
        self.assertEqual(path, "/test/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer test-only-openai")
        self.assertEqual(headers.get_content_type(), "application/json")
        payload = json.loads(body)
        self.assertEqual(set(payload), {"model", "messages", "stream"})
        self.assertEqual(payload["model"], "mock-editor")
        self.assertIs(payload["stream"], False)
        system, user = payload["messages"]
        self.assertEqual(system["role"], "system")
        self.assertIn('["术语表", "FFmpeg"]', system["content"])
        self.assertEqual(user, {"role": "user", "content": "嗯，请更新术语表"})
        self.assertNotIn("test-only-openai", (home_config / "dictations.json").read_text("utf-8"))

    def test_protocol_failures_degrade_without_contacting_another_provider(self):
        polish = self.module("polish")
        deepseek = "/deepseek/v1/chat/completions"
        ark = "/ark/api/v3/chat/completions"
        replies = {deepseek: completion("测试结果。"), ark: completion("整理结果。")}
        url, requests = self.mock_http(replies)
        for provider, suffix in [("DEEPSEEK", "/deepseek/v1"), ("ARK", "/ark/api/v3")]:
            os.environ.update(
                {
                    f"TIANSHU_POLISH_{provider}_BASE_URL": url + suffix,
                    f"TIANSHU_POLISH_{provider}_MODEL": "mock-" + provider.lower(),
                    f"TIANSHU_POLISH_{provider}_API_KEY": "test-only-" + provider.lower(),
                }
            )
        os.environ["TIANSHU_POLISH_PROVIDER"] = "deepseek"
        studio = polish.Studio(self.data, self.trash)
        self.assertEqual(studio.process("原话", style="light")["text"], "测试结果。")
        self.assertEqual(requests[0][1]["Authorization"], "Bearer test-only-deepseek")
        self.assertEqual(studio.process("原话", provider="ark")["text"], "整理结果。")
        self.assertEqual(requests[1][1]["Authorization"], "Bearer test-only-ark")
        self.assertEqual(set(json.loads(requests[1][2])), {"model", "messages", "stream"})
        self.assertEqual([r[0] for r in requests], [deepseek, ark])
        for invalid in (
            (503, {"error": "mock unavailable"}),
            completion("截断结果", "length"),
            completion("<think>隐藏推理</think>"),
            completion("test-only-ark"),
            completion("  "),
            (200, {"unexpected": True}),
        ):
            with self.subTest(invalid=invalid):
                replies[deepseek] = invalid
                requests.clear()
                row = studio.process("原话")
                self.assertEqual((row["text"], row["provider"], row["degraded"]), ("原话", "deepseek", True))
                self.assertEqual([r[0] for r in requests], [deepseek])

    def test_ollama_has_no_required_auth_and_no_cloud_fallback(self):
        polish = self.module("polish")
        replies = {"/local/v1/chat/completions": completion("本地结果。")}
        url, requests = self.mock_http(replies)
        os.environ.update(
            OPENAI_API_KEY="test-only-openai", OPENAI_MODEL="mock-openai", OPENAI_BASE_URL=url + "/cloud/v1"
        )
        self.config(
            self.data,
            provider="ollama",
            ollama_model="mock-local:latest",
            providers={
                "ollama": {"base_url": url + "/local/v1/chat/completions"},
            },
        )
        studio = polish.Studio(self.data)
        self.assertEqual(studio.process("本地原话")["text"], "本地结果。")
        self.assertIsNone(requests[0][1].get("Authorization"))
        self.assertEqual(json.loads(requests[0][2])["model"], "mock-local:latest")
        replies["/local/v1/chat/completions"] = (500, {})
        row = studio.process("本地原话")
        self.assertTrue(row["degraded"])
        self.assertEqual(row["text"], "本地原话")
        self.assertEqual([r[0] for r in requests], ["/local/v1/chat/completions"] * 2)

    def test_missing_cloud_key_and_disabled_polish_do_not_request(self):
        polish = self.module("polish")
        url, requests = self.mock_http({})
        self.config(self.data, providers={"openai": {"base_url": url, "model": "mock"}})
        studio = polish.Studio(self.data)
        snapshot = studio.snapshot()
        self.assertFalse(snapshot["settings"]["auto_polish"])
        self.assertFalse(snapshot["settings"]["hotkey_enabled"])
        self.assertFalse(next(p for p in snapshot["providers"] if p["id"] == "openai")["configured"])
        self.assertTrue(studio.process("原文")["degraded"])
        self.assertEqual(studio.process("原文", enabled=False)["provider"], None)
        self.assertFalse(studio.process("原文", enabled=False)["degraded"])
        self.assertEqual(requests, [])

    def test_invalid_explicit_url_keeps_provider_unconfigured(self):
        polish = self.module("polish")
        os.environ["OPENAI_API_KEY"] = "test-only-openai"
        self.config(self.data, providers={"openai": {"base_url": "invalid URL", "model": "mock"}})
        studio = polish.Studio(self.data)
        self.assertFalse(
            next(p for p in studio.snapshot()["providers"] if p["id"] == "openai")["configured"]
        )
        self.assertTrue(studio.process("原话")["degraded"])
        studio.update({"hotwords": ["新词"]})
        self.assertTrue(polish.Studio(self.data).process("原话")["degraded"])

    def test_environment_overrides_file_without_being_written(self):
        polish = self.module("polish")
        url, requests = self.mock_http({"/env/chat/completions": completion("测试结果")})
        self.config(self.data, providers={"openai": {"base_url": url + "/file", "model": "file-model"}})
        os.environ.update(
            OPENAI_API_KEY="test-only-env-key", OPENAI_BASE_URL=url + "/env", OPENAI_MODEL="env-model"
        )
        studio = polish.Studio(self.data, self.trash)
        self.assertEqual(studio.process("测试")["text"], "测试结果")
        self.assertEqual(json.loads(requests[0][2])["model"], "env-model")
        studio.update({"hotwords": ["新词"]})
        settings = (self.data / "polish.json").read_text("utf-8")
        self.assertEqual(
            json.loads(settings)["providers"],
            {"openai": {"base_url": url + "/file", "model": "file-model"}},
        )
        self.assertNotIn("test-only-env-key", settings + json.dumps(studio.snapshot(), ensure_ascii=False))
        self.assertEqual(polish.Studio(self.data, self.trash).settings["hotwords"], ["新词"])

    def test_file_key_is_ignored_and_never_copied_to_backups(self):
        polish = self.module("polish")
        url, requests = self.mock_http({})
        self.config(
            self.data,
            providers={
                "openai": {
                    "base_url": url,
                    "model": "mock",
                    "api_key": "not-a-real-key",
                }
            },
        )
        studio = polish.Studio(self.data, self.trash)
        self.assertTrue(studio.process("原文")["degraded"])
        self.assertEqual(requests, [])
        studio.update({"hotwords": ["新词"]})
        files = [self.data / "polish.json", *self.trash.rglob("*.json")]
        self.assertGreater(len(files), 1)
        for path in files:
            self.assertNotIn("not-a-real-key", path.read_text("utf-8"))

    def test_invalid_settings_and_sensitive_input_are_rejected_before_writing(self):
        polish = self.module("polish")
        studio = polish.Studio(self.data, self.trash, ("test-only-protected",))
        for settings in (
            None,
            {"extra": True},
            {"beep": 1},
            {"selection_hotkey": "Mouse4"},
            {"hotwords": ["a\nb"]},
            {"hotwords": ["test-only-protected"]},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                studio.update(settings)
        for value in (None, " ", "x" * 40001, "test-only-protected", "api_key=sample-value"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                studio.process(value, save=True)
        self.assertEqual(list(self.data.iterdir()), [])

    def test_saved_dictation_can_be_archived_to_explicit_trash(self):
        polish = self.module("polish")
        studio = polish.Studio(self.data, self.trash)
        row = studio.process("测试归档", source="hotkey", enabled=False, save=True, device="cpu")
        self.assertEqual([item["id"] for item in studio.snapshot()["items"]], [row["id"]])
        self.assertEqual(studio.snapshot(settings_only=True)["items"], [])
        studio.archive(row["id"])
        self.assertEqual(studio.snapshot()["items"], [])
        saved = [json.loads(p.read_text("utf-8")) for p in self.trash.rglob("*.json")]
        self.assertTrue(any(isinstance(item, dict) and item["id"] == row["id"] for item in saved))
        with self.assertRaises(ValueError):
            studio.archive(row["id"])


class SpeechAndHotkeyTests(IsolatedCase):
    def test_speech_availability_requires_ffmpeg_and_whisper_in_selected_python(self):
        speech = self.module("speech")
        completed = subprocess.CompletedProcess([], 0)
        with patch.object(speech.shutil, "which", return_value=None), patch.object(
            speech.subprocess, "run"
        ) as probe:
            self.assertFalse(speech.available())
            probe.assert_not_called()
        with patch.object(speech.shutil, "which", return_value="mock-ffmpeg"), patch.object(
            speech.subprocess, "run", return_value=completed
        ) as probe:
            self.assertTrue(speech.available())
            self.assertEqual(probe.call_args.args[0][0], sys.executable)
            other_python = str(self.root / "other-python")
            os.environ["TIANSHU_SPEECH_PYTHON"] = other_python
            self.assertTrue(speech.available())
            self.assertEqual(probe.call_args.args[0][0], other_python)
            self.assertIn("from faster_whisper import WhisperModel", probe.call_args.args[0][-1])
            self.assertEqual(probe.call_args.kwargs["env"]["HF_HUB_OFFLINE"], "1")
            probe.return_value = subprocess.CompletedProcess([], 1)
            self.assertFalse(speech.available())
            probe.side_effect = OSError
            self.assertFalse(speech.available())

    def test_speech_rejects_invalid_audio_without_loading_a_model(self):
        speech = self.module("speech")
        with patch.object(speech.shutil, "which", return_value="mock-ffmpeg"), patch.object(
            speech.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"")
        ):
            with self.assertLogs("speech", level="WARNING") as logs, self.assertRaises(speech.InvalidAudio):
                speech.transcribe(b"not audio")
            self.assertIn("empty_pcm", logs.output[0])

    def test_speech_retries_cuda_failure_on_offline_cpu_worker(self):
        speech = self.module("speech")
        pcm = b"\0" * 16000
        cuda = Mock(stdin=io.BytesIO(), stdout=io.BytesIO())
        cpu = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(b'{"text":"result","device":"cpu"}\n'))
        with (
            patch.object(speech.shutil, "which", side_effect=lambda name: "mock-" + name),
            patch.object(speech.subprocess, "check_output", return_value=b"4096\n"),
            patch.object(speech.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, pcm)),
            patch.object(speech.subprocess, "Popen", side_effect=[cuda, cpu]) as spawn,
            self.assertLogs("speech", "WARNING"),
        ):
            try:
                self.assertEqual(speech.transcribe(b"mock audio", with_device=True), ("result", "cpu"))
                devices = [call.args[0][-1] for call in spawn.call_args_list]
                self.assertEqual(devices, ["cuda", "cpu"])
                for call in spawn.call_args_list:
                    self.assertEqual(call.kwargs["env"]["HF_HUB_OFFLINE"], "1")
                self.assertEqual(spawn.call_args.kwargs["env"]["CUDA_VISIBLE_DEVICES"], "-1")
                self.assertEqual(cpu.stdin.getvalue(), b"\x80\x3e\0\0" + pcm)
            finally:
                speech.close_worker()

    def test_hotkey_is_inactive_without_windows(self):
        with patch.object(sys, "platform", "linux"):
            hotkey = self.module("hotkey")
            helper = hotkey.Helper("test-only-hub-token", lambda: {"hotkey_enabled": True})
            helper.start()
            try:
                self.assertEqual(helper.status, "disabled")
            finally:
                helper.close()

    def test_hotkey_uses_hub_protocol_on_explicit_loopback_port(self):
        hotkey = self.module("hotkey")
        route = "/api/transcribe?polish=1&source=hotkey&save=1"
        _, requests = self.mock_http({route: (200, {"text": "转写结果", "degraded": False})})
        helper = hotkey.Helper("test-only-hub-token", lambda: {}, port=self.allowed_address[1])
        data = hotkey.wav(b"\0\0" * 4800)
        with wave.open(io.BytesIO(data), "rb") as audio:
            self.assertEqual(
                (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()), (1, 2, 16000)
            )
        row = helper.request(route.removeprefix("/api/"), data, "audio/wav")
        self.assertEqual(row["text"], "转写结果")
        self.assertEqual(requests[0][0], route)
        self.assertEqual(requests[0][1]["X-Hub-Token"], "test-only-hub-token")
        self.assertEqual(requests[0][1].get_content_type(), "audio/wav")
        self.assertEqual(requests[0][2], data)
