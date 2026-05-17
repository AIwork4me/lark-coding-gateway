"""Tests for the small Gateway command surface."""

from unittest.mock import patch

from tests.conftest import make_event


def test_help_lists_only_core_gateway_commands():
    import gateway

    text = gateway.format_help()

    for command in ("!dashboard", "!doctor", "!cancel", "!diff", "!test", "!logs", "!retry"):
        assert command in text

    for removed in (
        "!status",
        "!project",
        "!projects",
        "!sessions",
        "!new-session",
        "!session",
        "!close-session",
        "!approvals",
        "!approve",
        "!reject",
        "!plan",
        "!morning",
    ):
        assert removed not in text


def test_removed_bang_commands_are_not_routed():
    import gateway

    removed_commands = [
        "!status",
        "!project api",
        "!projects",
        "!sessions",
        "!new-session feature-x",
        "!session feature-x",
        "!close-session",
        "!approvals",
        "!approve 1",
        "!reject 1",
        "!plan inspect router",
        "!run implement queue",
        "!new implement queue",
        "!morning",
        "!h",
        "!dash",
    ]

    with patch("gateway.send_reply") as mock_reply:
        for index, command in enumerate(removed_commands):
            gateway.handle_event(make_event(event_id=f"removed-{index}", message_id=f"m-{index}", content=command))

    assert gateway.list_recent_jobs("ou_user1") == []
    assert mock_reply.call_count == len(removed_commands)
    for call in mock_reply.call_args_list:
        assert "未知网关命令" in call.args[1]


def test_cancel_command_cancels_queued_job():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_001", "slow task", "default", gateway.PROJECTS["default"])

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content=f"!cancel {job_id}"))

    assert "已从队列中取消" in mock_reply.call_args[0][1]
    assert gateway.get_job(job_id)["status"] == "cancelled"


def test_test_command_with_arg_does_not_create_custom_approval():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!test npm run slow"))

    assert gateway.list_recent_jobs("ou_user1") == []
    assert "只运行自动识别" in mock_reply.call_args[0][1]


def test_slash_command_is_forwarded_to_claude_code():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="/plan"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "claude"
    assert job["prompt"] == "/plan"
    assert job["status"] == "queued"
    assert job["notification_mode"] == "quiet"
    mock_reply.assert_not_called()


def test_unknown_bang_command_does_not_create_claude_job():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!unknown"))

    assert "未知网关命令 `!unknown`" in mock_reply.call_args[0][1]
    assert gateway.list_recent_jobs("ou_user1") == []
