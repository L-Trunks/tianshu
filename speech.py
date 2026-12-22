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
    pass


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


def decode(data):
    if not data or len(data) > MAX_BYTES:
        raise InvalidAudio("录音为空或超过 15 MiB，请分段录制")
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
        "-i",
        "pipe:0",
        "-map",
        "0:a:0",
        "-t",
        str(MAX_SECONDS + 1),
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "1",
        "-f",
        "f32le",
        "-fs",
        str(MAX_PCM + SAMPLE_RATE * 4),
        "pipe:1",
    ]
    result = subprocess.run(
        cmd,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=25,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode or len(result.stdout) < SAMPLE_RATE or len(result.stdout) % 4:
        raise InvalidAudio("音频无效或太短，请重新录音")
    if len(result.stdout) > MAX_PCM:
        raise InvalidAudio("录音超过 2 分钟，请分段录制")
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
                segments, _ = model.transcribe(
                    audio,
                    language="zh",
                    vad_filter=True,
                    beam_size=1,
                    temperature=0,
                    initial_prompt=PROMPT,
                )
                text = to_simplified("".join(segment.text for segment in segments).strip())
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


def transcribe(data, *, with_device=False):
    with LOCK:
        _cancel_idle()
        try:
            pcm = decode(data)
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
