# Stage 2-4 Feishu Verification Plan

Run these from the Feishu mobile bot after the gateway is started on the office PC.
Use project `gateway` unless another project has been whitelisted with `LARK_PROJECTS`.

## Stage 2: Daily Mobile Control

1. Send `!dashboard`
   - Expect: active project, branch, worker status, active jobs, pending approvals.
2. Send `!doctor`
   - Expect: worker, SQLite, Feishu event bus, Claude Code, sender allowlist, and project allowlist checks.
3. Send `!new-session park-dev`
   - Expect: a new session id and confirmation that it is active. No silent success.
4. Send `!sessions`
   - Expect: `park-dev` marked as the active session.
5. Send `/plan`
   - Expect: a Claude Code job is created with `/plan` preserved as the prompt.
6. Send `!plan 只读分析 gateway.py 的命令路由，输出下一步改进计划，不要修改文件`
   - Expect: a gateway quick-plan job is created and should finish within the shorter plan timeout.
7. Send `!diff`
   - Expect: git branch, short status, unstaged diff stat, staged diff stat. Line-ending warnings such as `LF will be replaced by CRLF` should not appear.
8. Send `!test`
   - Expect: a background test job. For this repo it should auto-detect `python -m pytest -q`.

## Stage 3: Approval And Safety

1. Send `!test python -m pytest -q`
   - Expect: a pending approval, not an immediate job.
2. Send `!approvals`
   - Expect: the pending custom test approval.
3. Send `!reject <approval-id>`
   - Expect: approval becomes rejected and no job is created.
4. Send a long read-only natural-language job, then `!cancel <job-id>`
   - Expect: the job reaches `cancelled`, not stuck in `cancelling`.

## Stage 4: Production Workflow

1. Send `!morning`
   - Expect: recent jobs and recent audit entries, with long prompts compacted to one readable line.
2. Send `只读总结当前改动，并说明应如何按项目原生流程提交 PR，不要修改文件`
   - Expect: a Claude Code job. Commit, PR, CI, and code review should be handled by Claude Code / GitHub native workflows, not gateway-specific commands.

## Evidence To Capture

For each failed item, capture:

- The command sent in Feishu.
- The bot reply.
- The gateway stderr tail from `.lark_gateway/gateway.stderr.log`.
- The relevant job log from `.lark_gateway/jobs/job-<id>.log`.
