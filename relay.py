import io
import json
import os
import re
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote

import media

clipboard = None
STORAGE_ERRORS = (OSError,)
if os.name == "nt":
    try:
        import pywintypes
        import win32con
        from PIL import Image
        import win32clipboard as clipboard
    except ImportError:
        pass
    else:
        STORAGE_ERRORS += (pywintypes.error,)
MAX_FILE = 200 * 1024**2
MAX_TEXT = 500 * 1024
CHUNK = 64 * 1024


class TooLarge(ValueError):
    pass


def filename(name):
    if (
        not isinstance(name, str)
        or not name
        or len(name.encode("utf-16-le")) > 320
        or name.startswith((".", " "))
        or name.endswith((".", " "))
        or not name.isprintable()
        or re.search(r'[\\/:*?"<>|]', name)
        or Path(name).is_reserved()
    ):
        raise ValueError("文件名不合规，请重命名后上传")
    return name


def directory(path):
    for part in reversed([path, *path.parents]):
        if not part.exists():
            part.mkdir(exist_ok=True)
        if (
            part.is_symlink()
            or getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not part.is_dir()
        ):
            raise PermissionError("中转目录禁止链接")


def move_unique(src, directory_path):
    directory(directory_path)
    folder = directory_path / uuid.uuid4().hex
    folder.mkdir(mode=0o700)
    return src.rename(folder / src.name)


@contextmanager
def opened_clipboard():
    if clipboard is None:
        raise ValueError("主机不支持剪贴板")
    for attempt in range(5):
        try:
            clipboard.OpenClipboard()
            break
        except pywintypes.error:
            if attempt == 4:
                raise ValueError("电脑剪贴板正忙或桌面不可用，请稍后再试") from None
            time.sleep(0.04)
    try:
        yield
    except pywintypes.error:
        raise ValueError("电脑剪贴板暂时不可用") from None
    finally:
        clipboard.CloseClipboard()


def clipboard_status():
    if clipboard is None:
        return dict(available=False, text=False, image=False)
    try:
        return dict(
            available=True,
            text=bool(clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT)),
            image=bool(clipboard.IsClipboardFormatAvailable(win32con.CF_DIB)),
        )
    except pywintypes.error:
        return dict(available=False, text=False, image=False)


def clipboard_text(text):
    with opened_clipboard():
        clipboard.EmptyClipboard()
        clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)


def clipboard_read():
    with opened_clipboard():
        if clipboard.IsClipboardFormatAvailable(win32con.CF_DIB):
            raw = clipboard.GetClipboardData(win32con.CF_DIB)
        elif clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            value = clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            if value and value.strip():
                return value
            raise ValueError("电脑剪贴板没有可用文字")
        else:
            raise ValueError("电脑剪贴板中没有文字或截图")
    if not raw or len(raw) > MAX_FILE:
        raise ValueError("电脑截图为空或过大")
    try:
        with Image.open(io.BytesIO(raw), formats=["DIB"]) as img:
            if img.width * img.height > 40_000_000:
                raise TooLarge("截图像素过多")
            return img.convert("RGB")
    except (OSError, Image.DecompressionBombError):
        raise ValueError("无法读取电脑截图，请重新复制") from None


