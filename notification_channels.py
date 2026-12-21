import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

if os.name == "nt":
    try:
        import win32crypt
    except ImportError:
        win32crypt = None
else:
    win32crypt = None

KINDS = ("generic", "bark", "feishu", "wecom", "dingtalk", "ntfy")
PUSH_DOMAINS = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "push.apple.com",
    "notify.windows.com",
)
HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
KEY_LOCK = threading.Lock()
DESKTOP_AVAILABLE = os.name == "nt" and bool(os.environ.get("SystemRoot"))


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}={0,2}", value):
        raise ValueError("编码不正确")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _local_cipher(base, create=False):
    if os.name != "posix" or base is None:
        raise OSError("通知密钥存储不可用")
    path = Path(base) / "notification.key"
    # The installation key is local to this data directory and never silently regenerated on reads.
    with KEY_LOCK:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(path, flags)
        except FileNotFoundError:
            if not create:
                raise
            key = Fernet.generate_key()
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                fd = os.open(path, flags)
            else:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(key)
                    stream.flush()
                    os.fsync(stream.fileno())
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
                return Fernet(key)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.geteuid()
            ):
                raise PermissionError("通知密钥必须是当前用户的 0600 常规文件")
            key = stream.read(45)
            if len(key) != 44:
                raise OSError("通知密钥格式无效")
            return Fernet(key)


def protect(value, *, base=None):
    if os.name != "nt":
        return "fernet:" + _local_cipher(base, create=True).encrypt(encode(value)).decode("ascii")
    if win32crypt is None:
        raise OSError("Windows 通知密钥需要 DPAPI 支持")
    return b64(win32crypt.CryptProtectData(encode(value), "天枢通知", None, None, None, 1))


def reveal(value, *, base=None):
    if os.name != "nt":
        if not value.startswith("fernet:"):
            raise ValueError("通知密钥格式与平台不兼容")
        return json.loads(_local_cipher(base).decrypt(value.removeprefix("fernet:").encode("ascii")))
    if win32crypt is None:
        raise OSError("Windows 通知密钥需要 DPAPI 支持")
    blob = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    return json.loads(win32crypt.CryptUnprotectData(blob, None, None, None, 1)[1])


def public_ip(value):
    ip = ipaddress.ip_address(value)
    if ip.version == 6 and (
        ip.scope_id is not None
        or ip.ipv4_mapped
        or ip.sixtofour
        or ip.teredo
        or ip.is_site_local
        or ip in ipaddress.ip_network("64:ff9b::/96")
    ):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def endpoint(url, push=False):
    try:
        if (
            not isinstance(url, str)
            or not 1 <= len(url) <= 4096
            or not url.isascii()
            or re.search(r"[\s\\#\x00-\x1f\x7f]", url)
        ):
            raise ValueError
        u = urlsplit(url)
        host = u.hostname or ""
        if (
            u.scheme != "https"
            or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?", u.netloc)
            or len(host) > 253
            or "." not in host
            or not all(HOST_LABEL.fullmatch(label) for label in host.split("."))
            or host.endswith((".local", ".localhost", ".internal", ".ts.net"))
            or u.port == 0
        ):
            raise ValueError
        if re.fullmatch(r"[0-9.]+", host) and not public_ip(host):
            raise ValueError
        if push and (
            u.port not in (None, 443) or not any(host == d or host.endswith("." + d) for d in PUSH_DOMAINS)
        ):
            raise ValueError
        return u
    except ValueError:
        raise ValueError("只允许受支持的公网 HTTPS 通知地址") from None


class DirectHTTPS(http.client.HTTPSConnection):
    def connect(self):
        if self._tunnel_host is not None:
            raise OSError("Webhook 不允许使用代理")
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not addresses or not all(
            family in (socket.AF_INET, socket.AF_INET6) and public_ip(address[0])
            for family, _, _, _, address in addresses
        ):
            raise OSError("拒绝非公网地址")

        def connect_pinned(_address, timeout, source):
            # Connect the checked sockaddr directly, keeping the original host for TLS SNI.
            family, socktype, proto, _, address = addresses[0]
            conn = socket.socket(family, socktype, proto)
            try:
                if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    conn.settimeout(timeout)
                if source:
                    conn.bind(source)
                conn.connect(address)
                return conn
            except BaseException:
                conn.close()
                raise

        self._create_connection = connect_pinned
        super().connect()


class HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(DirectHTTPS, req, context=self._context)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def post(url, data, headers, *, push=False):
    endpoint(url, push=push)
    if push:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(),
            NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
    else:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
            HTTPSHandler(context=ssl.create_default_context()),
        )
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code


def public_bytes(key):
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def vapid_key(*, base=None):
    key = ec.generate_private_key(ec.SECP256R1())
    return dict(
        public=b64(public_bytes(key.public_key())),
        private=protect(b64(key.private_numbers().private_value.to_bytes(32, "big")), base=base),
    )


