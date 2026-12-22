import io
import json
import struct
import subprocess
import wave
from unittest.mock import Mock, patch

import polish
import speech
from sandbox import Sandbox
from test_server import ServerCase


def wav(frames):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(b"\x12\x10" * frames)
    return buf.getvalue()


def tone(seconds, *args):
    return subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={seconds}:sample_rate=48000",
            *args,
            "pipe:1",
        ],
        timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class Recording(Sandbox):
    def test_webm_midstream_timestamp_jump(self):
        raw = tone(4, "-c:a", "libopus", "-cluster_time_limit", "180", "-f", "webm")
        tag = bytes.fromhex("1f43b675")
        header, *parts = raw.split(tag)
        self.assertGreater(len(parts), 2)
        chunks = [header]
        for i, part in enumerate(parts):
            # Keep the Opus packets intact, shifting every cluster after the first by three minutes.
            width = 9 - part[0].bit_length()
            self.assertEqual(part[width], 0xE7)
            n = part[width + 1] & 127
            end = width + 2 + n
            pts = int.from_bytes(part[width + 2 : end], "big") + (180000 if i else 0)
            size = (int.from_bytes(part[:width], "big") + 3 - n).to_bytes(width, "big")
            chunks.append(tag + size + b"\xe7\x83" + pts.to_bytes(3, "big") + part[end:])
        self.assertEqual(len(speech.decode(b"".join(chunks))), 4 * 64000)

    def test_webm_large_start_time(self):
        raw = tone(3, "-c:a", "libopus", "-output_ts_offset", "180", "-f", "webm")
        self.assertEqual(len(speech.decode(raw)), 3 * 64000)

    def test_mp4_tail_moov_in_memory(self):
        # A single audio chunk can be remuxed to a non-seekable pipe without a disk fixture.
        raw = tone(12, "-c:a", "aac", "-b:a", "96k", "-movflags", "+frag_keyframe", "-f", "mp4")
        start, media = raw.index(b"moov") - 4, raw.index(b"mdat") - 4
        self.assertGreater(media, start)
        moov = bytearray(raw[start:media])
        table = moov.index(b"stco")
        self.assertEqual(struct.unpack_from(">II", moov, table + 8), (1, media + 8))
        struct.pack_into(">I", moov, table + 12, start + 8)
        end = media + struct.unpack_from(">I", raw, media)[0]
        late = raw[:start] + raw[media:end] + moov
        self.assertGreater(late.index(b"moov") - late.index(b"mdat"), 64000)
        self.assertAlmostEqual(len(speech.decode(late)) / 64000, 12, delta=0.1)
        self.assertEqual(speech._streamable_mp4(late), raw[:end])

    def test_mp4_invalid_and_fragmented_boxes_are_not_rewritten(self):
        def box(kind, payload=b""):
            return struct.pack(">I4s", 8 + len(payload), kind) + payload

        prefix = box(b"ftyp") + box(b"mdat", b"01234567")
        for suffix in (
            b"bad",
            box(b"moof") + box(b"moov"),
            box(b"mdat") + box(b"moov"),
            box(b"moov", b"bad"),
            box(b"moov") * 2,
        ):
            self.assertEqual(speech._streamable_mp4(prefix + suffix), prefix + suffix)
        for offset in (16, 99):
            table = box(b"co64", struct.pack(">IIQ", 0, 1, offset))
            for kind in (b"stbl", b"minf", b"mdia", b"trak", b"moov"):
                table = box(kind, table)
            result = speech._streamable_mp4(prefix + table)
            if offset == 16:
                self.assertEqual(
                    struct.unpack_from(">Q", result, result.index(b"co64") + 12)[0], 16 + len(table)
                )
            else:
                self.assertEqual(result, prefix + table)

    def test_wav_sample_bounds_and_streaming_header(self):
        raw = tone(1, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", "-f", "wav")
        self.assertEqual(raw[4:8], b"\xff" * 4)
        self.assertEqual(len(speech.decode(raw)), 64000)
        for frames, reason in ((2399, "too_short"), (120 * 16000 + 1, "too_long")):
            with self.assertRaises(speech.InvalidAudio) as err:
                speech.decode(wav(frames))
            self.assertEqual(err.exception.reason, reason)
        for frames in (2400, 3040, 120 * 16000):
            stats = {}
            self.assertEqual(len(speech.decode(wav(frames), stats=stats)), frames * 4)
            self.assertEqual(stats["pcm_bytes"], frames * 4)

    def test_decode_reasons_are_allowlisted_and_stderr_is_private(self):
        for detail, reason in (
            (b"moov atom not found", "missing_moov"),
            (b"Partial file", "partial_file"),
            (b"matches no streams", "no_audio_stream"),
            (b"not on whitelist", "unsupported_format"),
            (b"error while decoding", "decode_error"),
            (b"unknown", "invalid_data"),
        ):
            rc = 0 if reason == "partial_file" else 1
            result = subprocess.CompletedProcess([], rc, bytes(16000), b"untrusted-metadata " + detail)
            with self.subTest(reason=reason), patch(
                "speech.subprocess.run", return_value=result
            ) as run, self.assertLogs("speech", level="WARNING") as logs, self.assertRaises(
                speech.InvalidAudio
            ) as err:
                speech.decode(b"audio")
            self.assertEqual(err.exception.reason, reason)
            self.assertIn(reason, str(logs.output))
            self.assertNotIn("untrusted-metadata", str(logs.output))
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "pipe")
            self.assertNotIn("-t", args)

    def test_whisper_options_and_only_sustained_closing_repetitions(self):
        model = Mock()
        for phrase in ("谢谢大家的关注", "感谢大家的观看", "谢谢观看"):
            repeated = (phrase + "，") * 8
            model.transcribe.return_value = ([Mock(text="正文。"), Mock(text=repeated + phrase[:2])], None)
            self.assertEqual(speech.recognize(model, b"fixture"), "正文。" + phrase + "。")
            for original in (repeated + "下面继续。", (phrase + "。") * 4, "这是强调。" * 6):
                model.transcribe.return_value = ([Mock(text=original)], None)
                self.assertEqual(speech.recognize(model, b"fixture"), original)
        args = model.transcribe.call_args.kwargs
        self.assertIs(args["condition_on_previous_text"], False)
        self.assertEqual(args["repetition_penalty"], 1.1)
        self.assertEqual(args["no_speech_threshold"], 0.6)
        self.assertTrue(args["vad_filter"])
        self.assertEqual(args["vad_parameters"], {"min_silence_duration_ms": 500})

    def test_browser_encoder_backup_and_retry(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        subprocess.run(["node", "tests/voice_capture.cjs"], cwd=root, timeout=12, check=True)
        html = (root / "web/index.html").read_text("utf8")
        for target in ("reply", "prompt", "studioText"):
            self.assertIn(f'id="{target}Retry"', html)


class Transcription(ServerCase):
    def setUp(self):
        super().setUp()
        self.login()
        self.app.speech_ready = True
        self.studio = self.app.studio
        self.studio.configs = {"ollama": dict(model="fixture")}
        self.studio.settings["provider"] = "ollama"
        self.complete = self.enterContext(patch.object(polish, "complete", return_value="整理完成。"))

    def request(self, query="", sample=None, mime="audio/wav"):
        status, _, data = self.call(
            "transcribe" + query, wav(16000) if sample is None else sample, **{"Content-Type": mime}
        )
        return status, data

    def audit(self):
        return json.loads((self.data / "audit.jsonl").read_bytes().splitlines()[-1])

    def test_host_default_explicit_override_and_legacy_response(self):
        for default, query, enabled in (
            (True, "", True),
            (True, "?source=web", True),
            (True, "?polish=0", False),
            (False, "?source=web", False),
            (False, "?polish=1", True),
            (True, "?source=studio", False),
            (False, "?source=studio&polish=1", True),
        ):
            with self.subTest(default=default, query=query), patch.object(
                speech, "_run", return_value=("口述内容", "cpu")
            ), patch.dict(self.studio.settings, auto_polish=default):
                self.complete.reset_mock()
                status, data = self.request(query)
                self.assertEqual(status, 200)
                self.assertEqual(self.complete.call_count, int(enabled))
                self.assertEqual(data["text"], "整理完成。" if enabled else "口述内容")
                if query:
                    self.assertEqual(data["raw"], "口述内容")
                    self.assertEqual(data["provider"], "ollama" if enabled else None)
                else:
                    self.assertEqual(set(data), {"text"})
                audit = self.audit()
                self.assertEqual(audit["reason"], "ok")
                self.assertEqual(audit["pcm_bytes"], 64000)
                self.assertNotIn("口述内容", str(audit))
                self.assertNotIn("整理完成", str(audit))

    def test_rejected_audio_audit_does_not_include_recording_or_untrusted_mime(self):
        for sample, mime, code, reason, pcm in (
            (b"", "audio/wav", 400, "empty_upload", 0),
            (b"x", "audio/untrusted-metadata", 415, "unsupported_mime", 0),
            (wav(1200), "audio/wav", 422, "too_short", 4800),
            (wav(16000), "audio/wav", 422, "no_speech", 64000),
        ):
            with self.subTest(reason=reason), patch.object(speech, "_run", return_value=("", "cpu")):
                self.assertEqual(self.request("?source=web", sample, mime)[0], code)
                row = self.audit()
                self.assertEqual((row["status"], row["pcm_bytes"], row["reason"]), (code, pcm, reason))
                self.assertEqual(row["mime"], "unsupported" if code == 415 else mime)
                self.assertEqual(row["audio_bytes"], len(sample) if code == 422 else 0)
        with self.assertLogs("speech", level="WARNING"):
            self.assertEqual(self.request(sample=b"untrusted-metadata")[0], 422)
        self.assertEqual(self.audit()["reason"], "invalid_data")
        self.assertNotIn("untrusted-metadata", (self.data / "audit.jsonl").read_text("utf8"))
        self.complete.assert_not_called()

    def test_decode_timeout_and_worker_error_have_distinct_safe_diagnostics(self):
        with patch.object(speech, "decode", side_effect=subprocess.TimeoutExpired("fixture", 25)):
            self.assertEqual(self.request()[0], 503)
        self.assertEqual(self.audit()["reason"], "decode_timeout")
        with patch.object(speech, "_run", side_effect=RuntimeError("untrusted-worker-detail")):
            status, result = self.request()
        self.assertEqual(status, 503)
        row = self.audit()
        self.assertEqual((row["reason"], row["pcm_bytes"]), ("asr_error", 64000))
        self.assertNotIn("untrusted-worker-detail", str((result, row)))
        self.complete.assert_not_called()

    def test_invalid_flags_and_busy_server_never_start_inference(self):
        with patch.object(speech, "transcribe") as transcribe:
            for query in ("?polish=", "?polish=yes", "?polish=1&polish=0"):
                self.assertEqual(self.request(query, b"x")[0], 400)
            with self.app.voice_slots, self.app.voice_slots:
                self.assertEqual(self.request(sample=b"x")[0], 429)
            self.assertEqual(self.audit()["reason"], "busy")
            self.app.speech_ready = False
            self.assertEqual(self.request(sample=b"x")[0], 503)
            self.assertEqual(self.audit()["reason"], "unavailable")
            transcribe.assert_not_called()
        self.complete.assert_not_called()

    def test_polish_degradation_and_sensitive_text_rejection(self):
        self.complete.side_effect = TimeoutError
        with patch.object(speech, "_run", return_value=("口述内容", "cpu")):
            status, result = self.request("?polish=1")
        self.assertEqual((status, result["degraded"], result["text"]), (200, True, "口述内容"))
        self.assertEqual(self.audit()["reason"], "polish_degraded")
        with patch.object(speech, "_run", return_value=("password=fixture", "cpu")):
            self.assertEqual(self.request("?polish=1")[0], 400)
        self.assertEqual(self.audit()["reason"], "text_rejected")
        self.assertEqual(self.complete.call_count, 1)

    def test_general_vocabulary_and_style_rules(self):
        for style in ("structured", "light", "intent"):
            self.studio.process("口述素材", style=style)
            prompt = self.complete.call_args.args[2][0]["content"]
            for term in ("不回答", "不执行", "卡壳", "全量", "提示词", "会话", "Blender", "Three.js", "Whisper"):
                self.assertIn(term, prompt)
            if style == "structured":
                self.assertIn("编号", prompt)
        self.assertFalse(self.studio.settings["auto_polish"])
        self.assertIn("Playwright", self.studio.settings["hotwords"])
        self.studio.update({"hotwords": []})
        self.assertEqual(polish.Studio(self.data, self.trash).settings["hotwords"], [])
