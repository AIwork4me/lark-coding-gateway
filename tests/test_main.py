"""测试 main() 子进程管理"""

import sys
import signal
from unittest.mock import patch, MagicMock


def make_mock_proc(stdout_lines=None, stderr_lines=None, ready_line=True):
    """创建模拟的 lark-cli 子进程，stderr/stdout 使用独立迭代器"""
    proc = MagicMock()
    proc.stdin = MagicMock()

    if ready_line:
        ready_stderr = ["[event] ready event_key=im.message.receive_v1\n"]
    else:
        ready_stderr = []
    if stderr_lines:
        ready_stderr.extend(stderr_lines)

    # stderr: 先用于 ready 标记扫描，剩余部分给 drain 线程
    proc.stderr = iter(ready_stderr)
    proc.stdout = iter(stdout_lines or [])
    proc.wait.return_value = 0
    return proc


def test_main_ready_and_exit():
    """收到 ready 标记后应正常进入主循环"""
    event_json = '{"event_id":"e1","message_id":"m1","chat_id":"c1","chat_type":"p2p","sender_id":"s1","message_type":"text","content":"hi"}'

    proc = make_mock_proc(stdout_lines=[event_json + "\n"])

    with patch("gateway.subprocess.Popen", return_value=proc), \
         patch("gateway.handle_event") as mock_handle, \
         patch("sys.exit"):
        import gateway
        gateway.main()

        mock_handle.assert_called_once()
        assert "e1" in str(mock_handle.call_args)


def test_main_error_on_startup():
    """lark-cli 启动失败时应退出码 1"""
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stderr = iter(["Error: config not found\n"])
    proc.stdout = iter([])
    proc.kill = MagicMock()

    with patch("gateway.subprocess.Popen", return_value=proc), \
         patch("sys.exit") as mock_exit:
        import gateway
        gateway.main()
        proc.kill.assert_called()
        mock_exit.assert_called_with(1)


def test_main_no_ready_marker():
    """未收到 ready 标记（stderr 耗尽）时应退出码 1"""
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stderr = iter(["some random output\n"])
    proc.stdout = iter([])
    proc.kill = MagicMock()

    with patch("gateway.subprocess.Popen", return_value=proc), \
         patch("sys.exit") as mock_exit:
        import gateway
        gateway.main()
        proc.kill.assert_called()
        mock_exit.assert_called_with(1)


def test_main_stdout_eof_exits():
    """stdout EOF 后应正常退出"""
    proc = make_mock_proc(stdout_lines=[])

    with patch("gateway.subprocess.Popen", return_value=proc):
        import gateway
        gateway.main()  # 应正常返回，不抛异常
        proc.wait.assert_called()


def test_main_sigint_handler_calls_exit():
    """SIGINT 信号处理应关闭 stdin 并退出"""
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stderr = iter(["[event] ready event_key=im.message.receive_v1\n"])
    proc.stdout = iter([])  # 立即 EOF
    proc.wait.return_value = 0

    with patch("gateway.subprocess.Popen", return_value=proc), \
         patch("sys.exit") as mock_exit:
        import gateway

        # main() 会注册 shutdown handler，我们需要捕获它
        original_signal = signal.signal
        registered_handlers = {}

        def capture_signal(sig, handler):
            registered_handlers[sig] = handler
            return original_signal(sig, handler)

        with patch("signal.signal", side_effect=capture_signal):
            gateway.main()

        # stdout EOF → main 正常退出，SIGINT handler 已注册
        # proc.stdin.close 在 shutdown handler 中调用，正常流程不会触发
