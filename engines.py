import os
from pathlib import Path
import shutil


REGISTRY = {
    "claude": ("Claude Code", "Claude", "claude"),
    "codex": ("OpenAI Codex CLI", "Codex", "codex"),
    "antigravity": ("Google Antigravity", "Antigravity", "agy"),
    "dsh": ("DeepSeek Harness", "DSH", "dsh"),
    "gemini": ("Google Gemini CLI", "Gemini", "gemini"),
    "opencode": ("OpenCode", "OpenCode", "opencode"),
    "cursor": ("Cursor Agent CLI", "Cursor", "cursor-agent"),
    "aider": ("Aider", "Aider", "aider"),
}
RUNNERS = frozenset(REGISTRY)
RESUMABLE = frozenset({"claude", "codex", "antigravity", "dsh"})
DUPLEX = frozenset({"claude", "antigravity"})
NPM_ENTRIES = {
    "claude": "@anthropic-ai/claude-code/cli.js",
    "codex": "@openai/codex/bin/codex.js",
    "dsh": "@deepseek-ai/dsh/lib/bin.js",
    "gemini": "@google/gemini-cli/dist/index.js",
    "opencode": "opencode-ai/bin/opencode",
}


def _local_path(path):
    return path.is_absolute() and not str(path).startswith(("\\\\", "//"))


def which(name):
    cwd = Path.cwd().resolve()
    directories = []
    for folder in os.get_exec_path():
        path = Path(folder)
        try:
            if _local_path(path) and path.resolve() != cwd:
                directories.append(folder)
        except (OSError, RuntimeError):
            continue
    if not directories:
        return None
    found = shutil.which(name, path=os.pathsep.join(directories))
    if not found:
        return None
    path = Path(found)
    try:
        if _local_path(path) and path.parent.resolve() != cwd:
            return path
    except (OSError, RuntimeError):
        return None
    if os.name == "nt" and _local_path(path):
        # Older Python on Windows may implicitly search cwd ahead of the supplied PATH.
        for folder in directories:
            found = shutil.which(str(Path(folder) / name))
            if found and Path(found).parent == Path(folder):
                return Path(found)
    return None


def _prefix(key, path):
    if not _local_path(path) or not path.is_file():
        return ()
    suffix = path.suffix.lower()
    if os.name != "nt":
        return (str(path),) if suffix not in {".bat", ".cmd", ".ps1"} and os.access(path, os.X_OK) else ()
    if suffix == ".exe":
        return (str(path),)
    if suffix not in {".cmd", ".bat", ".ps1"} or key not in NPM_ENTRIES:
        return ()
    entry = path.parent / "node_modules" / NPM_ENTRIES[key]
    if not entry.is_file():
        return ()
    node = path.parent / "node.exe"
    if not node.is_file():
        node = which("node.exe")
    if node and _local_path(node) and node.suffix.lower() == ".exe" and node.is_file():
        return str(node), str(entry)
    return ()


def resolve(key):
    if key not in REGISTRY:
        return ()
    name = REGISTRY[key][2]
    home = Path.home()
    folders = [home / ".local" / "bin"]
    if key == "antigravity":
        folders.append(home / "AppData" / "Local" / "agy" / "bin")
    if key == "opencode":
        folders.append(home / ".opencode" / "bin")
    if key == "cursor":
        folders.append(home / ".cursor" / "bin")
    if os.name == "nt":
        folders += [home / "AppData" / "Roaming" / "npm", home / "scoop" / "shims"]
        suffixes = (".exe", ".cmd", ".bat", ".ps1")
    else:
        suffixes = ("",)
    found = which(name)
    if found and (prefix := _prefix(key, found)):
        return prefix
    for folder in folders:
        for suffix in suffixes:
            if prefix := _prefix(key, folder / (name + suffix)):
                return prefix
    return ()


def runnable(key, argv):
    if key not in RUNNERS or not argv:
        return False
    exe = Path(argv[0])
    return _local_path(exe) and (
        exe.suffix.lower() == ".exe"
        if os.name == "nt"
        else exe.suffix.lower() not in {".cmd", ".bat", ".ps1"}
    )


def command_prefix(key):
    argv = resolve(key)
    if not runnable(key, argv):
        raise ValueError("未找到可安全启动的引擎入口")
    return list(argv)


def metadata(present, found):
    return [
        dict(
            id=key,
            name=name,
            short=short,
            installed=True,
            can_dispatch=True,
            can_resume=key in RESUMABLE,
            can_inject=key in DUPLEX,
            has_sessions=key in present,
            accent=key,
        )
        for key, (name, short, _) in REGISTRY.items()
        if runnable(key, found.get(key))
    ]


def probe(home=None, window=None):
    # Retain the reference call shape. Discovery never opens CLI config or history files.
    return {key: resolve(key) for key in REGISTRY}, set()


def discover(lib):
    found, _ = probe()
    return metadata({row["engine"] for row in lib.data.copy().values()}, found)
