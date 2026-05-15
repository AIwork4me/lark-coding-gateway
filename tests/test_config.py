"""测试配置环境变量"""

import os
from unittest.mock import patch


def test_allowed_senders_from_env():
    """LARK_ALLOWED_SENDERS 应解析为列表"""
    with patch.dict(os.environ, {"LARK_ALLOWED_SENDERS": "ou_a,ou_b"}):
        # 需要重新导入以读取新环境变量
        import importlib
        import gateway
        importlib.reload(gateway)
        assert gateway.ALLOWED_SENDERS == ["ou_a", "ou_b"]


def test_allowed_senders_empty():
    """LARK_ALLOWED_SENDERS 未设置时为空列表"""
    with patch.dict(os.environ, {}, clear=True):
        import importlib
        import gateway
        # 移除可能存在的环境变量
        os.environ.pop("LARK_ALLOWED_SENDERS", None)
        importlib.reload(gateway)
        assert gateway.ALLOWED_SENDERS == []


def test_working_dir_default():
    """CLAUDE_WORKING_DIR 默认为当前目录"""
    with patch.dict(os.environ, {}, clear=True):
        os.environ.pop("CLAUDE_WORKING_DIR", None)
        import importlib
        import gateway
        importlib.reload(gateway)
        assert gateway.WORKING_DIR == str(os.path.dirname(os.path.abspath(gateway.__file__)))


def test_working_dir_custom():
    """CLAUDE_WORKING_DIR 可自定义"""
    with patch.dict(os.environ, {"CLAUDE_WORKING_DIR": "/tmp/myproject"}):
        import importlib
        import gateway
        importlib.reload(gateway)
        assert gateway.WORKING_DIR == "/tmp/myproject"


def test_max_turns_default():
    """CLAUDE_MAX_TURNS 默认为 10"""
    with patch.dict(os.environ, {}, clear=True):
        os.environ.pop("CLAUDE_MAX_TURNS", None)
        import importlib
        import gateway
        importlib.reload(gateway)
        assert gateway.MAX_TURNS == 10


def test_max_turns_custom():
    """CLAUDE_MAX_TURNS 可自定义"""
    with patch.dict(os.environ, {"CLAUDE_MAX_TURNS": "20"}):
        import importlib
        import gateway
        importlib.reload(gateway)
        assert gateway.MAX_TURNS == 20


def test_timeout_default():
    """CLAUDE_TIMEOUT 默认为 300"""
    with patch.dict(os.environ, {}, clear=True):
        os.environ.pop("CLAUDE_TIMEOUT", None)
        import importlib
        import gateway
        importlib.reload(gateway)
        assert gateway.TIMEOUT == 300


def test_timeout_custom():
    """CLAUDE_TIMEOUT 可自定义"""
    with patch.dict(os.environ, {"CLAUDE_TIMEOUT": "600"}):
        import importlib
        import gateway
        importlib.reload(gateway)
        assert gateway.TIMEOUT == 600


def test_invalid_max_turns_raises():
    """无效的 CLAUDE_MAX_TURNS 应抛出 ValueError"""
    with patch.dict(os.environ, {"CLAUDE_MAX_TURNS": "abc"}):
        import importlib
        import gateway
        try:
            importlib.reload(gateway)
            assert False, "应抛出 ValueError"
        except ValueError:
            pass  # 预期行为


def test_invalid_timeout_raises():
    """无效的 CLAUDE_TIMEOUT 应抛出 ValueError"""
    with patch.dict(os.environ, {"CLAUDE_TIMEOUT": "xyz"}):
        import importlib
        import gateway
        try:
            importlib.reload(gateway)
            assert False, "应抛出 ValueError"
        except ValueError:
            pass  # 预期行为
