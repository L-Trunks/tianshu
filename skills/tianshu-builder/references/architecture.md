# Reference architecture

```text
phone / desktop → HTTPS gateway → locked API → read-only history adapters
                                       │     → task queue → CLI process tree
                                       │                  → event log → SSE
                                       ├─ workspace media (read, range)
                                       ├─ relay store → archive journal
                                       └─ local ASR → editor → optional chat completions
```

## Contracts

| Component | Required behavior |
| --- | --- |
| Configuration | CLI overrides prefixed environment variables, then user JSON, then safe defaults. Resolve absolute paths once. Separate data, workspace and trash. Bind before recovering any jobs. Do not store API keys in JSON. |
| Authentication | Generate an unpredictable local pairing secret, throttle failed attempts, exchange it by same-origin POST for a short-lived signed HttpOnly, SameSite cookie. Add Secure behind HTTPS. Check exact Host and Origin, reject duplicate headers, deny cross-site requests, disable caching and framing. Do not trust forwarded headers from arbitrary clients. |
| Discovery | Match `claude`, `codex`, `agy`, `dsh`, `gemini`, `opencode`, `cursor-agent`, `aider` in trusted PATH entries and OS-specific installation directories. Never execute workspace shims. Return independent flags for launch, resume, live input and history. Derive filter chips and launch controls from the same catalog. |
| History | Give each adapter `scan`, `page(before)`, `fragment` and `archive_targets`. Normalize to user, assistant, tool and system blocks. Suppress private reasoning, raw envelopes and credentials. Prefer native titles. Bound lines, pages, total decompression and cache size. Stream all DSH V3/V4 Zstandard frames. Cache by file identity, size and mtime; invalidate on move. |
| Execution | Accept a server-known engine ID and validated project directory, not a command string. Build an argv vector without shell interpolation. Check availability, active desktop sessions, sandbox, permissions, request ID and cost before spawning. Prefer stdin for prompts. Own the child tree with a Windows Job Object or a POSIX process group. Stop only that tree. |
| Slash routing | Authenticate same-origin catalog and execution requests. Discover skill names only. Resolve local actions against a server-known session; persist `/rename` in `DATA_DIR/titles.json` first. With write access, append Claude `custom-title` only when idle and unchanged for two seconds, back up and atomically edit AGY annotations, and update Codex's index and SQLite with a short lock timeout. Keep DSH local. Report partial sync. Require confirmation for archive. Forward native commands and skills unchanged via normal preflight. Reject interactive-only commands with guidance. Guard both job submission and mid-task input against local or blocked commands. |
| Streaming | Append complete JSON lines to per-job logs. Use byte offsets as SSE IDs; flush each event, send heartbeats and finish with a terminal event. Resume from `Last-Event-ID`, reject invalid offsets, and never resubmit on reconnect. Bound browser output, not the host log. Never kill a task for silence or slow shutdown; wait for process exit or an explicit stop. On restart mark unfinished tasks interrupted. |
| Media | Reject hidden or parent paths, alternate streams, links, reparse points, non-regular files and protected directories. Verify the opened handle and signature, then serve that handle. One valid byte range returns 206 and Content-Range; unsatisfiable requests return 416. Avoid inline SVG, HTML and disguised files. |
| Notifications | Stream task outcomes, approval prompts and system alerts over short reconnecting SSE sessions. Share unread counts and stable IDs across the bell, PWA badge and system tray. Respect quiet hours, priority exceptions and device consent. Use RFC 8291 Web Push with VAPID; only allowlisted push hosts may use a proxy. Validate and pin public addresses for direct HTTPS webhooks. Never include relay events. |
| Script ingress | Only on a dedicated loopback listener, allow direct POST to `/api/notifications/emit`, `/api/relay/text` and `/api/relay/file` without a cookie. Match peer and literal Host, reject browser and proxy headers, and never grant read, management or clipboard access. |
| Relay | Require authentication and same origin for all browser reads and writes. Bound bytes and concurrency. Store files under generated IDs; render text as text. Force untrusted files to download with `nosniff`. Touch a host clipboard only after a deliberate action. |
| Voice | Require a secure browser context. Probe a configured Python for `faster_whisper`, a local model and FFmpeg. Pipe limited audio through memory, try GPU then CPU. Do not download silently. Review transcripts before dispatch. Send only approved text and hotwords to the selected `/chat/completions` service, never audio or secrets. Return raw text on failure. |

## Recovery transaction

Serialize removal with submission. Derive targets from the indexed session, not request paths. Reject live, queued, altered or unsupported sessions. Check volume and ownership. Reserve `trash/YYYY-MM-DD/<unique-id>/` without replacing a prior archive. Persist a recovery record containing original and destination paths, identities and relevant index metadata before moving. Use same-volume, no-clobber moves; journal progress and fsync before acknowledging success. On failure preserve the journal, stop and report what actually moved. Never turn a failed rename into copy-and-delete.

For AGY, require verified idle state and an unlocked database. Include an empty WAL and associated SHM in the same restore manifest. Reject a nonempty WAL or rollback journal, recheck immediately before each move, and roll back in reverse order on failure. Journal conflicts instead of overwriting files.

For restoration, pause writers with the owner's approval. Compare source and destination to the journal. Move only a matching archived object back to an absent original path. Never overwrite a newer object or replace a newer index wholesale. Merge the recovered item, reconcile archive markers, reindex and verify the original session opens. Escalate conflicts rather than guessing.

## Example: a laptop with only Codex and no GPU

Start on a free loopback port with synthetic history. One chip and one launch choice should appear, not eight disabled buttons. No GPU row or microphone should be visible without those capabilities. Disconnect the phone during a simulated task; reconnect and confirm one job, contiguous event IDs and a single terminal event. Archive a synthetic file, compare its content with the journal and restore it to the original empty location.

## Acceptance gates

- [ ] Isolated fixtures for zero, one and several engines; no credential, real history or model access. Verify uninstalled engines disappear on refresh.
- [ ] Bad PIN, throttling, missing cookie, foreign origin and forged Host fail. Test hostile Markdown, disguised HTML, traversal, links, 206 and 416.
- [ ] Mock CLI output and a loopback model endpoint. Test queue limits, duplicate submission, interrupted streaming, timeout and no provider failover.
- [ ] Archive both text and files. Exercise collisions, active sessions, concurrent changes, interrupted moves and recovery without deletion.
- [ ] Check 320 px and desktop layouts, both themes, keyboard focus, reduced motion, no horizontal page overflow and no console or CSP errors.
- [ ] Inspect every distributed text file and final media for private identifiers, embedded metadata and credentials. Report what was mocked separately from what ran on real devices.
