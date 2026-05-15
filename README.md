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
3. Gateway forwards it to Claude Code running on your computer
4. Claude executes the task (read code, edit files, run tests)
5. Result is sent back to your phone as a rich markdown message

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
git clone https://github.com/yourname/lark-coding-gateway.git
cd lark-coding-gateway
pip install -e .

# Set environment variables
export LARK_ALLOWED_SENDERS="ou_your_open_id"    # Your Feishu open_id
export CLAUDE_WORKING_DIR="/path/to/your/project" # Where Claude works

# Start gateway
python gateway.py
```

### Step 5: Use It

Open Feishu on your phone, find your bot, and send a message:

```
You: list all TODO comments in the Go files
Bot: Found 5 TODO comments: ...
```

## Configuration

| Variable | Description | Default |
|----------|-------------|---------|
| `LARK_ALLOWED_SENDERS` | Allowed sender open_id (comma-separated) | Allow all |
| `CLAUDE_WORKING_DIR` | Claude Code working directory | Current directory |
| `CLAUDE_MAX_TURNS` | Max agentic turns per request | 10 |
| `CLAUDE_TIMEOUT` | Timeout per request (seconds) | 300 |

## Special Commands

| Command | Description |
|---------|-------------|
| `/new` | Start a new Claude session |
| `/status` | Show gateway status |
| `/project <path>` | Change working directory |

## Security

- **Set `LARK_ALLOWED_SENDERS`** to restrict who can control your Claude Code
- Only P2P (private) messages are processed; group messages are ignored
- Event deduplication prevents duplicate execution
- Idempotent message replies prevent spam

## FAQ

### Message is garbled on Windows

This project handles Windows encoding (GBK/UTF-8) automatically. If you see garbled text, ensure you're using the latest version.

### Only first line of reply is shown

Fixed in current version. The gateway bypasses Windows `cmd.exe` to preserve newlines in Claude's output.

### How to find my open_id?

Run `lark-cli auth status --json` and look for `userOpenId` in the output.

## Architecture

```
gateway.py               Main entry point
  ├── _resolve_lark_cmd()   Resolve lark-cli path (bypass cmd.exe on Windows)
  ├── _decode_bytes()       Auto-detect UTF-8/GBK encoding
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
