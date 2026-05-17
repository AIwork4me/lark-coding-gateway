# lark-coding-gateway

> Control Claude Code from your phone via Feishu (Lark). No public IP needed.

**Go for a walk. Ship code from the park.**

Send a message to your Feishu bot, and it runs Claude Code on your machine. You get the result back on your phone. Logs and health checks stay in the same chat when you need them.

---

## How It Works

```
 Phone (Feishu)                                   Your Machine
 --------------                                   ------------
 Message ---> Feishu Server --WebSocket--> lark-cli --> gateway.py --> claude -p
                                                                              |
 Reply   <--- Feishu Server <-------------- lark-cli <------------------------+
```

1. You send a message to your Feishu bot from your phone
2. `lark-cli` receives it via WebSocket - **no public IP or server needed**
3. Gateway stores the request as a persistent SQLite job
4. A background worker runs Claude Code in your whitelisted project directory
5. You can check status, read logs, or cancel the job - all from Feishu
6. Result is sent back to your phone as a markdown message

---

## Quick Start

### Prerequisites

| Requirement | Install |
|---|---|
| Feishu (Lark) account | [feishu.cn](https://www.feishu.cn/) or [larksuite.com](https://www.larksuite.com/) |
| Node.js (npm/npx) | [nodejs.org](https://nodejs.org/) |
| Claude Code CLI | [docs.anthropic.com](https://docs.anthropic.com/en/docs/claude-code) |
| Python 3.10+ | [python.org](https://www.python.org/) |

### Step 1 - Install lark-cli

```bash
npx @larksuite/cli@latest install
```

### Step 2 - Create a Feishu App

1. Go to [Feishu Open Platform](https://open.feishu.cn) -> Create Custom App
2. Enable **Bot** capability
3. Add these permissions:
   - `im:message:send_as_bot`
   - `im:message.p2p_msg:readonly`
   - `im:message.reactions:write_only`
   - `im:chat:update` *(optional, for group chats)*
4. Subscribe to event: `im.message.receive_v1`
5. Publish the app

### Step 3 - Authenticate

```bash
lark-cli config init           # Enter App ID and App Secret
lark-cli auth login --domain im --recommend  # Authorize as user
```

Verify auth succeeded and copy your `open_id` (you'll need it in Step 4):

```bash
lark-cli auth status --json
```

Look for `userOpenId` in the output.

### Step 4 - Install and Run Gateway

```bash
git clone https://github.com/AIwork4me/lark-coding-gateway.git
cd lark-coding-gateway
uv pip install -e .
```

Create a `.env` file (or set environment variables):

```bash
# Required: who can send commands to your bot (find your open_id with lark-cli auth status --json)
LARK_ALLOWED_SENDERS="ou_xxxxxxxxxxxxxxxx"

# Required: which directories Claude Code can work in
LARK_PROJECTS="myapp=/home/user/myapp;api=/home/user/api"

# Optional: fallback if LARK_PROJECTS is not set
CLAUDE_WORKING_DIR="/home/user/myapp"
```

> **Tip:** Copy `.env.example` as a starting point - it has every variable with comments.

Then start:

```bash
python gateway.py
```

<details>
<summary>Windows: run as a background service</summary>

```powershell
Copy-Item .env.example .env
notepad .env

.\scripts\start_gateway.ps1     # Start
.\scripts\stop_gateway.ps1      # Stop

# Optional: auto-start when you log in
.\scripts\install_startup_task.ps1
.\scripts\uninstall_startup_task.ps1
```
</details>

### Step 5 - Try It

Open Feishu on your phone, find your bot, and send a message:

```
You: list all TODO comments in the codebase
Bot: Found 3 TODO comments:
     1. auth/login.go:42 - TODO: rate limit retries
     2. api/handler.go:118 - TODO: validate input
     3. db/migrate.go:7 - TODO: add index on created_at
```

For long-running work, use gateway commands when you want control-plane details:

```
You: !dashboard
Bot: Mobile Coding Dashboard
     Project: app (/home/user/my-app)
     Worker: running / Watchdog: running
     Latest job: #1 succeeded "list all TODO comments..."
```

You can also use Claude Code slash commands:

```
You: /plan refactor the auth module
Bot: Proposed plan:
     1. Map current auth entry points
     2. Extract shared token validation
     3. Add regression tests before changing handlers
```

**That's it.** You're now controlling Claude Code from your phone.

---

## Interaction Rules

The gateway uses a simple prefix convention:

| What you send | What happens | Example |
|---|---|---|
| Plain text | Forwarded to Claude Code | `fix the login timeout bug` |
| `/xxx` | Handled as a Claude Code native command | `/plan`, `/insights` |
| `!xxx` | Gateway control command | `!dashboard`, `!doctor` |

**Context is automatic.** The gateway decides whether to carry your coding session's memory or start fresh:
- Coding prompts (e.g. `continue fixing the bug`) keep your active session context
- Fresh lookups (e.g. `what's the weather`, `search for X`) run without stale session memory
- Temporary failures (permission errors, empty results) are not saved as long-term memory

You don't need to think about context management. Just send the message.

---

## Typical Workflow

Here's what a real coding session looks like from your phone:

```
You: fix the login timeout bug - users are getting 504 after 30s
Bot: Added a 10s context timeout to the login handler and a retry
     with exponential backoff. Changed files:
     - auth/login.go
     - auth/login_test.go

You: !test
Bot: Created job #2 (test) in `app`

     [20 seconds later]

Bot: Job #2 succeeded.
     All 24 tests passed.

You: commit and push this fix
Bot: Committed as a1b2c3f "fix: add timeout and retry to login handler"
     Pushed to origin/main.
```

**Tips:**
- Use `!dashboard` anytime to see your current state at a glance
- Use `!diff` before committing to review what changed
- Use `/plan <goal>` when you want Claude Code to plan before coding

---

## Gateway Commands

| Command | What it does |
|---|---|
| `!help` | Show all gateway commands and interaction rules |
| `!dashboard` | Mobile control dashboard - current jobs, project, worker, and worktree |
| `!doctor` | Health check: gateway, Feishu, worker, DB, projects, Claude CLI |
| `!cancel [id]` | Cancel a running or queued job; omit id to cancel the latest active job |
| `!diff` | Git status and diff summary |
| `!test` | Auto-detect and run tests |
| `!logs <id>` | Tail of a job's log output |
| `!retry <id>` | Re-run a failed or cancelled job |

---

## Configuration

All settings are environment variables (put them in `.env` or export them):

### Core

| Variable | Description | Default |
|---|---|---|
| `LARK_ALLOWED_SENDERS` | Allowed sender open_id (comma-separated) | Allow all |
| `LARK_PROJECTS` | Whitelisted projects: `name=path;name2=path2` | `default=$CLAUDE_WORKING_DIR` |
| `CLAUDE_WORKING_DIR` | Fallback working directory | Current directory |

### Claude Code

| Variable | Description | Default |
|---|---|---|
| `CLAUDE_MAX_TURNS` | Max agentic turns per request | `20` |
| `CLAUDE_TIMEOUT` | Timeout per request (seconds) | `300` |
| `CLAUDE_MCP_CONFIGS` | MCP config file(s) for Claude Code (`;` or `,` separated) | Empty |
| `CLAUDE_ALLOWED_TOOLS` | Pre-allowed tools for non-interactive runs (e.g. `WebSearch`) | Empty |

### Gateway Internals

| Variable | Description | Default |
|---|---|---|
| `LARK_GATEWAY_DB` | SQLite database path | `.lark_gateway/gateway.sqlite3` |
| `LARK_GATEWAY_STATE_DIR` | State directory for DB and logs | `.lark_gateway/` |
| `LARK_GATEWAY_WATCHDOG_INTERVAL` | Health-check interval (seconds) | `30` |
| `LARK_GATEWAY_WATCHDOG_FAILURE_THRESHOLD` | Consecutive failures before auto-restart | `2` |

---

## Security

- **Set `LARK_ALLOWED_SENDERS`** to restrict who can control your Claude Code
- **Set `LARK_PROJECTS`** to restrict which directories Claude can operate on
- Only P2P (private) messages are processed - group messages are ignored
- Event deduplication prevents duplicate execution after retries
- Idempotent message replies prevent spam
- Jobs, logs, sessions, and state survive gateway restarts (persisted in SQLite)
- Custom shell commands are not part of the Gateway control surface; ask Claude Code in natural language when you need repository-specific commands
- Cancellation kills the full process tree so no orphaned child processes remain

---

## FAQ

### Message is garbled on Windows

The gateway auto-detects UTF-8/GBK encoding. If you see garbled text, make sure you're on the latest version.

### Only the first line of reply is shown

Fixed. The gateway bypasses Windows `cmd.exe` to preserve newlines.

### How do I find my open_id?

```bash
lark-cli auth status --json
```

Look for `userOpenId` in the output.

### Claude Code can search in TUI, but not through Feishu

The gateway runs Claude Code as a non-interactive `--print` subprocess from your project directory. If `claude mcp list` in that directory doesn't show your MCP server:

1. Set `CLAUDE_MCP_CONFIGS` to point to the same MCP config file you use in TUI
2. If Claude's built-in `WebSearch` gets permission-denied, set `CLAUDE_ALLOWED_TOOLS=WebSearch`
3. Restart the gateway

After that, fresh lookup prompts (weather, news, etc.) work automatically - no new session needed.

---

## Product Boundary

The gateway is a **mobile control plane**, not a workflow engine. It does not implement its own commit, PR, CI, or code-review flow. Just ask Claude Code in natural language, or send native slash commands. Claude Code handles the repository's own workflows, permissions, hooks, skills, MCP servers, GitHub CLI, and GitHub Actions.

Normal use should feel like **messaging a capable teammate**: send the request, and the gateway decides whether to carry session context, isolate fresh lookups, or ignore stale failures.

For MCP and search, the gateway passes through Claude Code's own config via `CLAUDE_MCP_CONFIGS` and `CLAUDE_ALLOWED_TOOLS`, keeping MCP ownership inside Claude Code while matching your trusted CLI setup.

Operational notes for gateway maintainers: [`docs/claude_code_cli_gateway_notes.md`](docs/claude_code_cli_gateway_notes.md).

---

## Architecture

```
gateway.py               Main entry point (~3000 lines)
  |-- _resolve_lark_cmd()   Resolve lark-cli path (bypass cmd.exe on Windows)
  |-- _decode_bytes()       Auto-detect UTF-8/GBK encoding
  |-- init_db()             Persistent SQLite state
  |-- handle_command()      Feishu command router (!-prefixed)
  |-- handle_event()        Process incoming Feishu events
  |-- enqueue_prompt()      Classify prompt and create job
  |-- create_job()          Persistent background job creation
  |-- start_worker()        Background Claude worker thread
  |-- call_claude()         Invoke Claude Code CLI
  |-- create_session()      Rolling context sessions
  |-- send_reply()          Send markdown reply via lark-cli
  `-- main()                Event loop: lark-cli subprocess lifecycle

tests/
  |-- test_integration.py   End-to-end mock tests
  |-- test_handle_event.py  Event processing tests (dedup, whitelist)
  |-- test_commands.py      Gateway command tests
  |-- test_call_claude.py   Claude invocation tests
  |-- test_send_reply.py    Reply mechanism tests
  |-- test_main.py          Main loop and subprocess tests
  |-- test_config.py        Environment variable tests
  `-- test_worker_cancel.py Worker cancellation tests
```

## License

[MIT](LICENSE)
