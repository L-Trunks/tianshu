<div align="center">

# 天枢 · Tianshu

电脑跑 Agent，手机接着聊。

<kbd>Python 3.11+</kbd>　<kbd>Windows · macOS · Linux</kbd>　<kbd>PWA</kbd>　<kbd>MIT</kbd>

**简体中文**　/　[English](README_EN.md)

![天枢桌面会话与手机中转](assets/hero.png)

![筛选引擎、预览对话图片、润色口述、跨设备中转、切换主题](assets/demo.gif)

![手机端：会话、语修工坊、跨设备中转](assets/mobile-showcase.png)

![黑曜石与画廊白](assets/themes-compare.png)

<img src="assets/notifications.png" width="350" alt="通知中心：任务完成、失败与等待确认">

<sub>真实界面 · 虚构项目与设备 · 模拟引擎及语修结果</sub>

</div>

| 在哪一端都能做 | 能力 |
| --- | --- |
| 接着聊 | 搜索项目、翻阅历史、续接会话 |
| 斜杠命令 | 输入 `/` 补全；`/rename` 尝试同步 Claude、Codex、AGY 原生标题，DSH 仅本地改名 |
| 派任务 | 预检权限与费用，SSE 实时输出、断线回放；整夜任务不会因静默被终止 |
| 收通知 | 铃铛看完成、失败、中断与待确认；可开启系统下拉通知栏、后台推送和免打扰 |
| 看成果 | 图片灯箱、视频拖动、按需下载 |
| 改口述 | 离线转写、热词、原文与润色稿对照 |
| 中转 | 跨端收发文字和文件，本机脚本可回环直传，Windows 可手动同步剪贴板 |
| 安全归档 | 保留恢复清单；空闲无锁的 AGY 会话可连同空 WAL、SHM 整组移出，失败回滚 |

### Agent · 装了自动出现，没装自动隐藏

| Agent | CLI | 新任务 | 原生历史 / 续接 |
| --- | --- | :---: | :---: |
| Claude Code | `claude` | ✓ | ✓ |
| Codex | `codex` | ✓ | ✓ |
| Antigravity | `agy` | ✓ | ✓ |
| DSH | `dsh` | ✓ | ✓ · 含多帧 Zstd |
| Gemini CLI | `gemini` | ✓ | — |
| OpenCode | `opencode` | ✓ | — |
| Cursor Agent | `cursor-agent` | ✓ · Ask | — |
| Aider | `aider` | ✓ · Ask | — |

### 两种方式拥有天枢

**① 直接跑**　在独立 Python 环境执行：

```sh
git clone https://github.com/L-Trunks/tianshu.git && cd tianshu
pip install -r requirements.txt
python hub.py
```

打开 [127.0.0.1:8795](http://127.0.0.1:8795)，输入 `~/.tianshu/auth.json` 的 `pin`。默认工作区是启动目录，换项目用 `--root`。各 CLI 需自行安装并登录。

<details>
<summary>远程访问、通知、中转、语音与恢复</summary>

- 本机脚本：仅直连 `127.0.0.1:端口` 可免登录 POST `/api/notifications/emit`（JSON `title`）、`/api/relay/text`（JSON `text`）、`/api/relay/file`（二进制正文 + URL 编码的 `X-File-Name`）。只允许可信本机进程访问；反代须保留原始 Host 和转发标记。
- 铃铛 → 开启系统通知栏提醒。需 HTTPS 或 localhost，锁屏可能显示摘要。Web Push 使用 `cryptography`；可设 `TIANSHU_VAPID_SUBJECT`。Webhook 仅直连公网 HTTPS。Windows 使用 DPAPI，macOS/Linux 请保护数据目录和 `notification.key`。

- `--root`、`--host`、`--port`、`--domain`、`--data-dir`、`--trash-dir` 优先于同名 `TIANSHU_*` 环境变量（如 `TIANSHU_DATA_DIR`），再读 `~/.tianshu/config.json` 的小写下划线字段。
- 手机访问：将私有 HTTPS 代理指向回环端口，用 `--domain` 指定域名。`--domain auto` 只查询 Tailscale DNS 名，不配置 Serve。未发现域名则只使用直接地址。
- 转写：安装 FFmpeg 和 `faster-whisper`，用 `TIANSHU_SPEECH_MODEL` 指向本地模型，独立环境可设 `TIANSHU_SPEECH_PYTHON`。录音需要 HTTPS 或 localhost；Windows 录音热键另需 PyAudio。
- 语修：在数据目录（默认 `~/.tianshu`）的 `polish.json` 配置 `{"provider":"ollama","providers":{"ollama":{"model":"你的模型名"}}}`。可选 `openai`、`deepseek`、`ark`、`ollama`；环境变量如 `TIANSHU_POLISH_OPENAI_MODEL`、`TIANSHU_POLISH_OPENAI_BASE_URL`、`TIANSHU_POLISH_OPENAI_API_KEY`。失败保留原文。
- 恢复：默认查 `~/.tianshu/trash/YYYY-MM-DD/` 的 `restore-manifest.jsonl` 或 `restore.json`。暂停相关写入，核对清单后移回空的原位置；合并索引而非覆盖新版。[架构与恢复](skills/tianshu-builder/references/architecture.md)

</details>

**② 让你的 Agent 自己造**　复制 [tianshu-builder](skills/tianshu-builder/SKILL.md) 到宿主的 Skills 目录（下例为项目级，已存在则停止）：

```sh
python -c "import shutil; shutil.copytree('skills/tianshu-builder', '.agents/skills/tianshu-builder')"
```

> 用 tianshu-builder 为我的设备搭一个指挥台。先确认工作区、已装 Agent 和网络边界，再用虚构数据自验。

### 安全

- 只向可信设备开放；不把 HTTP 端口暴露到公网。
- 工作区限制不是沙箱；登录后可读取本机历史并以当前用户派单。
- 密钥只放环境变量。云端语修会收到文字与热词，调用可能计费。
- 数据和归档留在主机，使用同一文件系统，妥善保护 PIN 与备份。

[MIT License](LICENSE)
