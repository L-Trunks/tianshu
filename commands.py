import math
import os
import re
import time
from functools import lru_cache
from pathlib import Path

import engines
import history
import jobs
import polish
import relay

LOCAL = {
    "rename": ("重命名会话", "<新标题>"),
    "status": ("会话与主机状态", ""),
    "help": ("查看命令和技能", ""),
    "model": ("查看或切换模型", "[sonnet|opus|haiku|default]"),
    "effort": ("查看或切换推理强度", "[强度|default]"),
    "mode": ("查看或切换执行模式", "[plan|accept-edits|default]"),
    "sandbox": ("查看或切换沙箱", "[workspace-write|read-only]"),
    "fork": ("查看或切换分叉续接", "[on|off]"),
    "cwd": ("查看或切换工作目录", "[目录]"),
    "cost": ("查看轮次与费用", ""),
    "usage": ("查看用量", ""),
    "export": ("导出 Markdown 到中转", ""),
    "theme": ("切换主题", "[dark|light|toggle]"),
    "resume": ("搜索历史会话", ""),
    "new": ("同引擎新建会话", ""),
    "clear": ("新建会话，保留历史", ""),
    "stop": ("停止本会话任务", ""),
    "cancel": ("停止本会话任务", ""),
    "delete": ("打开安全归档确认", ""),
}
CLI = {
    "compact": ("压缩上下文", "[说明]"),
    "review": ("代码审查", "[范围]"),
    "init": ("初始化项目上下文", ""),
    "plan": ("规划任务", "[需求]"),
}
TERMINAL = {
    "vim": "请在电脑终端切换编辑模式",
    "login": "请在电脑端登录引擎",
    "logout": "请在电脑端退出引擎；天枢锁定请用首页锁图标",
    "terminal-setup": "请在电脑端设置终端",
    "permissions": "请在电脑端管理权限，天枢不修改审批规则",
    "mcp": "请在电脑端管理 MCP 连接",
    "exit": "用顶栏返回会话列表，停止任务请用 /stop",
    "quit": "用顶栏返回会话列表，停止任务请用 /stop",
    "doctor": "请在电脑端诊断 CLI，主机状态可用 /status",
    "ide": "请在电脑端连接编辑器",
    "config": "请在电脑端管理 CLI 配置",
    "keybindings": "请在电脑端管理快捷键",
}
CHOICES = {
    "model": {"claude": ("sonnet", "opus", "haiku", "default")},
    "effort": {
        "claude": ("low", "medium", "high", "default"),
        "antigravity": ("none", "low", "medium", "high", "xhigh", "max", "default"),
    },
    "mode": {"antigravity": ("plan", "accept-edits", "default")},
    "sandbox": {"codex": ("workspace-write", "read-only")},
    "fork": {"claude": ("on", "off")},
}
SKILL_ROOTS = {
    "claude": (".claude/skills",),
    "codex": (".codex/skills",),
    "antigravity": (".gemini/skills", ".gemini/antigravity/skills", ".gemini/antigravity-cli/skills"),
    "gemini": (".gemini/skills",),
    "dsh": (".dsh/skills",),
    "opencode": (".config/opencode/skills",),
    "cursor": (".cursor/skills",),
    "aider": (".aider/skills",),
}
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_:.\-]{0,95}")


def parse(text):
    text = text.lstrip() if isinstance(text, str) else ""
    if not text.startswith("/"):
        return "", ""
    parts = text[1:].split(None, 1)
    if not parts or text[1:2].isspace():
        return "", ""
    return parts[0].lower(), parts[1].strip() if len(parts) == 2 else ""


def guard_dispatch(text):
    name, _ = parse(text)
    if name in LOCAL or name in TERMINAL:
        raise ValueError("这是本地命令，请在会话输入栏执行，不会提交给模型")


