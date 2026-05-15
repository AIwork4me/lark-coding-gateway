"""
lark-coding-gateway: 飞书远程控制 Coding Agent 的网关

在手机上通过飞书机器人遥控电脑上的 Claude Code。
无需公网 IP，通过 lark-cli WebSocket 接收飞书消息。
"""

import json
import logging
import shutil
import subprocess
import sys
import signal
import os
import threading
from datetime import datetime
from pathlib import Path

# ── 日志 ──────────────────────────────────────────────

LOG_FILE = Path(__file__).parent / "gateway.log"

log = logging.getLogger("gateway")
log.setLevel(logging.DEBUG)
_fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_fh)

# ── 配置 ──────────────────────────────────────────────

ALLOWED_SENDERS: list[str] = os.environ.get("LARK_ALLOWED_SENDERS", "").split(",") if os.environ.get("LARK_ALLOWED_SENDERS") else []
WORKING_DIR: str = os.environ.get("CLAUDE_WORKING_DIR", str(Path.cwd()))
MAX_TURNS: int = int(os.environ.get("CLAUDE_MAX_TURNS", "10"))
TIMEOUT: int = int(os.environ.get("CLAUDE_TIMEOUT", "300"))


def _resolve_lark_cmd() -> list[str]:
    """Windows 上直接用 node 调用 lark-cli 的 run.js，绕过 cmd.exe 参数解析"""
    if sys.platform == "win32":
        for suffix in [".CMD", ".cmd", ""]:
            p = shutil.which("lark-cli" + suffix)
            if p:
                npm_dir = Path(p).parent
                run_js = npm_dir / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
                if run_js.exists():
                    return ["node", str(run_js)]
                return [p]
    return ["lark-cli"]


def _resolve_cmd(name: str) -> list[str]:
    if sys.platform == "win32":
        for suffix in [".CMD", ".cmd", ""]:
            p = shutil.which(name + suffix)
            if p:
                return [p]
    return [name]


LARK_CLI = _resolve_lark_cmd()
CLAUDE_CLI = _resolve_cmd("claude")

# ── 编码工具 ──────────────────────────────────────────

def _decode_bytes(data: bytes | str) -> str:
    """尝试 UTF-8，失败则用 GBK，再失败则 replace。兼容 str 输入"""
    if isinstance(data, str):
        return data
    for enc in ("utf-8", "gbk", "cp936", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


# ── 事件处理 ──────────────────────────────────────────

seen_events: set[str] = set()


def _run_lark(args: list[str], input_text: str | None = None) -> subprocess.CompletedProcess:
    """执行 lark-cli 命令，处理 Windows 编码"""
    cmd = LARK_CLI + args
    return subprocess.run(cmd, capture_output=True, timeout=30, input=input_text)


def add_reaction(message_id: str, emoji: str = "THUMBSUP") -> None:
    """给消息添加 emoji 表情回复"""
    try:
        r = _run_lark([
            "im", "reactions", "create",
            "--params", json.dumps({"message_id": message_id}),
            "--data", json.dumps({"reaction_type": {"emoji_type": emoji}}),
            "--as", "bot",
        ])
        if r.returncode != 0:
            print(f"[warn] reaction failed: {_decode_bytes(r.stderr).strip()}", file=sys.stderr)
    except Exception as e:
        print(f"[warn] reaction failed: {e}", file=sys.stderr)


def send_reply(message_id: str, text: str, use_markdown: bool = True) -> bool:
    cmd_args = [
        "im", "+messages-reply",
        "--message-id", message_id,
        "--as", "bot",
        "--markdown", text,
        "--idempotency-key", "r-" + message_id,
    ]
    log.info("SEND_REPLY text_len=%d", len(text))
    try:
        r = _run_lark(cmd_args)
        stdout_text = _decode_bytes(r.stdout).strip()
        stderr_text = _decode_bytes(r.stderr).strip()
        log.info("SEND_REPLY rc=%d stdout=%s", r.returncode, stdout_text[:200])
        if r.returncode != 0:
            print(f"[error] reply failed (rc={r.returncode}): {stderr_text}", file=sys.stderr)
            return False
        print(f"[info] reply sent ok", file=sys.stderr)
        return True
    except Exception as e:
        log.error("SEND_REPLY exception=%s", e)
        print(f"[error] reply failed: {e}", file=sys.stderr)
        return False


def call_claude(prompt: str) -> str:
    cmd = CLAUDE_CLI + [
        "-p", prompt,
        "--output-format", "json",
        "--max-turns", str(MAX_TURNS),
    ]
    log.info("CLAUDE prompt=%s", prompt[:200])
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT, cwd=WORKING_DIR)
        stdout = _decode_bytes(r.stdout).strip()
        stderr = _decode_bytes(r.stderr).strip()
        log.info("CLAUDE rc=%d stdout_len=%d", r.returncode, len(stdout))
        if stderr:
            log.debug("CLAUDE stderr=%s", stderr[:500])
        if r.returncode != 0:
            return f"Claude Code 执行出错:\n```\n{stderr[-2000:]}\n```"

        if not stdout:
            return "Claude Code 无输出"

        try:
            data = json.loads(stdout)
            if isinstance(data, list):
                texts = []
                for item in data:
                    if item.get("type") == "assistant":
                        texts.append(item.get("message", {}).get("content", ""))
                    elif item.get("type") == "result":
                        texts.append(item.get("result", ""))
                result = "\n".join(texts) if texts else stdout[-4000:]
                log.info("CLAUDE parsed=list result_len=%d", len(result))
                return result
            elif isinstance(data, dict):
                result_text = data.get("result", str(data))
                log.info("CLAUDE parsed=dict result_len=%d", len(result_text))
                return result_text
            return str(data)
        except json.JSONDecodeError:
            log.info("CLAUDE json_decode_error, returning raw")
            return stdout[-4000:]

    except subprocess.TimeoutExpired:
        return f"Claude Code 执行超时（{TIMEOUT}秒），任务可能仍在后台运行"


