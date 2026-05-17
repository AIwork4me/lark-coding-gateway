# Claude Code CLI Notes for Gateway

Source reviewed: <https://code.claude.com/docs/en/cli-reference>

Last reviewed: 2026-05-17

This document captures Claude Code CLI details that matter for `lark-coding-gateway`.
It is not a full copy of the upstream reference. It is the operational subset we need to keep Feishu remote control close to the experience of using Claude Code TUI directly.

## Product Principle

The gateway should be a transparent transport and context hygiene layer:

- Forward the user's natural-language prompt verbatim.
- Avoid rewriting user intent.
- Use Claude Code's native CLI features instead of reimplementing commit, PR, review, CI, MCP, or tool workflows.
- Keep Gateway metadata out of ordinary Feishu replies. Use `!dashboard`, `!logs`, and `!doctor` for control-plane visibility.

## Invocation Modes

Official CLI patterns:

- `claude` starts an interactive TUI session.
- `claude "query"` starts interactive mode with an initial prompt.
- `claude -p "query"` runs a non-interactive SDK-style query and exits.
- `cat file | claude -p "query"` processes piped content.
- `claude -c` continues the most recent conversation in the current directory.
- `claude -r "<session>" "query"` resumes a session by ID or name.

Gateway policy:

- Use non-interactive `--print` for background jobs.
- Prefer `--input-format text` plus stdin for user prompts, especially on Windows and for Chinese text.
- Keep prompt transport separate from CLI flags; user content should not be interpolated into shell strings.
- Use `--output-format json` for stable result parsing. Use `stream-json` only when the product actually needs live token/tool events.

Canonical Gateway Claude job shape:

```powershell
claude --print `
  --input-format text `
  --output-format json `
  --max-turns <N> `
  [--mcp-config <paths...>] `
  [--allowedTools <rules...>] `
  [--resume <claude-session-id> | --name <session-name>]
```

Send the prompt on stdin.

## CWD Matters

The official CLI ties several behaviors to the current directory:

- `--continue` loads the most recent conversation for the current directory.
- `--resume` can include sessions that added the directory via `/add-dir`.
- Project state, prompt history, CLAUDE.md discovery, local settings, hooks, MCP discovery, and Claude's own "what task am I doing?" priors can differ by cwd.
- `--add-dir` grants additional file access, but most `.claude/` configuration is not discovered from those extra directories.

Gateway policy:

- Coding requests run in the selected project cwd.
- Fresh lookup requests such as weather/news/prices should not inherit the coding project cwd or active coding session.
- For this machine, the user's real Claude Code TUI baseline is `C:\Users\43363`; use that cwd for fresh lookup parity.
- Do not treat an empty temp directory as equivalent to TUI. Local testing showed blank cwd can lose useful Claude context and produce worse "I cannot search" answers.

Current interpretation:

> Home cwd is not magic cleanliness. It is the user's actual TUI baseline. Project cwd can pollute non-coding intent; blank cwd can remove too much Claude Code context.

## Tool Flags

Important distinction from the official CLI reference:

- `--allowedTools` lets matching tools run without prompting.
- `--tools` restricts which built-in tools are available.
- `--disallowedTools` removes tools from the model context.

Gateway policy:

- Use `CLAUDE_ALLOWED_TOOLS=WebSearch` to reduce permission friction for non-interactive runs.
- Do not assume `--allowedTools WebSearch` forces a search. It only removes a permission prompt if Claude chooses that tool.
- Avoid `--tools` for ordinary coding jobs unless deliberately sandboxing. It can accidentally remove tools Claude Code expects.
- For read-only quick plan jobs, `--tools ""` is appropriate because the gateway wants planning only.

## Settings And Discovery

Useful CLI flags:

- `--settings <file-or-json>` loads extra settings for one invocation. Provided keys override file-based settings; omitted keys remain inherited.
- `--setting-sources user,project,local` controls which settings sources load.
- `--mcp-config <paths...>` loads MCP server configs.
- `--strict-mcp-config` ignores other MCP configs and uses only the provided ones.
- `claude --help` does not list every supported flag. Absence from help output is not proof a flag is invalid.

Gateway policy:

- Prefer explicit flags for behavior the gateway owns, such as `--output-format json`, `--max-turns`, `--mcp-config`, and `--allowedTools`.
- Avoid `--strict-mcp-config` unless debugging; it can break the user's normal Claude Code environment.
- Do not use `--bare` for normal Claude jobs. It skips hooks, skills, plugins, MCP servers, CLAUDE.md, auto memory, and other discovery that make TUI behavior familiar.
- `--bare` is acceptable for narrow, synthetic jobs where speed and isolation are more important than TUI parity.

## System Prompt Flags

The official CLI exposes four system prompt flags:

- `--append-system-prompt`
- `--append-system-prompt-file`
- `--system-prompt`
- `--system-prompt-file`

Gateway policy:

- Prefer append flags over replacement flags. Appending keeps Claude Code's default tool guidance and coding behavior.
- Use append prompts only for invocation context the TUI already has or the gateway transport necessarily removed.
- Do not append a rewritten user task.

Allowed narrow use in this project:

