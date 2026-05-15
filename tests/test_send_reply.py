"""测试 send_reply()"""

import json
from unittest.mock import patch


def test_send_reply_uses_markdown():
    """应使用 --markdown 参数"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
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
        gateway.send_reply("om_002", text)

        cmd = mock_run.call_args[0][0]
        idx = cmd.index("--markdown")
        assert "第一行" in cmd[idx + 1]
        assert "第三行" in cmd[idx + 1]


def test_send_reply_idempotency():
    """idempotency-key 应等于 r- + message_id"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        gateway.send_reply("om_003", "test")

        cmd = mock_run.call_args[0][0]
        key_idx = cmd.index("--idempotency-key")
        assert cmd[key_idx + 1] == "r-om_003"


def test_send_reply_includes_bot_identity():
    """应包含 --as bot"""
    with patch("gateway.subprocess.run") as mock_run:
        import gateway
        gateway.send_reply("om_004", "test")

        cmd = mock_run.call_args[0][0]
        assert "--as" in cmd
        assert "bot" in cmd


def test_send_reply_exception_no_crash():
    """subprocess 异常不应导致崩溃"""
    with patch("gateway.subprocess.run", side_effect=Exception("boom")):
        import gateway
        gateway.send_reply("om_005", "test")
