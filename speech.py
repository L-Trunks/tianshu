import atexit
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
from pathlib import Path

MAX_BYTES = 15 * 1024 * 1024
MAX_SECONDS = 120
MIMES = {"audio/webm", "audio/mp4", "audio/ogg", "audio/wav", "application/octet-stream"}
PROMPT = "请使用简体中文和中文标点，保留原文中的英文术语。"
SAMPLE_RATE = 16000
MAX_PCM = MAX_SECONDS * SAMPLE_RATE * 4
MIN_FREE_MIB = 2048
IDLE_SECONDS = 600
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOG = logging.getLogger(__name__)
LOCK = threading.Lock()
_worker = None
_device = None
_idle_timer = None


class InvalidAudio(ValueError):
    def __init__(self, message, reason="no_speech"):
        super().__init__(message)
        self.reason = reason


def _python():
    return os.getenv("TIANSHU_SPEECH_PYTHON") or sys.executable


def available():
    """Check the worker's Python environment and FFmpeg without loading a model."""
    if not shutil.which("ffmpeg"):
        return False
    try:
        result = subprocess.run(
            [
                _python(),
                "-I",
                "-B",
                "-c",
                "from faster_whisper import WhisperModel; from faster_whisper.vad import get_vad_model",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            env=dict(os.environ, **_offline_env()),
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _boxes(data, start, end):
    while start < end:
        if end - start < 8:
            raise ValueError
        size, kind = struct.unpack_from(">I4s", data, start)
        header = 8
        if size == 1:
            if end - start < 16:
                raise ValueError
            size = struct.unpack_from(">Q", data, start + 8)[0]
            header = 16
        elif size == 0:
            size = end - start
        if size < header or size > end - start:
            raise ValueError
        yield kind, start, start + header, start + size
        start += size


def _streamable_mp4(data):
    # A pipe cannot rewind to mdat after reading moov. Relocate only ordinary, nonfragmented MP4.
    if data[4:8] != b"ftyp":
        return data
    try:
        media = movie = None
        for kind, start, body, end in _boxes(data, 0, len(data)):
            if kind == b"moof":
                return data
            if kind == b"mdat":
                if media is not None:
                    return data
                media = start, body, end
            elif kind == b"moov":
                if not media or movie or data[start : start + 4] == bytes(4):
                    return data
                movie = start, body, end
        if not movie:
            return data
        offset, body, end = movie
        moov = bytearray(data[offset:end])

        def relocate(first, last, depth=0):
            for kind, _, pos, stop in _boxes(moov, first, last):
                if depth < 4 and kind == (b"trak", b"mdia", b"minf", b"stbl")[depth]:
                    relocate(pos, stop, depth + 1)
                elif depth == 4 and kind in (b"stco", b"co64"):
                    width, fmt = (4, ">I") if kind == b"stco" else (8, ">Q")
                    if (
                        stop - pos < 8
                        or struct.unpack_from(">I", moov, pos + 4)[0] * width != stop - pos - 8
                    ):
                        raise ValueError
                    for i in range(pos + 8, stop, width):
                        address = struct.unpack_from(fmt, moov, i)[0]
                        if not media[1] <= address < media[2]:
                            raise ValueError
                        struct.pack_into(fmt, moov, i, address + len(moov))

        relocate(body - offset, len(moov))
        return b"".join((data[: media[0]], moov, data[media[0] : offset], data[end:]))
    except (ValueError, struct.error):
        return data


def _decode_reason(stderr):
    # FFmpeg sometimes includes container metadata in diagnostics. Never log arbitrary stderr.
    detail = stderr.lower()
    for marker, reason in (
        (b"partial file", "partial_file"),
        (b"moov atom not found", "missing_moov"),
        (b"matches no streams", "no_audio_stream"),
        (b"invalid data", "invalid_data"),
        (b"not on whitelist", "unsupported_format"),
        (b"error while decoding", "decode_error"),
    ):
        if marker in detail:
            return reason
    return "invalid_data"


def decode(data, *, stats=None):
    if not data or len(data) > MAX_BYTES:
        raise InvalidAudio("录音为空或超过 15 MiB，请分段录制", "oversize" if data else "empty_upload")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("主机缺少 FFmpeg")
    # Limit the demuxers, nested inputs and output size for untrusted audio.
    cmd = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "pipe",
        "-format_whitelist",
        "wav,ogg,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2",
        "-threads",
        "1",
        "-fflags",
        "+genpts+igndts",
        "-i",
        "pipe:0",
        "-map",
        "0:a:0",
        # Browser media clocks can jump when capture resumes. Bound samples, not timestamps.
        "-af",
        f"aresample={SAMPLE_RATE},asetpts=N/SR/TB,atrim=end_sample={MAX_SECONDS * SAMPLE_RATE + 1}",
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "1",
        "-f",
        "f32le",
        "pipe:1",
    ]
    result = subprocess.run(
        cmd,
        input=_streamable_mp4(data),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=25,
        creationflags=CREATE_NO_WINDOW,
    )
    size = len(result.stdout)
    if stats is not None:
        stats["pcm_bytes"] = size
    reason = _decode_reason(result.stderr) if result.stderr else None
    if result.returncode or not size or size % 4 or reason == "partial_file":
        reason = reason or ("empty_pcm" if not size else "decode_error")
        LOG.warning("FFmpeg audio: %s rc=%s input=%d pcm=%d", reason, result.returncode, len(data), size)
        raise InvalidAudio("录音数据无法解码，请重试转写", reason)
    if size < SAMPLE_RATE * 4 * 150 // 1000:
        raise InvalidAudio("有效录音不足 0.15 秒，请检查麦克风", "too_short")
    if size > MAX_PCM:
        raise InvalidAudio("录音超过 2 分钟，请分段录制", "too_long")
    return result.stdout


def to_simplified(value):
    value = re.sub(r"(?<=[\u3400-\u9fff]),\s*", "，", value)
    if not value or sys.platform != "win32":
        return value
    import ctypes

    buf = ctypes.create_unicode_buffer(len(value) * 2 + 1)
    if ctypes.windll.kernel32.LCMapStringW(0x0804, 0x02000000, value, -1, buf, len(buf)):
        return buf.value
    return value


def _model_dir():
    def complete(folder):
        return all((folder / name).is_file() for name in ("model.bin", "tokenizer.json", "config.json"))

    configured = os.getenv("TIANSHU_SPEECH_MODEL")
    if configured:
        folder = Path(configured).expanduser()
        if complete(folder):
            return folder
        raise RuntimeError("TIANSHU_SPEECH_MODEL 未指向完整的本地模型目录")
    from huggingface_hub.constants import HF_HUB_CACHE

    snapshots = Path(HF_HUB_CACHE) / "models--Systran--faster-whisper-small" / "snapshots"
    if snapshots.is_dir():
        for folder in sorted(snapshots.iterdir()):
            if complete(folder):
                return folder
    raise RuntimeError("缺少本地 faster-whisper 模型，请设置 TIANSHU_SPEECH_MODEL")


def _offline_env():
    return dict(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
    )


def recognize(model, audio):
    segments, _ = model.transcribe(
        audio,
        language="zh",
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=500),
        beam_size=1,
        temperature=0,
        initial_prompt=PROMPT,
        condition_on_previous_text=False,
        repetition_penalty=1.1,
        no_speech_threshold=0.6,
    )
    text = to_simplified("".join(s.text for s in segments).strip())
    # Only collapse a sustained, identical closing phrase at the very end.
    for phrase in ("谢谢大家的关注", "感谢大家的观看", "谢谢观看"):
        parts = text.split(phrase)
        if len(parts) < 6 or not phrase.startswith(parts[-1].strip("。！!，, \n")):
            continue
        start = len(parts) - 2
        while start and not parts[start].strip("。！!，, \n"):
            start -= 1
        if len(parts) - 1 - start >= 5:
            return phrase.join(parts[: start + 1]) + phrase + "。"
    return text


