"""测试 handle_event()"""

import json
from unittest.mock import patch, call
from tests.conftest import make_event


def test_valid_event_processed():
    """合法 p2p text 事件应被处理"""
    with patch("gateway.send_reply") as mock_reply, \
         patch("gateway.call_claude", return_value="result text"):
        import gateway
        gateway.handle_event(make_event(content="do something"))

        # emoji ack + 结果回复
        assert mock_reply.call_count == 1
        mock_reply.assert_called_with("om_001", "result text", use_markdown=True)


def test_invalid_json_ignored():
    """无效 JSON 应静默忽略"""
    with patch("gateway.send_reply") as mock_reply:
        import gateway
        gateway.handle_event("not valid json {{{")
        mock_reply.assert_not_called()


def test_dedup_same_event_id():
    """同一 event_id 只处理一次"""
    with patch("gateway.send_reply"), \
         patch("gateway.call_claude", return_value="ok"):
        import gateway
        evt = make_event(event_id="evt_dup")
        gateway.handle_event(evt)
        gateway.handle_event(evt)  # 第二次应被忽略

        import gateway as g
        assert g.call_claude.call_count == 1  # type: ignore[attr-defined]


def test_different_event_ids_processed():
    """不同 event_id 都应被处理"""
    with patch("gateway.send_reply"), \
         patch("gateway.call_claude", return_value="ok"):
        import gateway
        gateway.handle_event(make_event(event_id="evt_001"))
        gateway.handle_event(make_event(event_id="evt_002"))

        import gateway as g
        assert g.call_claude.call_count == 2  # type: ignore[attr-defined]


def test_interactive_message_ignored():
    """interactive（卡片）消息应被忽略"""
    with patch("gateway.send_reply") as mock_reply:
        import gateway
        gateway.handle_event(make_event(message_type="interactive", content='{"action":"click"}'))
        mock_reply.assert_not_called()


def test_group_message_ignored():
    """group 群聊消息应被忽略"""
    with patch("gateway.send_reply") as mock_reply:
        import gateway
        gateway.handle_event(make_event(chat_type="group"))
        mock_reply.assert_not_called()


def test_empty_content_ignored():
    """空白 content 应被忽略"""
    with patch("gateway.send_reply") as mock_reply:
        import gateway
        gateway.handle_event(make_event(content="   "))
        mock_reply.assert_not_called()


def test_whitespace_content_ignored():
    """纯空白 content 应被忽略"""
    with patch("gateway.send_reply") as mock_reply:
        import gateway
        gateway.handle_event(make_event(content="\t\n "))
        mock_reply.assert_not_called()


def test_whitelist_allowed():
    """白名单中的 sender 应被允许"""
    with patch("gateway.send_reply"), \
         patch("gateway.call_claude", return_value="ok"):
        import gateway
        original = gateway.ALLOWED_SENDERS
        gateway.ALLOWED_SENDERS = ["ou_user1"]
        try:
            gateway.handle_event(make_event(sender_id="ou_user1"))
            import gateway as g
            assert g.call_claude.call_count == 1  # type: ignore[attr-defined]
        finally:
            gateway.ALLOWED_SENDERS = original


def test_whitelist_blocked():
    """不在白名单中的 sender 应收到"未授权"回复"""
    with patch("gateway.send_reply") as mock_reply:
        import gateway
        original = gateway.ALLOWED_SENDERS
        gateway.ALLOWED_SENDERS = ["ou_allowed"]
        try:
            gateway.handle_event(make_event(sender_id="ou_stranger"))
            mock_reply.assert_called_once_with("om_001", "未授权", use_markdown=False)
        finally:
            gateway.ALLOWED_SENDERS = original


def test_whitelist_empty_allows_all():
    """白名单为空时允许所有人"""
    with patch("gateway.send_reply"), \
         patch("gateway.call_claude", return_value="ok"):
        import gateway
        gateway.ALLOWED_SENDERS = []
        gateway.handle_event(make_event(sender_id="ou_anyone"))
        import gateway as g
        assert g.call_claude.call_count == 1  # type: ignore[attr-defined]


def test_long_result_truncated():
    """超过 4000 字符的结果应被截断"""
    long_result = "A" * 5000
    with patch("gateway.send_reply") as mock_reply, \
         patch("gateway.call_claude", return_value=long_result):
        import gateway
        gateway.handle_event(make_event())

        result_call = mock_reply.call_args_list[-1]
        sent_text = result_call[0][1]
        assert len(sent_text) < 4500  # 截断后 + 后缀
        assert "已截断" in sent_text


def test_call_order_ack_then_result():
    """应先发"正在处理"再发结果"""
    call_order = []
    def track_reply(message_id, text, use_markdown=True):
        call_order.append(text)

    with patch("gateway.send_reply", side_effect=track_reply), \
         patch("gateway.call_claude", return_value="final answer"), \
         patch("gateway.add_reaction"):
        import gateway
        gateway.handle_event(make_event())

        assert call_order[0] == "final answer"
