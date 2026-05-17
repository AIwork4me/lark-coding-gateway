# Mobile Product Upgrade Verification

Date: 2026-05-17

Scope: single-user Feishu mobile control plane for Claude Code running on the office PC.

## Automatic Verification

- Core command surface: `!help`, `!dashboard`, `!doctor`, `!cancel`, `!diff`, `!test`, `!logs`, and `!retry`.
- Removed Gateway commands: tests assert `!status`, `!plan`, project switching, session management, approval commands, `!run`, and `!morning` return unknown-command replies and do not create jobs.
- TUI-like quiet replies: ordinary natural-language jobs send only the final Claude Code answer.
- Context hygiene: fresh lookup prompts do not attach active coding sessions, do not resume polluted Claude sessions, and use a TUI-like cwd/prompt policy.
- Native Claude Code slash handling: `/plan` maps to CLI plan mode and `/insights` remains literal slash input.
- Recovery UX: failed quiet jobs point to `!logs <id>` and `!retry <id>`.
- Windows startup scripts: covered by `-WhatIf` tests for start, stop, install startup task, and uninstall startup task.

## Manual Feishu Verification Todo

1. Send `!help`.
   Expected: only `!dashboard`, `!doctor`, `!cancel`, `!diff`, `!test`, `!logs`, and `!retry` are listed.

2. Send `!dashboard`.
   Expected: current project, branch, Worker/Watchdog status, workspace summary, active jobs, recent failures, latest test, and next-step recommendations. It should not show session-management or approval concepts.

3. Send `!doctor`.
   Expected: Worker, Watchdog, SQLite, Feishu event bus, Claude Code, sender allowlist, and project allowlist are all `[ok]`.

4. Send a removed command such as `!plan read README`.
   Expected: unknown Gateway command. No job should be created.

5. Send `!test npm run slow`.
   Expected: no custom command job and no approval flow. The reply should explain that `!test` only runs auto-detected tests.

6. Send:
   ```text
   请只回复四个字：中文正常
   ```
   Expected: Feishu should only receive `中文正常`.

7. Send:
   ```text
   /plan 阅读 README，提出一个让新用户更容易上手的最小改进建议。不要修改文件。
   ```
   Expected: Claude Code plan-mode behavior, quiet final reply, no Gateway job metadata.

8. Send:
   ```text
   今天上海天气怎么样？请给出官方来源链接。
   ```
   Expected: fresh lookup should not inherit coding-session memory or selected project context, and should return current weather with visible source URLs when search is configured.

9. Retry an existing failed job with `!retry <id>`.
   Expected: a new queued job is created. Use `!dashboard` and `!logs <new_id>` to inspect it.

10. Optional office-PC startup validation.
   In PowerShell:
   ```powershell
   .\scripts\stop_gateway.ps1
   .\scripts\start_gateway.ps1
   ```
   Then send `!doctor` from Feishu.