@lru_cache(maxsize=16)
def skills(home, engine, minute):
    roots = [(folder, "*/SKILL.md") for folder in (".agents/skills", *SKILL_ROOTS.get(engine, ()))]
    if engine == "claude":
        roots.append((".claude/plugins/cache", "*/*/*/skills/*/SKILL.md"))
    names = set()
    for folder, pattern in roots:
        try:
            for path in history.source_files(home, home / folder, pattern):
                name = path.parent.name
                if NAME.fullmatch(name) and history.safe_file(home, path) and history.clean(name) == name:
                    names.add(name)
        except OSError:
            continue
    reserved = LOCAL.keys() | CLI.keys() | TERMINAL.keys()
    return sorted(name for name in names if name.lower() not in reserved)


def catalog(home, engine):
    if not isinstance(engine, str) or engine not in engines.RUNNERS:
        raise ValueError("未知命令引擎")
    rows = []
    for name, (description, args) in LOCAL.items():
        if name in CHOICES and engine not in CHOICES[name]:
            continue
        if name == "effort":
            args = "[" + "|".join(CHOICES[name][engine]) + "]"
        rows.append(dict(name=name, description=description, args=args, kind="local"))
    rows.extend(dict(name=k, description=v, args=a, kind="cli") for k, (v, a) in CLI.items())
    rows.extend(
        dict(name=k, description="本机技能", args="[参数]", kind="skill")
        for k in skills(home, engine, int(time.monotonic() // 60))
    )
    rows.extend(dict(name=k, description=v, args="", kind="terminal") for k, v in TERMINAL.items())
    return rows


def help_text(home, engine):
    rows = catalog(home, engine)
    sections = []
    for kind, label in [
        ("local", "天枢本地 · 不派单"),
        ("cli", "CLI 透传 · 可能计费"),
        ("skill", "本机技能提示 · 由 CLI 识别"),
        ("terminal", "仅交互终端 · 已拦截"),
    ]:
        entries = [("/" + r["name"] + " " + r["args"]).strip() for r in rows if r["kind"] == kind]
        sections.append(label + "\n" + ("  ".join(entries) or "暂未发现"))
    return "\n\n".join(sections)


def export(app, row, path):
    if not path or row.get("indexing"):
        raise ValueError("本机日志尚未就绪，请稍后再导出")

    def write(target):
        def emit(s):
            data = s.encode("utf8", "replace")
            if target.tell() + len(data) > relay.MAX_FILE:
                raise ValueError("导出超过中转文件上限")
            target.write(data)

        emit("# " + history.clean(row.get("title") or "未命名会话") + "\n\n")
        with history.log_stream(path, row["engine"]) as stream:
            end = stream.seek(0, os.SEEK_END)
            stream.seek(0)
            while stream.tell() < end:
                line = stream.readline(history.LIMIT + 1)
                if not line:
                    break
                if len(line) > history.LIMIT:
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(history.LIMIT)
                    continue
                _, blocks = history.parse(line, row["engine"], indexing=True)
                for block in blocks:
                    if block["role"] in ("user", "assistant"):
                        label = "用户" if block["role"] == "user" else engines.REGISTRY[row["engine"]][1]
                        emit("## " + label + "\n\n" + history.clean(block["text"]) + "\n\n")

    name = "会话-" + row["engine"] + "-" + time.strftime("%Y%m%d-%H%M%S") + ".md"
    if not app.relay.slots.acquire(blocking=False):
        raise ValueError("中转繁忙，请稍后再导出")
    try:
        item = app.relay._store(name, "会话导出", "file", write)
    finally:
        app.relay.slots.release()
    return "/api/relay/file?id=" + item["id"] + "&download=1"


def result(message, action="", **extra):
    return dict(kind="local", message=message, action=action, **extra)


def cost(row, tasks):
    lines = []
    total = 0
    known = 0
    for task in sorted(tasks, key=lambda t: t.meta.get("started", 0)):
        m = task.meta
        value = m.get("usd")
        price = "未报告费用"
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            total += value
            known += 1
            price = f"${value:.6f}"
        lines.append(f"第 {len(lines)+1} 笔 · {m.get('results',0)} 轮 · {m.get('tokens',0)} Token · {price}")
    estimate = f"${total:.6f}" if known else "暂无报价"
    return f"会话累计 {row.get('tokens',0)} Token\n天枢已报告费用合计 {estimate}（{known}/{len(tasks)} 笔，非账单）" + "".join(
        "\n" + s for s in lines
    )


class Commands:
    def __init__(self, app):
        self.app = app
        self.options = {}

    def target(self, data):
        key, job_id = data.get("key", ""), data.get("jobId", "")
        if not isinstance(key, str) or not isinstance(job_id, str):
            raise ValueError("无效会话标识")
        app = self.app
        task = app.queue.tasks.get(job_id) if job_id else None
        if job_id and not task:
            raise ValueError("任务不存在")
        if key:
            row, path = app.lib.get(key)
            if task and (task.meta["engine"] != row["engine"] or app.queue._sid(task) != row["sid"]):
                raise ValueError("任务与会话不匹配")
        elif task:
            m = task.meta
            sid = app.queue._sid(task)
            row = dict(m, sid=sid or "", count=0)
            path = None
            if sid:
                for x in app.lib.data.copy().values():
                    if x["engine"] == m["engine"] and x["sid"] == sid and not x.get("indexOnly"):
                        row, path = app.lib.get(x["key"])
                        break
        else:
            raise ValueError("请先打开有效的会话")
        engine, sid = row["engine"], row["sid"]
        if engine not in engines.RUNNERS or data.get("engine", engine) != engine:
            raise ValueError("会话引擎不匹配")
        app.queue.check_archived(engine, sid)
        tasks = [
            t
            for t in app.queue.tasks.copy().values()
            if t is task or (sid and t.meta.get("engine") == engine and app.queue._sid(t) == sid)
        ]
        return row, path, tasks

    def rename(self, row, arg):
        title = " ".join("".join(c if c.isprintable() else " " for c in arg).split())
        app = self.app
        lib = app.lib
        sid = row["sid"]
        if not title or len(title) > 80 or app.studio.sensitive(title) or history.clean(title) != title:
            raise ValueError("请输入 1–80 字的标题，请勿包含凭据")
        if not sid or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
            raise ValueError("尚未取得有效的会话 ID")
        ref = row["engine"] + ":" + sid
        with lib.scan_lock:
            app.queue.check_archived(row["engine"], sid)
            if lib.overrides is None:
                raise ValueError("本机标题文件损坏，已停止覆盖")
            titles = {**lib.overrides, ref: title}
            target = lib.title_file
            if os.path.lexists(target):
                if not history.safe_file(app.base, target):
                    raise ValueError("标题文件路径不安全，未写入")
                try:
                    unchanged = history.read_json(target) == lib.overrides
                except (ValueError, RecursionError):
                    unchanged = False
            else:
                unchanged = not lib.overrides
            if not unchanged:
                raise ValueError("标题文件已在外部变更，未覆盖，请重新加载服务")
            polish._atomic(target, titles, app.config.trash_dir / time.strftime("%Y-%m-%d") / "titles")
            lib.overrides = titles
            for k, x in lib.data.copy().items():
                if x["engine"] == row["engine"] and x["sid"] == sid:
                    lib.data[k] = {**x, "title": title}
        return result("已重命名为「" + title + "」", "rename", title=title)

    def execute(self, data):
        if not isinstance(data, dict) or set(data) - {"key", "engine", "jobId", "text", "settings"}:
            raise ValueError("命令参数不正确")
        text = jobs.message_text(data.get("text"))
        name, arg = parse(text)
        if not name:
            raise ValueError("请输入 / 开头的命令")
        if name in TERMINAL:
            return dict(kind="blocked", message="仅限本机交互终端。" + TERMINAL[name])
        if name not in LOCAL:
            return dict(kind="passthrough", message="交给 CLI 处理")
        if not LOCAL[name][1] and arg:
            raise ValueError("该命令无需参数")
        row, path, tasks = self.target(data)
        app = self.app
        engine = row["engine"]
        sid = row["sid"]
        ref = engine + ":" + sid
        if name == "rename":
            return self.rename(row, arg)
        if name == "help":
            return result(help_text(app.lib.home, engine))
        if name == "export":
            return result("Markdown 已存入中转", "export", download=export(app, row, path))
        if name in ("cost", "usage"):
            return result(cost(row, tasks))
        if name in ("stop", "cancel"):
            stopped = 0
            for t in tasks:
                if t.meta["status"] not in jobs.DONE:
                    t.stop()
                    stopped += 1
            return result("已请求停止当前任务" if stopped else "当前会话没有运行中的任务", "stop")
        if name == "theme":
            if arg not in ("dark", "light", "toggle", ""):
                raise ValueError("主题支持 dark、light 或 toggle")
            return result("已切换主题", "theme", theme=arg or "toggle")
        if name in ("new", "clear"):
            return result("新建会话，原记录保留", "new")
        if name == "resume":
            return result("返回会话列表", "resume")
        if name == "delete":
            if not path:
                raise ValueError("本机日志尚未就绪")
            return result("请在弹窗中确认归档", "delete")
        incoming = data.get("settings", {})
        if not isinstance(incoming, dict) or set(incoming) - set(CHOICES) - {"cwd"}:
            raise ValueError("无效的会话设置")
        latest = max(tasks, key=lambda t: t.meta.get("started", 0)).meta if tasks else {}
        opts = dict(cwd=jobs.default_dir(row.get("cwd")))
        for k, choices in CHOICES.items():
            if engine in choices:
                opts[k] = latest.get(k) or (
                    "workspace-write" if k == "sandbox" else False if k == "fork" else ""
                )
        opts.update(self.options.get(ref, {}))
        for k, v in incoming.items():
            if k not in opts:
                continue
            if k == "cwd":
                opts[k] = str(jobs.allowed(v))
            elif k == "fork" and type(v) is bool:
                opts[k] = v
            elif k != "fork" and (v in CHOICES[k][engine] or v == ""):
                opts[k] = v
            else:
                raise ValueError("无效的会话设置")

        def display(k):
            return ("on" if opts[k] else "off") if k == "fork" else opts[k] or "default"

        if name == "status":
            stats = app.stats
            gpu = stats.get("gpu")
            gpu_label = (
                f" · {stats.get('gpu_name', 'GPU')} {gpu[0]}/{gpu[1]} MiB · {gpu[2]}°C" if gpu else ""
            )
            return result(
                f"{engines.REGISTRY[engine][0]} · {sid or '正在获取会话 ID'}\n{opts['cwd']}\n"
                + " · ".join(k + " " + display(k) for k in opts if k != "cwd")
                + f"\n{row.get('count',0)} 条消息 · {row.get('tokens',0)} Token\nCPU {stats.get('cpu','—')}% · RAM {stats.get('ram','—')}%{gpu_label}\n并发 {app.queue.running()}/{app.queue.max_concurrent}"
            )
        if name not in opts:
            raise ValueError("当前引擎不支持 /" + name)
        if not arg:
            return result("/" + name + " · " + display(name))
        if not sid or engine not in engines.RESUMABLE:
            raise ValueError("当前会话不可续接，无法修改参数")
        if name == "cwd":
            value = str(jobs.allowed(arg))
            if engine == "dsh" and Path(value) != Path(row.get("cwd") or ""):
                raise ValueError("DSH 必须在原工作目录续接")
        else:
            choices = CHOICES[name][engine]
            if arg not in choices:
                raise ValueError("可用值：" + "、".join(choices))
            value = (arg == "on") if name == "fork" else "" if arg == "default" else arg
        with app.queue.lock:
            app.queue.check_archived(engine, sid)
            self.options[ref] = {**self.options.get(ref, {}), name: value}
        return result(f"/{name} · {arg}，下次续接生效", "settings", settings={name: value})
