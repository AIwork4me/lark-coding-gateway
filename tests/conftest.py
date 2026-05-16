"""共享 fixtures：sample events、mock subprocess"""

import json
import pytest
from pathlib import Path


def make_event(
    event_id="evt_001",
    message_id="om_001",
    chat_id="oc_001",
    chat_type="p2p",
    sender_id="ou_user1",
    message_type="text",
    content="hello claude",
):
    return json.dumps({
        "type": "im.message.receive_v1",
        "event_id": event_id,
        "message_id": message_id,
        "chat_id": chat_id,
        "chat_type": chat_type,
        "sender_id": sender_id,
        "message_type": message_type,
        "content": content,
        "create_time": "1715769600000",
    })


@pytest.fixture
def sample_event():
    return make_event()


@pytest.fixture
def sample_event_json():
    return json.loads(make_event())


@pytest.fixture(autouse=True)
def reset_gateway_state(tmp_path, monkeypatch):
    """每个测试使用隔离 SQLite 状态，避免真实飞书 reaction 和跨测试去重。"""
    import gateway
    gateway.stop_worker(timeout=1)
    gateway.STATE_DIR = tmp_path
    gateway.DB_PATH = tmp_path / "gateway.sqlite3"
    gateway.PROJECTS = {"default": str(Path.cwd())}
    gateway.ALLOWED_SENDERS = []
    gateway.CLAUDE_ALLOWED_TOOLS = []
    gateway.CLAUDE_MCP_CONFIGS = []
    monkeypatch.setattr(gateway, "add_reaction", lambda *args, **kwargs: None)
    gateway.seen_events.clear()
    gateway.init_db(recover_running=True)
    yield
    gateway.stop_worker(timeout=1)
    gateway.seen_events.clear()