def validate_subscription(sub):
    try:
        url = sub["endpoint"]
        endpoint(url, True)
        key = sub["keys"]["p256dh"]
        auth = sub["keys"]["auth"]
        raw = unb64(key)
        if len(raw) != 65 or len(unb64(auth)) != 16:
            raise ValueError
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
        return dict(endpoint=url, keys=dict(p256dh=key, auth=auth))
    except (KeyError, ValueError, TypeError):
        raise ValueError("推送订阅地址或密钥无效") from None


def _vapid_claims(parts):
    claims = dict(aud="https://" + parts.hostname, exp=int(time.time()) + 43200)
    subject = os.environ.get("TIANSHU_VAPID_SUBJECT", "").strip()
    if subject:
        if subject.startswith("https://"):
            endpoint(subject)
        elif not re.fullmatch(r"mailto:[!-~]+@[A-Za-z0-9.-]+", subject) or len(subject) > 254:
            raise ValueError("VAPID subject 必须是 mailto 或公网 HTTPS URI")
        claims["sub"] = subject
    return claims


def webpush(sub, vapid, payload, *, base=None):
    url = sub["endpoint"]
    parts = endpoint(url, True)
    body = encode(payload)
    if len(body) > 3993:
        raise ValueError("推送载荷过长")
    receiver = unb64(sub["keys"]["p256dh"])
    auth = unb64(sub["keys"]["auth"])
    if len(receiver) != 65 or len(auth) != 16:
        raise ValueError("推送订阅地址或密钥无效")
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    sender = public_bytes(ephemeral.public_key())
    shared = ephemeral.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver)
    )
    salt = os.urandom(16)

    def derive(secret, salt, info, length):
        return HKDF(hashes.SHA256(), length, salt, info).derive(secret)

    ikm = derive(shared, auth, b"WebPush: info\x00" + receiver + sender, 32)
    cek = derive(ikm, salt, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = derive(ikm, salt, b"Content-Encoding: nonce\x00", 12)
    data = (
        salt
        + (4096).to_bytes(4, "big")
        + bytes([len(sender)])
        + sender
        + AESGCM(cek).encrypt(nonce, body + b"\x02", None)
    )
    key = ec.derive_private_key(
        int.from_bytes(unb64(reveal(vapid["private"], base=base)), "big"), ec.SECP256R1()
    )
    header = b64(encode(dict(typ="JWT", alg="ES256"))) + "." + b64(encode(_vapid_claims(parts)))
    r, s = utils.decode_dss_signature(key.sign(header.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    token = header + "." + b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return post(
        url,
        data,
        {
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": "600",
            "Authorization": f"vapid t={token}, k={vapid['public']}",
        },
        push=True,
    )


def webhook_payload(kind, row, url):
    title = row["title"]
    body = row["body"]
    text = title + "\n" + body
    if kind == "bark":
        return dict(title=title, body=body)
    if kind == "feishu":
        return dict(msg_type="text", content=dict(text=text))
    if kind in ("wecom", "dingtalk"):
        return dict(msgtype="text", text=dict(content=text))
    if kind == "ntfy":
        return dict(topic=endpoint(url).path.strip("/"), title=title, message=body)
    return {
        k: row[k] for k in ("id", "type", "category", "severity", "title", "body", "engine", "created_at")
    }


def webhook(settings, row, *, base=None):
    secret = reveal(settings["webhook_secret"], base=base)
    url = secret["url"]
    parts = endpoint(url)
    kind = settings["webhook_kind"]
    payload = webhook_payload(kind, row, url)
    if kind == "ntfy":
        url = "https://" + parts.netloc + "/"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if secret.get("token"):
        headers["Authorization"] = "Bearer " + secret["token"]
    return post(url, encode(payload), headers)


TOAST = r"""
$ErrorActionPreference='Stop'
[Console]::InputEncoding=[Text.UTF8Encoding]::new($false)
$item=[Console]::In.ReadToEnd() | ConvertFrom-Json
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
$xml=[Windows.Data.Xml.Dom.XmlDocument]::new()
$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text/><text/></binding></visual><audio silent="true"/></toast>')
$nodes=$xml.GetElementsByTagName('text')
$nodes.Item(0).InnerText=$item.title
$nodes.Item(1).InnerText=$item.body
$app=(Get-StartApps | Where-Object Name -eq 'Windows PowerShell' | Select-Object -First 1).AppID
if (!$app) { $app='Microsoft.WindowsPowerShell' }
$notifier=[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)
$notifier.Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def desktop(row):
    if not DESKTOP_AVAILABLE:
        raise OSError("此平台不支持 Windows Toast")
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run(
        [str(ps), "-NoProfile", "-NonInteractive", "-Command", TOAST],
        input=encode(dict(title="天枢 · " + row["title"], body=row["body"])),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=8,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
