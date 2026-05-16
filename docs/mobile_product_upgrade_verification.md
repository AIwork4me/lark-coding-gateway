# Mobile Product Upgrade Verification

Date: 2026-05-16

Scope: single-user Feishu mobile control plane for Claude Code running on the office PC.

## Automatic Verification

- `!retry <id>`: covered by tests for cloning failed jobs and rejecting active jobs.
- `!dashboard`: covered by tests for pending approvals, active sessions, failed jobs, and retry recommendations.
- Job completion next actions: covered by tests for failed jobs and `!plan` follow-up suggestions.
- Claude Code session binding: covered by tests for saving Claude `session_id`, using `--resume`, and showing `claude=bound/new` in `!sessions`.
- Native Claude Code slash passthrough: covered by tests for `/plan` and `/insights`.
- Windows startup scripts: covered by `-WhatIf` tests for start, stop, install startup task, and uninstall startup task.
- Full regression: `python -m pytest -q` -> `98 passed`.

## Manual Feishu Verification Todo

1. Send `!doctor`.
   Expected: Worker, Watchdog, SQLite, Feishu event bus, Claude Code, sender allowlist, and project allowlist are all `[ok]`.

2. Send `!help`.
   Expected: the interaction model is shown: plain text and `/xxx` go to Claude Code; `!xxx` is the gateway control namespace.

3. Send `!dashboard`.
   Expected: `Mobile Coding Dashboard`, current project, branch, session, Worker/Watchdog status, workspace summary, recent failed jobs, latest test, and next-step recommendations.

4. Retry an existing failed job, for example `!retry 7`.
   Expected: a new queued job is created with text like `已重试任务 #7，创建任务 #<new_id>`; use `!status <new_id>` and `!logs <new_id>` to inspect it.

5. Verify next-step suggestions.
   After a job succeeds, fails, or is cancelled, the completion reply should include `下一步建议` with commands such as `!retry`, `!logs`, `!doctor`, `!diff`, `!test`, or `!dashboard`.

6. Verify Claude Code session binding.
   Send:
   ```text
   !new-session park-session-smoke
   只回复一句 session smoke ok，不要修改文件
   !sessions
   ```
   Expected: the active session line changes from `claude=new` to `claude=bound` after the first successful Claude job.

7. Verify session resume behavior.
   In the same session, send:
   ```text
   基于刚才的会话，只回复你是否记得上一条任务，不要修改文件
   ```
   Expected: the job runs in the same Claude Code session. The result should be consistent with resumed context.

8. Optional office-PC startup validation.
   In PowerShell:
   ```powershell
   .\scripts\stop_gateway.ps1
   $repo = "C:\path\to\lark-coding-gateway"
   Set-Location $repo
   $env:LARK_ALLOWED_SENDERS="你的 open_id"
   $env:LARK_PROJECTS="gateway=$repo"
   $env:CLAUDE_WORKING_DIR=$repo
   .\scripts\start_gateway.ps1
   ```
   Then send `!doctor` from Feishu.

9. Optional login autostart validation.
   In PowerShell:
   ```powershell
   .\scripts\install_startup_task.ps1
   ```
   Re-login or reboot the office PC, then send `!doctor` from Feishu.
