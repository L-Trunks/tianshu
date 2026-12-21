---
name: tianshu-builder
description: Use when a user wants a personal multi-device console for local coding agents, mobile session history, remote task dispatch, or a self-hosted Tianshu-style hub. 适用于搭建或定制天枢式远程 Agent 指挥台。
license: MIT
---

# Build a personal agent console

Design for the owner's machine, not the machine that produced this skill. A browser session can act as the OS user. Keep the first working version on loopback and make every additional capability opt-in.

## Establish the boundary

1. Ask which workspace may be accessed, which devices need access, whether history is read-only, and whether inference must stay offline. Ask about language, theme, shortcuts and accessibility. Record decisions without machine identifiers.
2. With permission, inventory OS, Python, executable locations, free ports, `ffmpeg`, offline speech models and optional GPU. Use executable lookup, not credential files. Do not start agents or send trial prompts to discover them.
3. Choose a route with the owner. Local only: bind loopback. Tailscale: prefer private HTTPS Serve to loopback. LAN: use a trusted TLS proxy, private interface and firewall allowlist. Tunnel: require identity restrictions and an explicit HTTPS hostname. Never enable public access, change a firewall, install software or stop a running service as part of discovery.
4. Present a one-screen design: visible engines and actions, data locations, network boundary, costs, and the recovery path. Confirm before granting write access or connecting a provider.

## Build in slices

Read [architecture.md](references/architecture.md) before writing endpoints. Prefer a new project directory. If adapting existing code, inspect it first; keep its source and credentials out of demo fixtures.

- Ship configuration, a locked page, host/origin checks, and a read-only paged history viewer first. Show only discovered engines. An empty machine is a valid state.
- Make `/` autocomplete engine-aware. Handle local commands without inference, pass CLI commands and skills through normal preflight, and block terminal-only commands before dispatch.
- Add explicit task preflight, dispatch, SSE replay, cancellation and safe resume. Keep the CLI's approval and sandbox controls. Expose only actions the adapter can perform.
- Route task outcomes, requests for approval and local alerts to a notification center. Offer opt-in system tray delivery and quiet hours. Never notify on relay transfers.
- Add confined media and recoverable archives. Limit direct script uploads to loopback. Test `/rename` against isolated native stores and roll back interrupted idle AGY database moves as a group.
- Test refusals before happy paths. Add offline transcription, optional text polishing and device-specific controls last.
- Exercise the real browser on a narrow phone and desktop. Use a synthetic home, workspace and data directory; retain failed cases outside the repo. Never send a real paid request as a test.

## Hand off

Return the local launch command, access method, supported capabilities, tests actually run, skipped platform checks, and exact recovery procedure. Do not display credentials. Do not publish screenshots, expose a port or start a persistent service without explicit approval.
