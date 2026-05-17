"""集成测试: lark-cli 子进程协议 + 端到端链路验证"""

import json
from unittest.mock import patch, MagicMock
from tests.conftest import make_event


# ── 子进程协议测试 ────────────────────────────────────


def test_event_cmd_format():
    """lark-cli 命令应正确配置"""
    import gateway
    assert len(gateway.LARK_CLI) > 0


def test_simulated_lark_cli_ready_marker():
    """模拟 lark-cli 输出 ready 标记后进入主循环"""
    event_line = make_event(content="hello") + "\n"
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stderr = iter(["[event] ready event_key=im.message.receive_v1\n"])
    proc.stdout = iter([event_line])
    proc.wait.return_value = 0

    with patch("gateway.subprocess.Popen", return_value=proc), \
         patch("gateway.handle_event") as mock_handle, \
         patch("sys.exit"):
        import gateway
        gateway.main()
        mock_handle.assert_called_once()
        assert "evt_001" in str(mock_handle.call_args)


def test_simulated_lark_cli_multiple_events():
    """模拟 lark-cli 输出多条事件"""
    events = [
        make_event(event_id=f"evt_{i}", content=f"msg {i}") + "\n"
        for i in range(3)
    ]
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stderr = iter(["[event] ready event_key=im.message.receive_v1\n"])
    proc.stdout = iter(events)
    proc.wait.return_value = 0

    with patch("gateway.subprocess.Popen", return_value=proc), \
         patch("gateway.handle_event") as mock_handle, \
         patch("sys.exit"):
        import gateway
        gateway.main()
        assert mock_handle.call_count == 3


def test_simulated_stdin_eof_triggers_shutdown():
    """stdout EOF 后应正常退出"""
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stderr = iter(["[event] ready event_key=im.message.receive_v1\n"])
    proc.stdout = iter([])  # 立即 EOF
    proc.wait.return_value = 0

    with patch("gateway.subprocess.Popen", return_value=proc):
        import gateway
        gateway.main()
        proc.wait.assert_called()


def test_simulated_error_on_startup():
    """模拟 lark-cli 启动失败"""
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stderr = iter(["Error: authentication required\n"])
    proc.stdout = iter([])
    proc.kill = MagicMock()

    with patch("gateway.subprocess.Popen", return_value=proc), \
         patch("sys.exit") as mock_exit:
        import gateway
        gateway.main()
        proc.kill.assert_called()
        mock_exit.assert_called_with(1)


# ── 端到端 mock 流程 ─────────────────────────────────


def test_e2e_mock_full_flow():
    """模拟完整流程：事件 → 入队 → worker 执行 → 回复"""
    import gateway
    gateway.ALLOWED_SENDERS = []

    event = make_event(content="list files")

    claude_output = json.dumps([
        {"type": "assistant", "message": {"content": "Reading directory..."}},
        {"type": "result", "result": "Found 5 files:\n- main.go\n- go.mod"},
    ])

    reply_calls = []
    def track_reply(message_id, text, use_markdown=True, **kwargs):
        reply_calls.append({"message_id": message_id, "text": text, "markdown": use_markdown})

    with patch("gateway.send_reply", side_effect=track_reply):
        gateway.handle_event(event)

    jobs = gateway.list_recent_jobs("ou_user1")
    assert len(jobs) == 1
    assert jobs[0]["prompt"] == "list files"
    assert jobs[0]["status"] == "queued"
    assert jobs[0]["notification_mode"] == "quiet"
    assert reply_calls == []

    proc = MagicMock()
    stdin = MagicMock()
    proc.stdin = stdin
    proc.poll.side_effect = [0]
    proc.communicate.return_value = (claude_output, "")
    proc.returncode = 0

    with patch("gateway.subprocess.Popen", return_value=proc) as mock_popen, \
         patch("gateway.send_reply", side_effect=track_reply):
        job = gateway.claim_next_job()
        cancel_event = MagicMock()
        cancel_event.is_set.return_value = False
        result, ok = gateway.run_claude_for_job(job, cancel_event)

    cmd = mock_popen.call_args[0][0]
    assert "--print" in cmd
    assert "--input-format" in cmd
    stdin.write.assert_called_once_with(b"list files")
    stdin.close.assert_called_once()
    assert ok is True
    assert "main.go" in result


def test_e2e_mock_unauthorized():
    """模拟未授权用户"""
    import gateway
    gateway.ALLOWED_SENDERS = ["ou_admin"]

    event = make_event(sender_id="ou_stranger", content="hack")

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(event)
        mock_reply.assert_called_once_with("om_001", "未授权", use_markdown=False)


def test_e2e_mock_claude_error():
    """模拟 Claude Code job 返回错误"""
    import gateway
    job_id = gateway.create_job("ou_user1", "om_001", "bad command", "default", gateway.PROJECTS["default"])
    job = gateway.claim_next_job()

    proc = MagicMock()
    proc.poll.side_effect = [0]
    proc.communicate.return_value = ("", "Error: permission denied")
    proc.returncode = 1

    cancel_event = MagicMock()
    cancel_event.is_set.return_value = False
    with patch("gateway.subprocess.Popen", return_value=proc):
        result, ok = gateway.run_claude_for_job(job, cancel_event)

    assert job_id == job["id"]
    assert ok is False
    assert "执行失败" in result
    assert "permission denied" in result