def handle_event(raw_line: bytes) -> None:
    line = _decode_bytes(raw_line).strip()
    log.info("EVENT raw_bytes_len=%d decoded=%s", len(raw_line), line[:300])
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        print(f"[warn] invalid json: {line[:200]}", file=sys.stderr)
        return

    event_id = event.get("event_id", "")
    message_id = event.get("message_id", "")
    chat_type = event.get("chat_type", "")
    sender_id = event.get("sender_id", "")
    content = event.get("content", "")
    message_type = event.get("message_type", "")

    if event_id in seen_events:
        return
    seen_events.add(event_id)

    if message_type == "interactive":
        return
    if chat_type != "p2p":
        return
    if ALLOWED_SENDERS and sender_id not in ALLOWED_SENDERS:
        send_reply(message_id, "未授权", use_markdown=False)
        return
    if not content.strip():
        return

    print(f"[info] received: {content[:100]}", file=sys.stderr)

    # 用 emoji 表情回复确认收到
    add_reaction(message_id, "OK")

    # 调用 Claude Code
    result = call_claude(content)

    if len(result) > 4000:
        result = result[:4000] + "\n\n... (输出过长，已截断)"

    print(f"[info] sending reply ({len(result)} chars)", file=sys.stderr)
    send_reply(message_id, result, use_markdown=True)


# ── 主循环 ────────────────────────────────────────────

def main() -> None:
    print(f"lark-coding-gateway starting...", file=sys.stderr)
    print(f"  lark_cli:    {' '.join(LARK_CLI)}", file=sys.stderr)
    print(f"  claude_cli:  {' '.join(CLAUDE_CLI)}", file=sys.stderr)
    print(f"  working_dir: {WORKING_DIR}", file=sys.stderr)
    print(f"  max_turns:   {MAX_TURNS}", file=sys.stderr)
    print(f"  timeout:     {TIMEOUT}s", file=sys.stderr)
    print(f"  allowed:     {ALLOWED_SENDERS or '(any)'}", file=sys.stderr)

    proc = subprocess.Popen(
        LARK_CLI + ["event", "consume", "im.message.receive_v1", "--as", "bot"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    def shutdown(signum, frame):
        print("\n[info] shutting down...", file=sys.stderr)
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=10)
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # 读 stderr 等待 ready（bytes 模式）
    ready = False
    for raw_line in proc.stderr:
        line = _decode_bytes(raw_line).strip()
        print(f"[lark-cli] {line}", file=sys.stderr)
        if "ready event_key=im.message.receive_v1" in line:
            ready = True
            break
        if "Error:" in line:
            print(f"[error] lark-cli failed: {line}", file=sys.stderr)
            proc.kill()
            sys.exit(1)

    if not ready:
        print("[error] never received ready marker", file=sys.stderr)
        proc.kill()
        sys.exit(1)

    print("[info] gateway ready - waiting for messages...", file=sys.stderr)

    def drain_stderr():
        for raw_line in proc.stderr:
            print(f"[lark-cli] {_decode_bytes(raw_line).strip()}", file=sys.stderr)
    threading.Thread(target=drain_stderr, daemon=True).start()

    # 主循环：bytes 模式读取，手动解码
    for raw_line in proc.stdout:
        if raw_line.strip():
            handle_event(raw_line)

    proc.wait()
    print("[info] lark-cli exited", file=sys.stderr)


if __name__ == "__main__":
    main()
