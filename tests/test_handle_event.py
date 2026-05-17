"""Tests for handle_event()."""

from unittest.mock import patch

from tests.conftest import make_event


def test_valid_event_processed():
    """Plain p2p text should queue quietly and keep the prompt verbatim."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        gateway.handle_event(make_event(content="do something"))

        mock_reply.assert_not_called()
        jobs = gateway.list_recent_jobs("ou_user1")
        assert len(jobs) == 1
        assert jobs[0]["prompt"] == "do something"
        assert jobs[0]["status"] == "queued"
        assert jobs[0]["notification_mode"] == "quiet"


def test_invalid_json_ignored():
    """Invalid JSON should be ignored silently."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        gateway.handle_event("not valid json {{{")
        mock_reply.assert_not_called()


def test_dedup_same_event_id():
    """The same event_id should only be processed once."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        evt = make_event(event_id="evt_dup")
        gateway.handle_event(evt)
        gateway.handle_event(evt)

        mock_reply.assert_not_called()
        assert len(gateway.list_recent_jobs("ou_user1")) == 1


def test_different_event_ids_processed():
    """Different event_id values should create distinct jobs."""
    with patch("gateway.send_reply"):
        import gateway

        gateway.handle_event(make_event(event_id="evt_001"))
        gateway.handle_event(make_event(event_id="evt_002"))

        assert len(gateway.list_recent_jobs("ou_user1")) == 2


def test_interactive_message_ignored():
    """Interactive card messages should be ignored."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        gateway.handle_event(make_event(message_type="interactive", content='{"action":"click"}'))
        mock_reply.assert_not_called()


def test_group_message_ignored():
    """Group chat messages should be ignored."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        gateway.handle_event(make_event(chat_type="group"))
        mock_reply.assert_not_called()


def test_empty_content_ignored():
    """Blank content should be ignored."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        gateway.handle_event(make_event(content="   "))
        mock_reply.assert_not_called()


def test_whitespace_content_ignored():
    """Whitespace-only content should be ignored."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        gateway.handle_event(make_event(content="\t\n "))
        mock_reply.assert_not_called()


def test_whitelist_allowed():
    """Allowed senders should be accepted without a creation reply."""
    with patch("gateway.send_reply") as mock_reply:
        import gateway

        original = gateway.ALLOWED_SENDERS
        gateway.ALLOWED_SENDERS = ["ou_user1"]
        try:
            gateway.handle_event(make_event(sender_id="ou_user1"))
            mock_reply.assert_not_called()
            assert len(gateway.list_recent_jobs("ou_user1")) == 1
        finally:
            gateway.ALLOWED_SENDERS = original


def test_whitelist_blocked():
    """Blocked senders should receive an unauthorized reply."""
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
    """An empty allowlist should allow all senders."""
    with patch("gateway.send_reply"):
        import gateway

        gateway.ALLOWED_SENDERS = []
        gateway.handle_event(make_event(sender_id="ou_anyone"))
        assert len(gateway.list_recent_jobs("ou_anyone")) == 1


def test_format_job_completion_truncates_long_result():
    """Verbose completion should truncate oversized results."""
    long_result = "A" * 5000
    import gateway

    job_id = gateway.create_job("ou_user1", "om_001", "task", "default", gateway.PROJECTS["default"])
    gateway.update_job(job_id, status="succeeded", result=long_result)

    sent_text = gateway.format_job_completion(job_id)
    assert len(sent_text) < 4500
    assert "已截断" in sent_text


def test_format_tui_completion_returns_only_result():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_001",
        "请只回复四个字：中文正常",
        "default",
        gateway.PROJECTS["default"],
        notification_mode="quiet",
    )
    gateway.update_job(job_id, status="succeeded", result="中文正常")

    assert gateway.format_tui_completion(job_id) == "中文正常"


def test_format_tui_completion_exposes_markdown_source_urls():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_001",
        "weather",
        "default",
        gateway.PROJECTS["default"],
        notification_mode="quiet",
    )
    gateway.update_job(
        job_id,
        status="succeeded",
        result="Sources:\n- [CMA](https://weather.cma.cn/web/weather/58367.html)",
    )

    assert gateway.format_tui_completion(job_id) == "Sources:\n- https://weather.cma.cn/web/weather/58367.html"


def test_format_tui_completion_failed_job_has_recovery_commands():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_001",
        "optimize readme",
        "default",
        gateway.PROJECTS["default"],
        notification_mode="quiet",
    )
    gateway.update_job(job_id, status="failed", result="Claude Code 达到最大轮数（20），任务可能已部分执行但尚未完成。")

    text = gateway.format_tui_completion(job_id)

    assert "达到最大轮数" in text
    assert f"!logs {job_id}" in text
    assert f"!retry {job_id}" in text


def test_worker_quiet_job_sends_only_result():
    import gateway

    gateway.create_job(
        "ou_user1",
        "om_001",
        "请只回复四个字：中文正常",
        "default",
        gateway.PROJECTS["default"],
        notification_mode="quiet",
    )
    replies = []

    def fake_run_job_payload(job, cancel_event):
        gateway._worker_stop.set()
        return "中文正常", True

    def track_reply(message_id, text, use_markdown=True, **kwargs):
        replies.append(text)
        return True

    gateway._worker_stop.clear()
    try:
        with patch("gateway.run_job_payload", side_effect=fake_run_job_payload), patch(
            "gateway.send_reply", side_effect=track_reply
        ):
            gateway.worker_loop()
    finally:
        gateway._worker_stop.clear()

    assert replies == ["中文正常"]


def test_call_order_ack_then_quiet_queue():
    """Plain text should acknowledge with a reaction only before the final answer."""
    call_order = []

    def track_reply(message_id, text, use_markdown=True, **kwargs):
        call_order.append("reply")

    def track_reaction(*args, **kwargs):
        call_order.append("reaction")

    with patch("gateway.send_reply", side_effect=track_reply), patch(
        "gateway.add_reaction", side_effect=track_reaction
    ):
        import gateway

        gateway.handle_event(make_event())

        assert call_order == ["reaction"]
