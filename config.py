import argparse
from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess


@dataclass(frozen=True)
class Config:
    root: Path
    host: str
    port: int
    domain: str
    data_dir: Path
    trash_dir: Path


def tailscale_domain():
    try:
        raw = subprocess.check_output(
            ["tailscale", "status", "--json"],
            timeout=3,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return json.loads(raw)["Self"]["DNSName"].rstrip(".").lower()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def load(argv=None):
    base = Path.home() / ".tianshu"
    path = base / "config.json"
    settings = json.loads(path.read_text("utf-8-sig")) if path.is_file() else {}
    if not isinstance(settings, dict):
        raise ValueError("config.json must be an object")
    defaults = dict(root=Path.cwd(), host="127.0.0.1", port=8795, domain="", data_dir=base, trash_dir=None)
    parser = argparse.ArgumentParser(description="天枢 · Tianshu")
    for key, default in defaults.items():
        value = os.environ.get("TIANSHU_" + key.upper(), settings.get(key, default))
        parser.add_argument("--" + key.replace("_", "-"), default=value)
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Workspace must be an existing directory")
    data = Path(args.data_dir).expanduser().resolve()
    trash = Path(args.trash_dir or data / "trash").expanduser().resolve()
    if root.is_relative_to(data) or root.is_relative_to(trash) or data.is_relative_to(trash):
        raise ValueError("Data and trash must be separate from the workspace root")
    if args.host != "localhost":
        ipaddress.ip_address(args.host)
    port = int(str(args.port))
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    domain = args.domain.lower().rstrip(".")
    if domain == "auto":
        domain = tailscale_domain()
    if domain and (
        len(domain) > 253
        or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in domain.split(".")
        )
    ):
        raise ValueError("Expected a DNS name without scheme, port or path")
    return Config(root, args.host, port, domain, data, trash)
