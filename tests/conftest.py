"""共享 fixtures：sample events、mock subprocess"""

import json
import pytest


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
def reset_seen_events():
    """每个测试前清空全局去重集合"""
    import gateway
    gateway.seen_events.clear()
    yield
    gateway.seen_events.clear()
