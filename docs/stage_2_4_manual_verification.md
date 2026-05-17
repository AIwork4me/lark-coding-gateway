# Feishu Gateway Manual Verification

Run these from the Feishu mobile bot after the gateway is started on the office PC.
Use project `gateway` unless another project has been whitelisted with `LARK_PROJECTS`.

## Core Gateway Commands

1. Send `!help`.
   - Expect: only the core commands are listed: `!dashboard`, `!doctor`, `!cancel`, `!diff`, `!test`, `!logs`, and `!retry`.
   - Removed commands such as `!status`, `!plan`, `!sessions`, `!project`, `!approve`, and `!morning` must not appear.

2. Send `!dashboard`.
   - Expect: current project, branch, Worker/Watchdog status, worktree summary, active jobs, recent failures, latest test, and concise next-step recommendations.
   - It should not expose session management or approval concepts.

3. Send `!doctor`.
   - Expect: Worker, Watchdog, SQLite, Feishu event bus, Claude Code, sender allowlist, and project allowlist checks.

4. Send `!diff`.
   - Expect: git branch, short status, unstaged diff stat, staged diff stat.
   - Line-ending warnings such as `LF will be replaced by CRLF` should not appear.

5. Send `!test`.
   - Expect: a background test job using the auto-detected project test command.

6. Send `!test npm run slow`.
   - Expect: no approval is created and no custom command job is queued.
   - The reply should say `!test` only runs auto-detected tests and custom commands should be requested in natural language.

## Claude Code Experience

1. Send a plain natural-language request.
   - Expect: one quiet final reply, without task-created/task-started/task-succeeded wrappers.

2. Send `/plan read README and suggest one smallest onboarding improvement`.
   - Expect: Claude Code plan-mode behavior through the CLI equivalent path.
   - The reply should be quiet and should not mention Gateway job metadata.

3. Send `/insights`.
   - Expect: Claude Code handles it as a native slash command when supported by the CLI.

4. Send `!plan read README`.
   - Expect: unknown Gateway command. Users should use `/plan`.

## Recovery Commands

1. Retry an existing failed job with `!retry <id>`.
   - Expect: a new queued job is created. Use `!dashboard` and `!logs <new_id>` to inspect it.

2. Start a long-running task, then send `!cancel <id>` or `!cancel`.
   - Expect: the job reaches `cancelled`, not stuck in `cancelling`.

3. Send `!logs <id>`.
   - Expect: tail of the job log, including the Claude command, cwd, prompt, stdout, and stderr when available.

## Evidence To Capture

For each failed item, capture:

- The command sent in Feishu.
- The bot reply.
- The gateway stderr tail from `.lark_gateway/gateway.stderr.log`.
- The relevant job log from `.lark_gateway/jobs/job-<id>.log`.