def worker_main(device):
    os.environ.update(_offline_env())
    import numpy as np
    from faster_whisper import WhisperModel
    from faster_whisper.vad import get_vad_model

    model = WhisperModel(
        str(_model_dir()),
        local_files_only=True,
        device=device,
        compute_type="int8_float16" if device == "cuda" else "int8",
        num_workers=1,
    )
    while header := sys.stdin.buffer.read(4):
        if len(header) != 4:
            break
        (size,) = struct.unpack("<I", header)
        if size > MAX_PCM or size % 4:
            break
        pcm = sys.stdin.buffer.read(size)
        if len(pcm) != size:
            break
        text = ""
        if not size:
            # A zero-length frame warms VAD and lazy GPU kernels without user audio.
            get_vad_model()
            segments, _ = model.transcribe(
                np.zeros(SAMPLE_RATE, dtype=np.float32),
                language="zh",
                vad_filter=False,
                beam_size=1,
                temperature=0,
                max_new_tokens=1,
            )
            list(segments)
        else:
            audio = np.frombuffer(pcm, dtype="<f4").astype(np.float32, copy=False)
            if np.isfinite(audio).all() and np.max(np.abs(audio)) > 0.001:
                text = recognize(model, audio)
        reply = json.dumps(dict(text=text, device=device), ensure_ascii=False).encode("utf-8")
        sys.stdout.buffer.write(reply + b"\n")
        sys.stdout.buffer.flush()


