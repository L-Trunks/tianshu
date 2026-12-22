import ctypes as ct
import http.client
import io
import json
import logging
import os
import queue
import sys
import threading
import time
import wave
from contextlib import contextmanager
from ctypes import wintypes as wt

PTR = ct.c_void_p


class GuiInfo(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("flags", wt.DWORD),
        ("active", PTR),
        ("focus", PTR),
        ("other", PTR * 4),
        ("caret", wt.RECT),
    ]


class Keyboard(ct.Structure):
    _fields_ = [
        ("vk", wt.WORD),
        ("scan", wt.WORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("extra", PTR),
    ]


class Payload(ct.Union):
    _fields_ = [("key", Keyboard), ("padding", ct.c_byte * (32 if ct.sizeof(PTR) == 8 else 24))]


class Input(ct.Structure):
    _fields_ = [("type", wt.DWORD), ("payload", Payload)]


class _Desktop:
    def __init__(self):
        import pywintypes
        import win32clipboard
        import winsound

        self.clip = win32clipboard
        self.clipboard_error = pywintypes.error
        self.beep = winsound.MessageBeep
        self.user = user = ct.WinDLL("user32", use_last_error=True)
        self.kernel = kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.hook_proc = ct.WINFUNCTYPE(ct.c_ssize_t, ct.c_int, wt.WPARAM, wt.LPARAM)
        user.SetWindowsHookExW.argtypes = [ct.c_int, self.hook_proc, PTR, wt.DWORD]
        user.SetWindowsHookExW.restype = PTR
        user.CallNextHookEx.argtypes = [PTR, ct.c_int, wt.WPARAM, wt.LPARAM]
        user.CallNextHookEx.restype = ct.c_ssize_t
        user.UnhookWindowsHookEx.argtypes = [PTR]
        user.GetGUIThreadInfo.argtypes = [wt.DWORD, ct.POINTER(GuiInfo)]
        user.GetForegroundWindow.restype = PTR
        user.GetClipboardOwner.restype = PTR
        user.GetWindowThreadProcessId.argtypes = [PTR, ct.POINTER(wt.DWORD)]
        user.GetAsyncKeyState.argtypes = [ct.c_int]
        user.GetAsyncKeyState.restype = ct.c_short
        user.SendInput.argtypes = [wt.UINT, ct.POINTER(Input), ct.c_int]
        user.SendInput.restype = wt.UINT
        user.PeekMessageW.argtypes = [ct.POINTER(wt.MSG), PTR, wt.UINT, wt.UINT, wt.UINT]
        user.DispatchMessageW.argtypes = [ct.POINTER(wt.MSG)]
        user.DispatchMessageW.restype = ct.c_ssize_t
        user.CreateWindowExW.argtypes = [
            wt.DWORD,
            wt.LPCWSTR,
            wt.LPCWSTR,
            wt.DWORD,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            PTR,
            PTR,
            PTR,
            PTR,
        ]
        user.CreateWindowExW.restype = PTR
        user.DestroyWindow.argtypes = [PTR]
        user.SetClipboardData.argtypes = [wt.UINT, PTR]
        user.SetClipboardData.restype = PTR
        kernel.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        kernel.GetModuleHandleW.restype = PTR
        kernel.GlobalFree.argtypes = [PTR]
        kernel.GlobalFree.restype = PTR
        self.duplicate = ct.WinDLL("ole32").OleDuplicateData
        self.duplicate.argtypes = [PTR, wt.UINT, wt.UINT]
        self.duplicate.restype = PTR

    @contextmanager
    def opened_clipboard(self, *, writing=False):
        owner = None
        if writing:
            # EmptyClipboard needs a real owner before SetClipboardData can succeed.
            owner = self.user.CreateWindowExW(
                0,
                "STATIC",
                "",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                self.kernel.GetModuleHandleW(None),
                None,
            )
            if not owner:
                raise ct.WinError(ct.get_last_error())
        try:
            for attempt in range(5):
                try:
                    self.clip.OpenClipboard(owner or 0)
                    break
                except self.clipboard_error:
                    if attempt == 4:
                        raise
                    time.sleep(0.04)
            try:
                yield
            finally:
                self.clip.CloseClipboard()
        finally:
            if owner:
                self.user.DestroyWindow(owner)

    def focus(self):
        info = GuiInfo(ct.sizeof(GuiInfo))
        if (
            self.user.GetGUIThreadInfo(0, ct.byref(info))
            and info.focus
            and info.active == self.user.GetForegroundWindow()
        ):
            return info.active, info.focus, info.caret.left, info.caret.top
        return None

    def shortcut(self, letter):
        if any(self.user.GetAsyncKeyState(key) & 0x8000 for key in (16, 17, 18, 91, 92)):
            raise RuntimeError("请先松开修饰键")
        vk = ord(letter)
        events = (Input * 4)(
            *[
                Input(1, Payload(Keyboard(code, 0, flags)))
                for code, flags in ((17, 0), (vk, 0), (vk, 2), (17, 2))
            ]
        )
        if self.user.SendInput(4, events, ct.sizeof(Input)) != 4:
            raise RuntimeError("当前窗口不允许输入快捷键")

    def snapshot(self):
        saved = []
        try:
            fmt = 0
            while fmt := self.clip.EnumClipboardFormats(fmt):
                # CF_DIB can regenerate CF_BITMAP. The other GDI handles are not HGLOBALs.
                if fmt == 2 and self.clip.IsClipboardFormatAvailable(8):
                    continue
                if fmt not in (1, 7, 8, 13, 15, 16, 17) and fmt < 0xC000:
                    raise RuntimeError("剪贴板有不能安全备份的格式")
                handle = self.duplicate(self.clip.GetClipboardDataHandle(fmt), fmt, 2)
                if not handle:
                    raise RuntimeError("剪贴板无法备份")
                saved.append((fmt, handle))
            return saved
        except Exception:
            self.release(saved)
            raise

    def release(self, saved):
        for _, handle in saved:
            self.kernel.GlobalFree(handle)

    def restore(self, saved, sequence):
        try:
            with self.opened_clipboard(writing=True):
                if self.clip.GetClipboardSequenceNumber() != sequence:
                    return
                self.clip.EmptyClipboard()
                for fmt, handle in saved.copy():
                    if not self.user.SetClipboardData(fmt, handle):
                        raise RuntimeError("剪贴板还原失败")
                    saved.pop(0)
        finally:
            self.release(saved)

    def paste(self, text, dest):
        saved, sequence = [], None
        try:
            with self.opened_clipboard(writing=True):
                if not dest or self.focus() != dest:
                    return
                saved = self.snapshot()
                self.clip.EmptyClipboard()
                try:
                    self.clip.SetClipboardText(text, 13)
                finally:
                    sequence = self.clip.GetClipboardSequenceNumber()
            if self.focus() == dest and self.clip.GetClipboardSequenceNumber() == sequence:
                self.shortcut("V")
                time.sleep(0.3)
        finally:
            if sequence is None:
                self.release(saved)
            else:
                self.restore(saved, sequence)

    def window_pid(self, hwnd):
        pid = wt.DWORD()
        if hwnd and self.user.GetWindowThreadProcessId(hwnd, ct.byref(pid)):
            return pid.value
        return None

    def selection(self, dest):
        if not dest or self.focus() != dest:
            return None
        saved, sequence = [], None
        try:
            with self.opened_clipboard():
                saved = self.snapshot()
                before = self.clip.GetClipboardSequenceNumber()
            if self.focus() != dest or self.clip.GetClipboardSequenceNumber() != before:
                return None
            self.shortcut("C")
            for _ in range(30):
                time.sleep(0.015)
                if self.clip.GetClipboardSequenceNumber() == before:
                    continue
                with self.opened_clipboard():
                    owner = self.window_pid(self.user.GetClipboardOwner())
                    if owner and owner in (self.window_pid(dest[0]), self.window_pid(dest[1])):
                        sequence = self.clip.GetClipboardSequenceNumber()
                        if self.focus() == dest and self.clip.IsClipboardFormatAvailable(13):
                            return self.clip.GetClipboardData(13)
                return None
        finally:
            if sequence is None:
                self.release(saved)
            else:
                self.restore(saved, sequence)


def wav(pcm):
    if len(pcm) < 9600:
        return None
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(pcm)
    return buf.getvalue()


def record(done, cancelled, beep=None):
    import pyaudio

    audio = pyaudio.PyAudio()
    pcm = bytearray()
    try:
        stream = audio.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=16000,
            input=True,
            frames_per_buffer=320,
        )
        try:
            if beep:
                beep(-1)
            while not done.is_set() and not cancelled.is_set() and len(pcm) < 3840000:
                pcm.extend(stream.read(320, exception_on_overflow=False))
        finally:
            stream.close()
    finally:
        audio.terminate()
    while not cancelled.is_set() and not done.wait(0.05):
        pass
    return None if cancelled.is_set() else wav(pcm)