class Relay:
    def __init__(self, root, trash_root):
        self.root = Path(root)
        self.trash_root = Path(trash_root)
        self.files = self.root / "files"
        self.index = self.root / "items.json"
        self.lock = threading.RLock()
        self.slots = threading.BoundedSemaphore(3)
        self.items = None

    @property
    def trash(self):
        return self.trash_root / time.strftime("%Y-%m-%d") / "relay"

    def _load(self):
        directory(self.files)
        if self.items is not None:
            return
        if self.index.exists():
            with media.open_regular(self.index) as stream:
                rows = json.load(stream)
            if not isinstance(rows, list):
                raise ValueError("中转索引格式异常")
            for row in rows:
                self._path(row)
            self.items = {r["id"]: r for r in rows}
        else:
            self._save({})

    def _path(self, row):
        key = row["id"]
        if not re.fullmatch("[a-f0-9]{32}", key):
            raise ValueError("条目标识错误")
        return self.files / (key + "_" + filename(row["name"]))

    def _save(self, items):
        tmp = self.root / (uuid.uuid4().hex + ".tmp")
        try:
            with tmp.open("x", encoding="utf8") as stream:
                json.dump(list(items.values()), stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            if self.index.exists():
                with media.open_regular(self.index):
                    pass
                directory(self.trash / "索引历史")
                backup = self.trash / "索引历史" / f"items-{datetime.now():%H%M%S%f}-{uuid.uuid4().hex}.json"
                if media.win32file is not None:
                    media.win32file.ReplaceFile(str(tmp), str(self.index), str(backup), 0, None, None)
                else:
                    self.index.rename(backup)
                    try:
                        tmp.rename(self.index)
                    except Exception:
                        backup.rename(self.index)
                        raise
            else:
                tmp.rename(self.index)
        except Exception:
            if tmp.exists():
                move_unique(tmp, self.trash)
            raise
        self.items = items

    def _get(self, key):
        if not isinstance(key, str) or key not in self.items:
            raise FileNotFoundError
        return self.items[key]

    def _public(self, row):
        if row["kind"] == "file":
            return row.copy()
        with media.open_regular(self._path(row)) as f:
            data = f.read(MAX_TEXT + 1)
        if len(data) > MAX_TEXT:
            raise TooLarge("文字超出 500 KB")
        return {**row, "text": data.decode("utf8")}

    def list_items(self):
        with self.lock:
            self._load()
            return [self._public(row) for row in reversed(self.items.values())]

    def _store(self, name, source, kind, write):
        row = dict(id=uuid.uuid4().hex, name=filename(name), source=source, kind=kind)
        with self.lock:
            self._load()
        path = self._path(row)
        target = path.open("xb")
        try:
            with target as f:
                write(f)
                if f.tell() > MAX_FILE:
                    raise TooLarge("文件超过 200 MiB")
                f.flush()
                os.fsync(f.fileno())
            with self.lock:
                with media.open_regular(path) as stream:
                    row.update(size=os.fstat(stream.fileno()).st_size, time=time.time())
                    mime = media.MIME.get(path.suffix.lower())
                    row["mime"] = (
                        mime
                        if mime and media.matches(mime, stream.read(16))
                        else "application/octet-stream"
                    )
                self._save({**self.items, row["id"]: row})
                return self._public(row)
        except Exception:
            if row["id"] not in self.items and path.exists():
                move_unique(path, self.trash)
            raise

    def upload(self, name, incoming, length, *, source="设备"):
        if length > MAX_FILE:
            raise TooLarge("单文件上限 200 MiB")
        if length < 0:
            raise ValueError("长度无效")

        def copy(target):
            left = length
            while left:
                buf = incoming.read(min(left, CHUNK))
                if not buf:
                    raise ValueError("文件未上传完整，请重新选择")
                target.write(buf)
                left -= len(buf)

        return self._store(name, source, "file", copy)

    def text(self, value, source="设备", to_host=False):
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("请输入有效文字")
        raw = value.encode("utf8")
        if len(raw) > MAX_TEXT:
            raise TooLarge("文字上限 500 KB")
        row = self._store("文字.txt", source, "text", lambda f: f.write(raw))
        if to_host:
            try:
                clipboard_text(value)
            except ValueError as exc:
                row["warning"] = "文字已保存；" + str(exc)
        return row

    def host_pull(self):
        value = clipboard_read()
        if isinstance(value, str):
            return self.text(value, "电脑")
        with value:
            return self._store(
                f"截图-{datetime.now():%Y%m%d-%H%M%S}.png",
                "电脑",
                "file",
                lambda f: value.save(f, format="PNG"),
            )

    def host_push(self, key):
        with self.lock:
            self._load()
            row = self._get(key)
            if row["kind"] != "text":
                raise ValueError("只能推送文字")
            value = self._public(row)["text"]
        clipboard_text(value)
        return {"ok": True}

    def archive(self, key):
        with self.lock:
            self._load()
            row = self._get(key)
            src = self._path(row)
            with media.open_regular(src):
                pass
            directory(self.trash)
            folder = self.trash / uuid.uuid4().hex
            folder.mkdir(mode=0o700)
            dest = folder / src.name
            with (folder / "restore.json").open("x", encoding="utf8") as f:
                json.dump(
                    dict(source=str(src), destination=str(dest), index=str(self.index), item=row),
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
                f.flush()
                os.fsync(f.fileno())
            src.rename(dest)
            try:
                self._save({k: v for k, v in self.items.items() if k != key})
            except Exception:
                dest.rename(src)
                raise
            return {"ok": True, "id": key}

    def open_file(self, key, inline):
        with self.lock:
            self._load()
            row = self._get(key)
            if row["kind"] != "file":
                raise ValueError("该条目不是文件")
            path = self._path(row)
            stream = media.open_regular(path)
        try:
            mime = media.MIME.get(path.suffix.lower())
            preview = inline and mime and media.matches(mime, stream.read(16))
            stream.seek(0)
            disposition = (
                ("inline" if preview else "attachment")
                + "; filename*=UTF-8''"
                + quote(row["name"], safe="")
            )
            return (
                stream,
                mime if preview else "application/octet-stream",
                os.fstat(stream.fileno()).st_size,
                disposition,
            )
        except Exception:
            stream.close()
            raise

    def route(self, h, path, query, post, *, local=False):
        source = "电脑" if local else "设备"
        try:
            if not post:
                if path == "/api/relay":
                    return h.reply(dict(items=self.list_items(), clipboard=clipboard_status()))
                if path == "/api/relay/file":
                    ids = query.get("id", [])
                    if len(ids) != 1:
                        raise ValueError("需要一个文件标识")
                    stream, mime, size, disposition = self.open_file(
                        ids[0], query.get("inline") == ["1"] and "download" not in query
                    )
                    return h.send_file(stream, mime, size, disposition)
                return h.error(404, "没有此入口")
            lengths = h.headers.get_all("Content-Length", [])
            if (
                "Transfer-Encoding" in h.headers
                or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,12}", lengths[0])
            ):
                raise ValueError("需要有效的 Content-Length")
            length = int(lengths[0])
            if path == "/api/relay/file":
                names = h.headers.get_all("X-File-Name", [])
                if len(names) != 1:
                    raise ValueError("缺少文件名")
                if not self.slots.acquire(blocking=False):
                    return h.error(429, "同时上传过多，请稍后重试")
                try:
                    row = self.upload(unquote(names[0], errors="strict"), h.rfile, length, source=source)
                finally:
                    self.slots.release()
                return h.reply(row, 201)
            if length > 6 * MAX_TEXT + 2048:
                raise TooLarge("请求过大")
            if h.headers.get_content_type() != "application/json":
                raise ValueError("请使用 JSON")
            d = json.loads(h.rfile.read(length) or b"{}")
            if not isinstance(d, dict):
                raise ValueError("请求格式错误")
            if path == "/api/relay/text":
                if local and d.get("to_host") is True:
                    return h.error(403, "写入电脑剪贴板需要登录")
                return h.reply(
                    self.text(d.get("text"), source=source, to_host=d.get("to_host") is True), 201
                )
            if path == "/api/relay/host-pull":
                return h.reply(self.host_pull(), 201)
            if path == "/api/relay/host-push":
                return h.reply(self.host_push(d.get("id")))
            if path == "/api/relay/archive":
                return h.reply(self.archive(d.get("id")))
            return h.error(404, "没有此入口")
        except TooLarge as exc:
            return h.error(413, str(exc))
        except FileNotFoundError:
            return h.error(404, "条目已归档或文件不存在")
        except PermissionError:
            return h.error(403, "路径不可用或文件正在使用")
        except (UnicodeError, json.JSONDecodeError):
            return h.error(400, "请使用有效的 UTF-8 内容")
        except ValueError as exc:
            return h.error(400, str(exc) or "输入无效")
        except (ConnectionError, TimeoutError):
            raise
        except STORAGE_ERRORS:
            return h.error(503, "中转存储暂时不可用，请稍后重试")
