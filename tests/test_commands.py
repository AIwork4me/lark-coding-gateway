"""测试第一阶段命令路由：项目、状态、取消、显式运行。"""

from unittest.mock import patch

from tests.conftest import make_event


def test_project_command_switches_active_project(tmp_path):
    import gateway

    gateway.PROJECTS = {
        "default": str(tmp_path / "default"),
        "api": str(tmp_path / "api"),
    }
    gateway.init_db()

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!project api"))

    assert gateway.get_active_project("ou_user1")[0] == "api"
    assert "已切换到项目 `api`" in mock_reply.call_args[0][1]


def test_projects_command_lists_whitelist(tmp_path):
    import gateway

    gateway.PROJECTS = {
        "default": str(tmp_path / "default"),
        "web": str(tmp_path / "web"),
    }
    gateway.init_db()

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!projects"))

    sent = mock_reply.call_args[0][1]
    assert "`default`" in sent
    assert "`web`" in sent


def test_status_command_shows_job_detail():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_001", "build feature", "default", gateway.PROJECTS["default"])

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content=f"!status {job_id}"))

    sent = mock_reply.call_args[0][1]
    assert f"任务 #{job_id}" in sent
    assert "build feature" in sent


def test_status_does_not_requeue_running_job():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_001", "running task", "default", gateway.PROJECTS["default"])
    gateway.update_job(job_id, status="running")

    gateway.format_status("ou_user1")

    assert gateway.get_job(job_id)["status"] == "running"


def test_cancel_command_cancels_queued_job():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_001", "slow task", "default", gateway.PROJECTS["default"])

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content=f"!cancel {job_id}"))

    assert "已从队列中取消" in mock_reply.call_args[0][1]
    assert gateway.get_job(job_id)["status"] == "cancelled"


def test_run_command_queues_prompt():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!run implement queue"))

    assert "已创建任务 #1" in mock_reply.call_args[0][1]
    job = gateway.list_recent_jobs("ou_user1")[0]
    assert job["prompt"] == "implement queue"
    assert job["status"] == "queued"


def test_run_command_replies_before_job_is_queueable():
    import gateway

    def inspect_job_during_reply(*args, **kwargs):
        job = gateway.list_recent_jobs("ou_user1", 1)[0]
        assert job["status"] == "created"
        return True

    with patch("gateway.send_reply", side_effect=inspect_job_during_reply):
        gateway.handle_event(make_event(content="!run implement safely"))

    assert gateway.list_recent_jobs("ou_user1", 1)[0]["status"] == "queued"


def test_slash_command_is_forwarded_to_claude_code():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="/plan"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "claude"
    assert job["prompt"] == "/plan"
    assert "已创建任务" in mock_reply.call_args[0][1]


def test_unknown_bang_command_does_not_create_claude_job():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!unknown"))

    assert "未知网关命令 `!unknown`" in mock_reply.call_args[0][1]
    assert gateway.list_recent_jobs("ou_user1") == []