def physical_mouse4(data, flags):
    return data >> 16 == 1 and not flags & 3


class Keys:
    def __init__(self, hold, tap):
        self.hold, self.tap = hold, tap
        self.down = False
        self.tapped = None

    def feed(self, key, pressed):
        if key != self.tap and pressed:
            self.tapped = None
        if key == self.hold:
            if self.down != pressed:
                self.down = pressed
                return "start" if pressed else "stop"
        elif key == self.tap and not self.down:
            if pressed:
                if self.tapped is None:
                    self.tapped = time.monotonic()
            else:
                when, self.tapped = self.tapped, None
                if when is not None and time.monotonic() - when < 0.45:
                    return "select"


class Helper:
    def __init__(self, token, settings, *, port=None):
        self.token = token
        self.settings = settings
        self.port = port if port is not None else os.getenv("TIANSHU_PORT")
        self.changed = threading.Event()
        self.closed = threading.Event()
        self.status = "disabled"
        self.busy = threading.Lock()
        self.thread = threading.Thread(target=self.run, daemon=True, name="语修快捷键")

    def start(self):
        if sys.platform == "win32" and not self.closed.is_set() and self.thread.ident is None:
            self.thread.start()

    def close(self):
        self.closed.set()
        self.changed.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=2)

    def desired(self):
        if sys.platform != "win32" or not self.settings().get("hotkey_enabled", False):
            return "disabled"
        return "active" if self.port else "error"

    def request(self, path, data, mime):
        if self.port is None or not 1 <= int(self.port) <= 65535:
            raise RuntimeError("语修服务端口未配置")
        conn = http.client.HTTPConnection("127.0.0.1", int(self.port), timeout=300)
        try:
            conn.request("POST", "/api/" + path, data, {"Content-Type": mime, "X-Hub-Token": self.token})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError("语修服务未就绪")
            limit = 1024 * 1024
            payload = response.read(limit + 1)
            if len(payload) > limit:
                raise RuntimeError("语修响应过大")
            row = json.loads(payload)
            if not isinstance(row, dict):
                raise RuntimeError("语修响应无效")
            return row
        finally:
            conn.close()

    def work(self, desktop, mode, dest, done, cancelled):
        try:
            if mode == "start":
                data = record(done, cancelled, desktop.beep if self.settings()["beep"] else None)
                if not data or cancelled.is_set():
                    return
                row = self.request("transcribe?polish=1&source=hotkey&save=1", data, "audio/wav")
            else:
                time.sleep(0.06)
                text = desktop.selection(dest)
                if not text or not text.strip() or cancelled.is_set():
                    return
                row = self.request(
                    "polish",
                    json.dumps(dict(text=text, source="hotkey", save=True), ensure_ascii=False).encode(
                        "utf-8"
                    ),
                    "application/json",
                )
                if not cancelled.is_set() and not row.get("degraded") and desktop.selection(dest) != text:
                    return
            if (
                not cancelled.is_set()
                and not self.closed.is_set()
                and self.desired() == "active"
                and dest
                and row.get("text")
                and not row.get("degraded")
                and desktop.focus() == dest
            ):
                desktop.paste(row["text"], dest)
        except Exception:
            logging.warning("语修快捷键操作未完成，请检查麦克风、焦点或剪贴板")
        finally:
            self.busy.release()

    def run(self):
        desktop = None
        while not self.closed.is_set():
            self.changed.clear()
            try:
                state = self.desired()
                if state == "active":
                    if desktop is None:
                        desktop = _Desktop()
                    self.hooks(desktop, self.settings())
                    continue
                self.status = state
            except Exception:
                if self.status != "error":
                    logging.warning("语修快捷键不可用，稍后重试")
                self.status = "error"
            self.changed.wait(None if self.status == "disabled" else 3)

    def hooks(self, desktop, opts):
        user = desktop.user
        keys = Keys(opts["hotkey"], opts["selection_hotkey"])
        events = queue.SimpleQueue()
        cancelled = threading.Event()
        done = None
        handles = []

        def event(key, pressed):
            action = keys.feed(key, pressed)
            if action:
                events.put(action)
            return key == keys.hold or (key == "F9" and key == keys.tap)

        @desktop.hook_proc
        def mouse(code, msg, address):
            if code == 0 and msg in (523, 524):
                data, flags = (ct.c_uint * 2).from_address(address + 8)
                if physical_mouse4(data, flags) and event("Mouse4", msg == 523):
                    return 1
            return user.CallNextHookEx(None, code, msg, address)

        @desktop.hook_proc
        def keyboard(code, msg, address):
            if (
                code == 0
                and msg in (256, 257, 260, 261)
                and not ct.c_uint.from_address(address + 8).value & 16
            ):
                key = {165: "RightAlt", 120: "F9"}.get(ct.c_uint.from_address(address).value, "other")
                if event(key, msg in (256, 260)):
                    return 1
            return user.CallNextHookEx(None, code, msg, address)

        try:
            for kind, callback in ((13, keyboard), (14, mouse)):
                if kind == 13 and keys.hold == "Mouse4" and keys.tap == "off":
                    continue
                if kind == 14 and keys.hold != "Mouse4":
                    continue
                handle = user.SetWindowsHookExW(kind, callback, desktop.kernel.GetModuleHandleW(None), 0)
                if not handle:
                    raise ct.WinError(ct.get_last_error())
                handles.append(handle)
            self.status = "active"
            message = wt.MSG()
            while not self.closed.is_set() and not self.changed.wait(0.01):
                while user.PeekMessageW(ct.byref(message), None, 0, 0, 1):
                    if message.message == 18:
                        return
                    user.DispatchMessageW(ct.byref(message))
                while not events.empty():
                    action = events.get()
                    if action == "stop":
                        if done is not None:
                            done.set()
                    elif self.busy.acquire(False):
                        done = threading.Event()
                        threading.Thread(
                            target=self.work,
                            args=(desktop, action, desktop.focus(), done, cancelled),
                            daemon=True,
                        ).start()
        finally:
            cancelled.set()
            for handle in handles:
                user.UnhookWindowsHookEx(handle)