def select_device():
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            free = subprocess.check_output(
                [nvidia_smi, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                stderr=subprocess.DEVNULL,
                timeout=2,
                creationflags=CREATE_NO_WINDOW,
            )
            if int(free.splitlines()[0]) >= MIN_FREE_MIB:
                return "cuda"
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    return "cpu"


def _cancel_idle():
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
        _idle_timer = None


def _kill(child):
    try:
        child.kill()
    except OSError:
        pass


def _close():
    global _worker, _device
    _cancel_idle()
    child, _worker, _device = _worker, None, None
    if child is None:
        return
    try:
        try:
            child.stdin.close()
        except OSError:
            pass
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            _kill(child)
            child.wait(timeout=5)
    finally:
        child.stdout.close()


def close_worker():
    with LOCK:
        _close()


def _expire():
    with LOCK:
        # A cancelled timer can already be waiting for the lock.
        if threading.current_thread() is _idle_timer:
            _close()


def _arm_idle():
    global _idle_timer
    _cancel_idle()
    _idle_timer = threading.Timer(IDLE_SECONDS, _expire)
    _idle_timer.daemon = True
    _idle_timer.start()


def _exchange(device, pcm):
    global _worker, _device
    if _worker is None:
        env = dict(os.environ, **_offline_env())
        if device == "cpu":
            env["CUDA_VISIBLE_DEVICES"] = "-1"
        _worker = subprocess.Popen(
            [_python(), "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), device],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        _device = device
    child = _worker
    timeout = threading.Timer(55 if device == "cuda" else 110, _kill, args=(child,))
    timeout.daemon = True
    timeout.start()
    try:
        child.stdin.write(struct.pack("<I", len(pcm)))
        child.stdin.write(pcm)
        child.stdin.flush()
        result = json.loads(child.stdout.readline(1024 * 1024))
        if (
            not isinstance(result, dict)
            or result.get("device") != device
            or not isinstance(result.get("text"), str)
        ):
            raise RuntimeError("语音进程响应无效")
        return result["text"]
    finally:
        timeout.cancel()
        # A callback already in flight must finish before the worker can be reused.
        timeout.join()


def _run(pcm):
    if _worker is not None and _worker.poll() is not None:
        _close()
    device = _device or select_device()
    for target in ("cuda", "cpu") if device == "cuda" else ("cpu",):
        try:
            text = _exchange(target, pcm)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            _close()
            if target == "cpu":
                raise RuntimeError("离线语音引擎异常，请检查本地模型和依赖") from exc
            LOG.warning("CUDA speech worker failed (%s), retrying on CPU", type(exc).__name__)
        else:
            _arm_idle()
            return text, target


def warmup():
    def load():
        try:
            with LOCK:
                if (_worker is None or _worker.poll() is not None) and available():
                    _, device = _run(b"")
                    LOG.info("Speech worker ready: %s", device)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            LOG.warning("Speech warmup failed (%s)", type(exc).__name__)

    thread = threading.Thread(target=load, name="speech-warmup", daemon=True)
    thread.start()
    return thread


def transcribe(data, *, with_device=False, stats=None):
    with LOCK:
        _cancel_idle()
        try:
            pcm = decode(data, stats=stats)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            if _worker is not None:
                _arm_idle()
            raise
        text, device = _run(pcm)
        if not text:
            raise InvalidAudio("未识别到清晰语音，请靠近麦克风重试")
        return (text, device) if with_device else text


if __name__ == "__main__":
    worker_main(sys.argv[1] if len(sys.argv) > 1 else "cpu")
else:
    atexit.register(close_worker)