- Fresh lookup jobs may append a short runtime context: current date, "this is TUI-like Feishu passthrough", use current sources for time-sensitive questions, avoid historical/monthly pages as today facts.
- This is not user prompt rewriting. The user's actual message remains unchanged on stdin.

## Sessions

Useful CLI flags:

- `--continue` resumes the latest conversation in the current directory.
- `--resume <id-or-name>` resumes a specific session.
- `--fork-session` resumes context but creates a new session ID.
- `--session-id <uuid>` pins a session ID.
- `--name <name>` sets a display name and can be used later with resume.
- `--no-session-persistence` prevents saving and later resuming a print-mode session.

Gateway policy:

- Store Claude's returned `session_id` after successful coding jobs.
- Resume by explicit `--resume <session_id>` when the gateway has a clean bound session.
- Do not resume polluted sessions. If session memory includes transient failures such as search permission errors, isolate the next run.
- Do not bind failed non-interactive runs. If Claude returns `error_max_turns` or another structured failure, clear the bound Claude session so the next natural-language request does not silently resume a failed tool-use state.
- Fresh lookup jobs should not update or bind the active coding session.
- Avoid `--continue` in the gateway. It is cwd-dependent and therefore too implicit for remote control.

## Output Handling

Recommended for Gateway:

- `--output-format json` for final answer parsing.
- Parse `result`, `session_id`, structured error fields, and usage/tool metadata. Do not collapse `error_max_turns` into a generic exit-code message.
- Keep raw stdout/stderr in job logs for debugging.
- Feishu quiet replies should send only Claude's answer on success. On failure, include the concise failure reason plus `!logs <id>` and `!retry <id>` so the user can recover from a park bench.
- Convert Markdown source links to visible URLs in quiet replies. Feishu otherwise hides evidence behind link text, which makes source quality harder to inspect on mobile.

When debugging:

- Add `--verbose` or `--output-format stream-json` only for controlled diagnostics.
- `stream-json` can expose more turn-by-turn detail but increases parser and product complexity.

## Windows Notes

Gateway-specific lessons:

- Avoid shell-composed commands for user prompts. Use an argv list and stdin.
- Chinese text works when Python sends valid UTF-8 bytes to Claude stdin.
- Calling `.cmd` with Chinese argv can be fragile. If argv prompt passing is required, verify it separately or call the native executable / Node entrypoint directly.
- Logs can look garbled if decoded with the wrong Windows code page; preserve raw logs and decode defensively.

## Debugging Playbook

For a bad Feishu result:

1. Inspect job row: prompt, notification mode, session id, cwd, status, result.
2. Open the job log and confirm the exact Claude CLI command and cwd.
3. Check whether the prompt on stdin is verbatim.
4. Check `usage.server_tool_use`, `permission_denials`, and `modelUsage`.
5. Re-run the exact command locally with the same cwd.
6. Compare against direct Claude Code TUI from the user's actual TUI cwd.
7. Change one variable at a time: cwd, settings, input transport, output format, system prompt append, tool flags.

For fresh lookup mismatches:

- Compare project cwd, user Home cwd, and blank temp cwd before concluding.
- If project cwd fails and Home succeeds, treat it as project-context pollution.
- If blank temp fails and Home succeeds, do not replace Home with a blank directory. Home may include real TUI state that the user expects.

## Current Gateway Defaults

All natural-language prompt routing goes through one Prompt Policy decision:

- `fresh_lookup`: weather/news/prices/current info.
- `use_session`: whether to attach the active Gateway session.
- `run_cwd`: project cwd for coding, user TUI baseline cwd for fresh lookup.
- `append_system_prompt`: only for narrow TUI-equivalent runtime context.
- `persist_claude_session`: whether to bind returned Claude `session_id`.

Do not add new scattered cwd/session/tool heuristics in `handle_event`, `enqueue_prompt`, or `worker_loop`.
If routing changes, update Prompt Policy first and cover it with a focused test.

Coding jobs:

- cwd: selected project path.
- prompt: original Feishu text on stdin.
- output: JSON.
- session: active clean Claude session when appropriate.

Fresh lookup jobs:

- cwd: user's real TUI baseline (`C:\Users\43363` on this machine).
- prompt: original Feishu text on stdin.
- session: none.
- system prompt: short appended runtime context for current/time-sensitive info.
- reply: quiet final answer with visible source URLs.

Native Claude slash commands:

- Gateway no longer exposes a separate `!plan` command. Planning uses Claude Code's
  native `/plan` surface.
- Slash prompts must never be hidden behind a Gateway session-summary wrapper. If the
  runtime prompt starts with prose and only later contains `/plan`, Claude Code will treat
  it as ordinary text rather than a native command.
- Literal `/plan ...` is not available in Claude Code `--print` mode. To match TUI plan
  mode, map `/plan <goal>` to `<goal>` on stdin and add `--permission-mode plan`.
- `/insights` works as a literal slash prompt in `--print` mode.
- Unsupported slash commands should return Claude Code's own response. Do not emulate a
  command unless Claude CLI has a documented equivalent transport.
- They should use the same quiet reply style as ordinary natural-language messages unless the user explicitly uses a `!` gateway command.
