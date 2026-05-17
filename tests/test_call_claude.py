"""测试 call_claude()"""

import subprocess
from unittest.mock import patch, MagicMock


def test_call_claude_json_list_output():
    """Claude 返回 JSON 列表时应提取 assistant/result 文本"""
    json_output = '[{"type":"assistant","message":{"content":"hello"}},{"type":"result","result":"done"}]'
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = json_output
    mock_result.stderr = ""

    with patch("gateway.subprocess.run", return_value=mock_result):
        import gateway
        out = gateway.call_claude("test prompt")
        assert "hello" in out
        assert "done" in out


def test_call_claude_json_dict_output():
    """Claude 返回 JSON 对象时转为字符串"""
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = '{"text": "hello world"}'
    mock_result.stderr = ""

    with patch("gateway.subprocess.run", return_value=mock_result):
        import gateway
        out = gateway.call_claude("test")
        assert "hello world" in out


def test_call_claude_plain_text_output():
    """Claude 返回非 JSON 纯文本时直接返回"""
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = "just plain text output"
    mock_result.stderr = ""

    with patch("gateway.subprocess.run", return_value=mock_result):
        import gateway
        out = gateway.call_claude("test")
        assert out == "just plain text output"


def test_call_claude_empty_output():
    """Claude 无输出时返回提示"""
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = ""
    mock_result.stderr = ""

    with patch("gateway.subprocess.run", return_value=mock_result):
        import gateway
        out = gateway.call_claude("test")
        assert "无输出" in out


def test_call_claude_error_returncode():
    """Claude 返回错误码时返回错误信息"""
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stderr = "some error detail here"

    with patch("gateway.subprocess.run", return_value=mock_result):
        import gateway
        out = gateway.call_claude("test")
        assert "执行失败" in out
        assert "some error detail here" in out


def test_parse_claude_json_error_max_turns_with_empty_stderr():
    import gateway

    stdout = (
        '{"type":"result","subtype":"error_max_turns","is_error":true,'
        '"terminal_reason":"max_turns","errors":["Reached maximum number of turns (10)"]}'
    )

    out = gateway._parse_claude_output(1, stdout, "")

    assert "达到最大轮数" in out
    assert "Reached maximum number of turns" in out
    assert "执行出错" not in out


def test_call_claude_timeout():
    """Claude 超时时返回超时提示"""
    with patch("gateway.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="claude", timeout=300)):
        import gateway
        out = gateway.call_claude("test")
        assert "超时" in out


def test_call_claude_passes_cwd():
    """应将 WORKING_DIR 作为 cwd 传递"""
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = "ok"
    mock_result.stderr = ""

    with patch("gateway.subprocess.run", return_value=mock_result) as mock_run:
        import gateway
        gateway.call_claude("test")
        _, kwargs = mock_run.call_args
        assert kwargs["cwd"] == gateway.WORKING_DIR


def test_call_claude_passes_max_turns():
    """应将 MAX_TURNS 传递给 claude CLI"""
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = "ok"
    mock_result.stderr = ""

    with patch("gateway.subprocess.run", return_value=mock_result) as mock_run:
        import gateway
        gateway.call_claude("test")
        cmd = mock_run.call_args[0][0]
        assert "--max-turns" in cmd
        turns_idx = cmd.index("--max-turns")
        assert cmd[turns_idx + 1] == str(gateway.MAX_TURNS)


def test_call_claude_passes_prompt():
    """应将 prompt 传递给 claude -p"""
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = "ok"
    mock_result.stderr = ""

    with patch("gateway.subprocess.run", return_value=mock_result) as mock_run:
        import gateway
        gateway.call_claude("my custom prompt")
        cmd = mock_run.call_args[0][0]
        assert "-p" in cmd
        p_idx = cmd.index("-p")
        assert cmd[p_idx + 1] == "my custom prompt"
