# lark-coding-gateway

> Control Claude Code from your phone via Feishu (Lark) bot. No public IP needed.

Go for a walk. Ship code from the park.

## How It Works

```
Phone Feishu ──WebSocket──► lark-cli event consume ──► gateway.py ──► claude -p
                                                                        │
Phone Feishu ◄── Feishu Server ◄── lark-cli +messages-reply ◄───────────┘
```

1. You send a message to your Feishu bot from your phone
2. `lark-cli` receives it via WebSocket (no public IP needed)
3. Gateway stores the request as a persistent SQLite job
4. A background worker runs Claude Code in the selected whitelisted project
5. You can check status, read logs, or cancel the job from Feishu
6. Result is sent back to your phone as a markdown message

## Quick Start

### Prerequisites

- [Node.js](https://nodejs.org/) (npm/npx)
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) installed and configured
- Python 3.10+

### Step 1: Install lark-cli

```bash
npx @larksuite/cli@latest install
```

### Step 2: Create a Feishu App

1. Go to [Feishu Open Platform](https://open.feishu.cn) → Create Custom App
2. Enable **Bot** capability
3. Add permissions:
   - `im:message:send_as_bot`
   - `im:message.p2p_msg:readonly`
   - `im:message.reactions:write_only`
   - `im:chat:update` (optional, for group chats)
4. Subscribe to event: `im.message.receive_v1`
5. Publish the app

### Step 3: Configure Authentication

```bash
lark-cli config init          # Enter App ID and App Secret
lark-cli auth login --domain im --recommend  # Authorize as user
```

### Step 4: Install and Run Gateway

```bash
git clone https://github.com/AIwork4me/lark-coding-gateway.git
cd lark-coding-gateway
pip install -e .

# Set environment variables
export LARK_ALLOWED_SENDERS="ou_your_open_id"    # Your Feishu open_id
export LARK_PROJECTS="app=/path/to/app;api=/path/to/api" # Whitelisted projects
export CLAUDE_WORKING_DIR="/path/to/your/project"        # Fallback default project

# Start gateway
python gateway.py
```

On Windows, the gateway can be managed as a quiet background process:

```powershell
Copy-Item .env.example .env
notepad .env

.\scripts\start_gateway.ps1
.\scripts\stop_gateway.ps1

# Optional: start automatically when you log in to the office PC
.\scripts\install_startup_task.ps1
.\scripts\uninstall_startup_task.ps1
```

### Step 5: Use It

Open Feishu on your phone, find your bot, and send a message:

```
You: list all TODO comments in the Go files
Bot: Created job #1 in project `app`

You: !status 1
Bot: Job #1 is running...

You: /plan
Bot: Created job #2 in project `app`
```

Interaction model:

- Plain text goes to Claude Code.
- `/xxx` goes to Claude Code unchanged, so native Claude Code commands such as `/plan` and `/insights` work from Feishu.
- `!xxx` is reserved for gateway control commands.

## Configuration

| Variable | Description | Default |
|----------|-------------|---------|
| `LARK_ALLOWED_SENDERS` | Allowed sender open_id (comma-separated) | Allow all |
| `LARK_PROJECTS` | Whitelisted projects, formatted as `name=path;name2=path2` | `default=$CLAUDE_WORKING_DIR` |
| `CLAUDE_WORKING_DIR` | Claude Code working directory | Current directory |
| `CLAUDE_MAX_TURNS` | Max agentic turns per request | 10 |
| `CLAUDE_TIMEOUT` | Timeout per request (seconds) | 300 |
| `CLAUDE_MCP_CONFIGS` | Optional Claude Code MCP config file(s), separated by `;` or `,` | Empty |
| `CLAUDE_ALLOWED_TOOLS` | Optional tools allowed in non-interactive Claude Code runs, e.g. `WebSearch` | Empty |
| `CLAUDE_PLAN_MAX_TURNS` | Max turns for optional `!plan` quick-plan jobs | 1 |
| `CLAUDE_PLAN_TIMEOUT` | Timeout for optional `!plan` quick-plan jobs (seconds) | 120 |
| `CLAUDE_PLAN_CONTEXT_MAX_CHARS` | Read-only context budget preloaded for optional `!plan` | 18000 |
| `LARK_GATEWAY_DB` | SQLite database path | `.lark_gateway/gateway.sqlite3` |
| `LARK_GATEWAY_STATE_DIR` | State directory for DB and job logs | `.lark_gateway/` |
| `LARK_GATEWAY_WATCHDOG_INTERVAL` | Health-check interval for worker and Feishu event consumer | 30 |
| `LARK_GATEWAY_WATCHDOG_FAILURE_THRESHOLD` | Consecutive event bus failures before restarting the consumer | 2 |

## Gateway Commands

| Command | Description |
|---------|-------------|
| `!help` | Show available gateway commands and interaction rules |
| `!dashboard` | Show mobile control dashboard |
| `!status [id]` | Show gateway status or one job |
| `!logs <id>` | Show the tail of a job log |
| `!cancel [id]` | Cancel a queued/running job |
| `!retry <id>` | Clone and rerun a failed or cancelled core job |
| `!test [command]` | Run auto-detected tests; custom command requires approval |
| `!doctor` | Check gateway, Feishu event bus, worker, DB, projects, and Claude CLI health |
| `!sessions` | List project sessions |
| `!new-session <name>` | Create and activate a Claude Code-backed session |
| `!session <id\|name>` | Switch active session |
| `!close-session` | Close current session |
| `!diff` | Show git status and diff stat |
| `!projects` | List whitelisted projects |
| `!project <name>` | Switch active project |
| `!approvals` | List pending approvals |
| `!approve <id>` | Approve a pending action |
| `!reject <id>` | Reject a pending action |
| `!plan <prompt>` | Optional gateway quick-plan; native Claude Code `/plan` is sent with `/plan` |

## Security

- **Set `LARK_ALLOWED_SENDERS`** to restrict who can control your Claude Code
- **Set `LARK_PROJECTS`** to restrict which repositories Claude can operate on
- Only P2P (private) messages are processed; group messages are ignored
- Event deduplication is persisted in SQLite to prevent duplicate execution after retries
- Idempotent message replies prevent spam
- Jobs, logs, active project, and event IDs survive gateway restarts
- Custom shell test commands are approval-gated through `!approve` / `!reject`
- Runtime cancellation kills the process tree on Windows so wrapper commands cannot leave child processes behind

## Product Boundary

The gateway intentionally does not implement its own commit, PR, CI, or code-review workflow.
Send natural language or native Claude Code slash commands to ask Claude Code to follow the repository's native workflow, permissions, hooks, skills, MCP servers, GitHub CLI, or GitHub Actions.
The gateway owns the mobile control plane: Feishu ingress, persistent jobs, approvals, logs, cancellation, project allowlists, and concise status reporting.

For MCP/search, the gateway does not manage servers itself. It launches Claude Code in `--print` mode and can pass through Claude Code's own config/permission flags via `CLAUDE_MCP_CONFIGS` and `CLAUDE_ALLOWED_TOOLS`. This keeps MCP ownership inside Claude Code while making mobile runs match your trusted CLI setup.

## FAQ

### Message is garbled on Windows

This project handles Windows encoding (GBK/UTF-8) automatically. If you see garbled text, ensure you're using the latest version.

### Only first line of reply is shown

Fixed in current version. The gateway bypasses Windows `cmd.exe` to preserve newlines in Claude's output.

### How to find my open_id?

Run `lark-cli auth status --json` and look for `userOpenId` in the output.

### Claude Code can search in TUI, but not through Feishu

The gateway runs Claude Code as a non-interactive `--print` subprocess from the selected project directory. If `claude mcp list` in that directory does not show your search MCP server, configure the same project/user MCP source or set `CLAUDE_MCP_CONFIGS` to the config file path. If Claude tries built-in `WebSearch` and the log shows `permission_denials`, set `CLAUDE_ALLOWED_TOOLS=WebSearch` and restart the gateway.

## Architecture

```
gateway.py               Main entry point
  ├── _resolve_lark_cmd()   Resolve lark-cli path (bypass cmd.exe on Windows)
  ├── _decode_bytes()       Auto-detect UTF-8/GBK encoding
  ├── init_db()             Persistent SQLite state
  ├── handle_command()      Feishu command router
  ├── create_job()          Persistent background job creation
  ├── start_worker()        Background Claude worker
  ├── create_session()      Rolling context sessions
  ├── create_approval()     Approval-gated actions
  ├── add_reaction()        Send emoji reaction (acknowledgment)
  ├── send_reply()          Send markdown reply via lark-cli
  ├── call_claude()         Invoke Claude Code CLI
  ├── handle_event()        Process incoming Feishu event
  └── main()                Event loop: lark-cli subprocess lifecycle

tests/
  ├── test_send_reply.py    Reply mechanism tests
  ├── test_call_claude.py   Claude invocation tests
  ├── test_handle_event.py  Event processing tests (dedup, whitelist, etc.)
  ├── test_main.py           Main loop and subprocess tests
  ├── test_config.py         Environment variable tests
  └── test_integration.py   End-to-end mock tests
```

## License

[MIT](LICENSE)
