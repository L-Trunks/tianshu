<div align="center">

# 天枢 · Tianshu

Run agents on your computer. Pick up the conversation on your phone.

<kbd>Python 3.11+</kbd>　<kbd>Windows · macOS · Linux</kbd>　<kbd>PWA</kbd>　<kbd>MIT</kbd>

[简体中文](README.md)　/　**English**

![Desktop sessions and mobile relay](assets/hero.png)

![Filter agents, open media, polish a transcript, share files and switch themes](assets/demo.gif)

![Mobile sessions, writing studio and relay](assets/mobile-showcase.png)

![Obsidian dark and gallery light](assets/themes-compare.png)

<img src="assets/notifications.png" width="350" alt="Notification center with completed, failed and pending tasks">

<sub>Real UI · Fictional projects and device · Simulated agents and polishing results</sub>

</div>

| From any device | What you can do |
| --- | --- |
| Conversations | Search projects, page through history and resume sessions |
| Slash commands | Type `/` for suggestions. `/rename` tries native sync for Claude, Codex and AGY; DSH stays local |
| Tasks | Review permissions and costs, stream and replay via SSE. Overnight tasks keep running through quiet periods |
| Notifications | Check completions, failures, interruptions and approvals. Opt into system tray alerts, Web Push and quiet hours |
| Media | Open a lightbox, seek through video and download on demand |
| Speech | Transcribe offline, add vocabulary and compare edits with the original |
| Relay | Share text and files, upload from loopback scripts and sync the Windows clipboard on request |
| Recovery | Keep restore manifests. Archive idle, unlocked AGY sessions with empty WAL and associated SHM; roll back failed moves |

### Agents · Only installed CLIs appear

| Agent | CLI | New tasks | Native history / resume |
| --- | --- | :---: | :---: |
| Claude Code | `claude` | ✓ | ✓ |
| Codex | `codex` | ✓ | ✓ |
| Antigravity | `agy` | ✓ | ✓ |
| DSH | `dsh` | ✓ | ✓ · Multi-frame Zstd |
| Gemini CLI | `gemini` | ✓ | — |
| OpenCode | `opencode` | ✓ | — |
| Cursor Agent | `cursor-agent` | ✓ · Ask | — |
| Aider | `aider` | ✓ · Ask | — |

### Two ways to get Tianshu

**① Run it** · Use a dedicated Python environment:

```sh
git clone https://github.com/L-Trunks/tianshu.git && cd tianshu
pip install -r requirements.txt
python hub.py
```

Open [127.0.0.1:8795](http://127.0.0.1:8795) and enter the `pin` from `~/.tianshu/auth.json`. The working directory is the default workspace; change it with `--root`. Install and sign into each CLI separately.

<details>
<summary>Remote access, notifications, relay, voice and recovery</summary>

- Local scripts can POST directly to `127.0.0.1:port` without login: `/api/notifications/emit` (JSON `title`), `/api/relay/text` (JSON `text`), `/api/relay/file` (raw body + URL-encoded `X-File-Name`). Trust local processes only. Proxies must preserve the original Host and forwarding headers.
- Enable system notifications from the bell on HTTPS or localhost. Lock screens may show previews. Web Push uses `cryptography`; optionally set `TIANSHU_VAPID_SUBJECT`. Webhooks use direct public HTTPS only. Windows uses DPAPI; on macOS/Linux protect the data directory and `notification.key`.

- `--root`, `--host`, `--port`, `--domain`, `--data-dir` and `--trash-dir` override `TIANSHU_*` environment variables (e.g. `TIANSHU_DATA_DIR`), then lowercase snake_case fields in `~/.tianshu/config.json`.
- For phones, point a private HTTPS proxy to the loopback port and set `--domain`. `--domain auto` looks up the Tailscale DNS name; it never configures Serve. Without a name, use the direct address.
- Voice: install FFmpeg and `faster-whisper`, set `TIANSHU_SPEECH_MODEL` to a local model directory and optionally set `TIANSHU_SPEECH_PYTHON`. Recording requires HTTPS or localhost. Windows recording shortcuts also need PyAudio.
- Polishing: set `{"provider":"ollama","providers":{"ollama":{"model":"your-model"}}}` in `polish.json` under the data directory (default `~/.tianshu`). Providers: `openai`, `deepseek`, `ark`, `ollama`. Environment examples: `TIANSHU_POLISH_OPENAI_MODEL`, `TIANSHU_POLISH_OPENAI_BASE_URL`, `TIANSHU_POLISH_OPENAI_API_KEY`. Failure preserves the original text.
- Recovery: check `restore-manifest.jsonl` or `restore.json` under `~/.tianshu/trash/YYYY-MM-DD/`. Pause writers, verify the manifest, move items back to vacant paths and merge indexes without replacing newer entries. [Architecture and recovery](skills/tianshu-builder/references/architecture.md)

</details>

**② Have your agent build one** · Copy [tianshu-builder](skills/tianshu-builder/SKILL.md) into your host's Skills directory. This project-local example refuses to overwrite an existing copy:

```sh
python -c "import shutil; shutil.copytree('skills/tianshu-builder', '.agents/skills/tianshu-builder')"
```

> Use tianshu-builder to design a console for my devices. Confirm the workspace, installed agents and network boundary first. Verify it with synthetic data.

### Security

- Trust only your own devices. Never expose the HTTP port to the public internet.
- The workspace is not a sandbox. Signed-in devices can read local history and run tasks as you.
- Keep keys in the environment. Cloud polishing receives text and vocabulary and may incur charges.
- Keep local data and archives on the same filesystem. Protect your PIN and backups.

[MIT License](LICENSE)
