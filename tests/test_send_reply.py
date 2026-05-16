"""测试 send_reply()"""

import json
from unittest.mock import patch


def test_send_reply_uses_markdown():
    """应使用 --markdown 参数"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        mock_run.return_value.returncode = 0
        gateway.send_reply("om_001", "hello world")

        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert "--markdown" in cmd
        idx = cmd.index("--markdown")
        assert cmd[idx + 1] == "hello world"


def test_send_reply_multiline_content():
    """多行文本应通过 --markdown 传递"""
    text = "第一行\n\n第二行\n第三行"
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        mock_run.return_value.returncode = 0
        gateway.send_reply("om_002", text)

        cmd = mock_run.call_args[0][0]
        idx = cmd.index("--markdown")
        assert "第一行" in cmd[idx + 1]
        assert "第三行" in cmd[idx + 1]


def test_send_reply_idempotency():
    """idempotency-key 应等于 r- + message_id"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        mock_run.return_value.returncode = 0
        gateway.send_reply("om_003", "test")

        cmd = mock_run.call_args[0][0]
        key_idx = cmd.index("--idempotency-key")
        assert cmd[key_idx + 1] == "r-om_003"


def test_send_reply_includes_bot_identity():
    """应包含 --as bot"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        mock_run.return_value.returncode = 0
        gateway.send_reply("om_004", "test")

        cmd = mock_run.call_args[0][0]
        assert "--as" in cmd
        assert "bot" in cmd


def test_send_reply_exception_no_crash():
    """subprocess 异常不应导致崩溃"""
    with patch("gateway.subprocess.run", side_effect=Exception("boom")):
        import gateway
        gateway.send_reply("om_005", "test")


def test_send_reply_plain_text_flag():
    """use_markdown=False 时应使用 --text 参数"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        mock_run.return_value.returncode = 0
        gateway.send_reply("om_006", "plain", use_markdown=False)

        cmd = mock_run.call_args[0][0]
        assert "--text" in cmd
        assert "--markdown" not in cmd


def test_send_reply_markdown_fallback_to_text():
    """markdown 被飞书拒绝时应降级为 text 重试"""
    import gateway
    from unittest.mock import MagicMock

    failed = MagicMock()
    failed.returncode = 1
    failed.stdout = ""
    failed.stderr = "field validation failed"
    ok = MagicMock()
    ok.returncode = 0
    ok.stdout = "{}"
    ok.stderr = ""

    with patch("gateway.subprocess.run", side_effect=[failed, ok]) as mock_run:
        assert gateway.send_reply("om_007", "maybe *bad* markdown") is True

    first = mock_run.call_args_list[0][0][0]
    second = mock_run.call_args_list[1][0][0]
    assert "--markdown" in first
    assert "--text" in second


def test_send_reply_shortens_long_idempotency_key():
    """真实 Feishu uuid 太长会 field validation failed，应统一压短。"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        mock_run.return_value.returncode = 0
        long_message_id = "om_" + "x" * 80
        gateway.send_reply(long_message_id, "ok", idempotency_key="cmd-new-session-" + long_message_id)

        cmd = mock_run.call_args[0][0]
        key = cmd[cmd.index("--idempotency-key") + 1]
        assert len(key) <= 48
        assert key.startswith("cmd-new-session")
