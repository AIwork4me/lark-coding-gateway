"""阶段 2-4：会话、审批、diff/test/报告工作流。"""

import json
import sys
import threading
from pathlib import Path
from unittest.mock import patch

from tests.conftest import make_event


class FakeStdin:
    def __init__(self):
        self.data = b""
        self.closed = False

    def write(self, data):
        self.data += data

    def close(self):
        self.closed = True


def test_session_commands_create_switch_and_close():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(event_id="s1", message_id="m1", content="!new-session feature-x"))
        gateway.handle_event(make_event(event_id="s2", message_id="m2", content="!sessions"))

    active = gateway.get_active_session("ou_user1")
    assert active["name"] == "feature-x"
    assert "`feature-x`" in mock_reply.call_args_list[-1][0][1]
    assert "[active]" in mock_reply.call_args_list[-1][0][1]
    assert mock_reply.call_args_list[0].kwargs["use_markdown"] is False

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(event_id="s3", message_id="m3", content="!close-session"))

    assert "已关闭会话" in mock_reply.call_args[0][1]
    assert gateway.get_active_session("ou_user1") is None


def test_session_summary_is_added_to_claude_prompt():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "deep-work")
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "implement next step",
        "default",
        gateway.PROJECTS["default"],
        session_id=session_id,
    )
    gateway.update_session_from_job(job_id, "previous result summary")
    job = gateway.get_job(job_id)

    prompt = gateway.build_claude_prompt(job)

    assert "deep-work" in prompt
    assert "previous result summary" in prompt
    assert "implement next step" in prompt


def test_diff_command_returns_git_summary():
    import gateway

    with patch("gateway.git_diff_summary", return_value="diff summary") as mock_diff, \
         patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!diff"))

    mock_diff.assert_called_once()
    assert mock_reply.call_args[0][1] == "diff summary"


def test_git_diff_summary_filters_line_ending_warnings(tmp_path):
    import gateway

    warning = "warning: in the working copy of 'gateway.py', LF will be replaced by CRLF the next time Git touches it"
    with patch(
        "gateway.run_readonly_command",
        side_effect=[
            (0, " M gateway.py\n", ""),
            (0, "gateway.py | 1 +\n", warning),
            (0, "", warning),
            (0, "docs/verification.md\nscripts/start_gateway.ps1\n", ""),
            (0, "master\n", ""),
        ],
    ):
        text = gateway.git_diff_summary(str(tmp_path))

    assert "LF will be replaced by CRLF" not in text
    assert "gateway.py | 1 +" in text
    assert "新增文件" in text
    assert "docs/verification.md" in text


def test_test_command_auto_detects_and_queues_job(tmp_path):
    import gateway

    (tmp_path / "tests").mkdir()
    gateway.PROJECTS = {"default": str(tmp_path)}
    gateway.init_db()

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!test"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "test"
    assert json.loads(job["command"]) == [sys.executable, "-m", "pytest", "-q"]
    assert "已创建任务" in mock_reply.call_args[0][1]


def test_custom_test_requires_approval():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!test npm run slow"))

    approvals = gateway.list_pending_approvals("ou_user1")
    assert len(approvals) == 1
    assert approvals[0]["action"] == "custom_test"
    assert "需要审批" in mock_reply.call_args[0][1]
    assert gateway.list_recent_jobs("ou_user1") == []


def test_approve_custom_test_creates_test_job():
    import gateway

    approval_id = gateway.create_approval(
        "ou_user1",
        "om_1",
        "default",
        "custom_test",
        {"command": [sys.executable, "-c", "print('ok')"]},
    )

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content=f"!approve {approval_id}"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "test"
    assert json.loads(job["command"])[0] == sys.executable
    assert gateway.get_approval(approval_id)["status"] == "approved"
    assert "创建任务" in mock_reply.call_args[0][1]


def test_slash_delivery_commands_forward_to_claude_code():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(event_id="c1", message_id="m1", content="/commit test commit"))

    assert gateway.list_pending_approvals("ou_user1") == []
    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "claude"
    assert job["prompt"] == "/commit test commit"
    assert "已创建任务" in mock_reply.call_args[0][1]


def test_dashboard_shows_pending_approval_and_session():
    import gateway

    gateway.create_session("ou_user1", "default", "morning")
    gateway.create_approval("ou_user1", "om_1", "default", "custom_test", {"command": ["pytest"]})

    with patch("gateway.git_worktree_summary", return_value=(True, "clean", 0)), \
         patch("gateway.git_current_branch", return_value="main"), \
         patch("gateway.is_worker_running", return_value=True), \
         patch("gateway.is_watchdog_running", return_value=True):
        text = gateway.format_dashboard("ou_user1")

    assert "Mobile Coding Dashboard" in text
    assert "morning" in text
    assert "custom_test" in text
    assert "建议下一步" in text
    assert "`!approvals`" in text


def test_dashboard_recommends_retry_for_failed_job():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_1", "failed task", "default", gateway.PROJECTS["default"])
    gateway.update_job(job_id, status="failed", finished_at=gateway._now(), result="boom")

    with patch("gateway.git_worktree_summary", return_value=(True, "clean", 0)), \
         patch("gateway.git_current_branch", return_value="main"):
        text = gateway.format_dashboard("ou_user1")

    assert "最近失败" in text
    assert f"`!retry {job_id}`" in text


def test_dashboard_hides_failed_job_after_successful_retry():
    import gateway

    original_id = gateway.create_job("ou_user1", "om_1", "failed task", "default", gateway.PROJECTS["default"])
    gateway.update_job(original_id, status="failed", finished_at=gateway._now(), result="boom")
    retry_id, _ = gateway.retry_job("ou_user1", "om_retry", original_id)
    assert retry_id is not None
    gateway.release_job(retry_id)
    gateway.update_job(retry_id, status="succeeded", finished_at=gateway._now(), result="fixed")

    with patch("gateway.git_worktree_summary", return_value=(True, "clean", 0)), \
         patch("gateway.git_current_branch", return_value="main"):
        text = gateway.format_dashboard("ou_user1")

    assert f"#{retry_id} `succeeded`" in text
    assert f"`!retry {original_id}`" not in text
    assert "最近失败：\n无" in text


def test_retry_chain_success_hides_ancestor_failure():
    import gateway

    first_id = gateway.create_job("ou_user1", "om_1", "first failed", "default", gateway.PROJECTS["default"])
    gateway.update_job(first_id, status="failed", finished_at=gateway._now(), result="boom")
    second_id, _ = gateway.retry_job("ou_user1", "om_2", first_id)
    assert second_id is not None
    gateway.release_job(second_id)
    gateway.update_job(second_id, status="failed", finished_at=gateway._now(), result="boom again")
    third_id, _ = gateway.retry_job("ou_user1", "om_3", second_id)
    assert third_id is not None
    gateway.release_job(third_id)
    gateway.update_job(third_id, status="succeeded", finished_at=gateway._now(), result="fixed")

    assert gateway.retry_chain_has_success(first_id) is True
    assert gateway.retry_chain_has_success(second_id) is True


def test_dashboard_hides_failed_job_when_newer_equivalent_succeeded():
    import gateway

    old_prompt = (
        "只读分析并输出实施计划，不要修改文件、不要运行会改变仓库状态的命令。\n"
        "目标：只读分析 gateway.py 的命令路由，输出下一步改进计划，不要修改文件"
    )
    new_prompt = "只读分析 gateway.py 的命令路由，输出下一步改进计划，不要修改文件"
    old_id = gateway.create_job("ou_user1", "om_1", old_prompt, "default", gateway.PROJECTS["default"])
    gateway.update_job(old_id, status="failed", finished_at=gateway._now(), result="timeout")
    new_id = gateway.create_job(
        "ou_user1",
        "om_2",
        new_prompt,
        "default",
        gateway.PROJECTS["default"],
        job_type="plan",
    )
    gateway.update_job(new_id, status="succeeded", finished_at=gateway._now(), result="plan ok")

    with patch("gateway.git_worktree_summary", return_value=(True, "clean", 0)), \
         patch("gateway.git_current_branch", return_value="main"):
        text = gateway.format_dashboard("ou_user1")

    assert f"#{new_id} `succeeded`" in text
    assert f"`!retry {old_id}`" not in text
    assert "最近失败：\n无" in text


def test_morning_report_lists_recent_jobs_and_audit():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "daily\nwith multiline prompt",
        "default",
        gateway.PROJECTS["default"],
    )
    gateway.log_audit("ou_user1", "test.audit", "default", "job", job_id, "hello\nwith detail")

    text = gateway.format_morning_report("ou_user1")

    assert "daily with multiline prompt" in text
    assert "daily\nwith multiline prompt" not in text
    assert "test.audit" in text
    assert "hello with detail" in text


def test_command_job_runner_executes_process():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "run command",
        "default",
        gateway.PROJECTS["default"],
        job_type="test",
        command=[sys.executable, "-c", "print('command-ok')"],
    )
    job = gateway.claim_next_job()
    result, ok = gateway.run_command_for_job(job, threading.Event())

    assert ok is True
    assert "command-ok" in result
    assert "command-ok" in gateway.read_log_tail(job_id)


def test_pr_and_ci_commands_are_not_gateway_core():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(event_id="p1", message_id="m1", content="/pr Add gateway workflow"))
        gateway.handle_event(make_event(event_id="p2", message_id="m2", content="/ci"))

    replies = [call.args[1] for call in mock_reply.call_args_list]
    assert all("已创建任务" in reply for reply in replies)
    assert gateway.list_pending_approvals("ou_user1") == []
    jobs = gateway.list_recent_jobs("ou_user1", 2)
    prompts = {job["prompt"] for job in jobs}
    assert "/pr Add gateway workflow" in prompts
    assert "/ci" in prompts


def test_retry_failed_job_creates_new_queued_job():
    import gateway

    original_id = gateway.create_job("ou_user1", "om_old", "fix login", "default", gateway.PROJECTS["default"])
    gateway.update_job(original_id, status="failed", finished_at=gateway._now(), result="timeout")

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content=f"!retry {original_id}"))

    jobs = gateway.list_recent_jobs("ou_user1", 2)
    assert jobs[0]["id"] != original_id
    assert jobs[0]["prompt"] == "fix login"
    assert jobs[0]["status"] == "queued"
    assert f"已重试任务 #{original_id}" in mock_reply.call_args[0][1]


def test_retry_running_job_is_rejected():
    import gateway

    original_id = gateway.create_job("ou_user1", "om_old", "still running", "default", gateway.PROJECTS["default"])
    gateway.update_job(original_id, status="running")

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content=f"!retry {original_id}"))

    assert "仍在进行中" in mock_reply.call_args[0][1]
    assert len(gateway.list_recent_jobs("ou_user1")) == 1


def test_job_completion_includes_next_actions_for_failure():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_1", "risky work", "default", gateway.PROJECTS["default"])
    gateway.update_job(job_id, status="failed", finished_at=gateway._now(), result="boom")

    text = gateway.format_job_completion(job_id)

    assert "下一步建议" in text
    assert f"!retry {job_id}" in text
    assert f"!logs {job_id}" in text


def test_plan_timeout_completion_suggests_smaller_goal():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "plan the whole gateway",
        "default",
        gateway.PROJECTS["default"],
        job_type="plan",
    )
    gateway.update_job(job_id, status="failed", finished_at=gateway._now(), result="任务执行超时")

    text = gateway.format_job_completion(job_id)

    assert "!plan <更具体目标>" in text
    assert f"!retry {job_id}" in text


def test_job_completion_includes_plan_followup():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "plan feature",
        "default",
        gateway.PROJECTS["default"],
        job_type="plan",
    )
    gateway.update_job(job_id, status="succeeded", finished_at=gateway._now(), result="plan ok")

    text = gateway.format_job_completion(job_id)

    assert "执行计划" in text
    assert "直接发送下一步任务" in text


def test_doctor_command_reports_control_plane_health():
    import gateway

    with patch("gateway.is_worker_running", return_value=True), \
         patch("gateway.is_watchdog_running", return_value=True), \
         patch("gateway.lark_event_bus_health", return_value=(True, "consumer pid=1 received=0 dropped=0")), \
         patch("gateway.claude_cli_health", return_value=(True, "claude 1.0")), \
         patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!doctor"))

    text = mock_reply.call_args[0][1]
    assert "Gateway Doctor" in text
    assert "[ok] Worker" in text
    assert "[ok] Watchdog" in text
    assert "飞书事件" in text
    assert "Claude Code" in text


def test_lark_event_bus_health_parses_active_consumer():
    import gateway

    status = {
        "apps": [
            {
                "app_id": "cli_test",
                "running": True,
                "consumers": [
                    {"pid": 123, "event_key": "im.message.receive_v1", "received": 4, "dropped": 0}
                ],
            }
        ]
    }
    with patch("gateway.run_readonly_command", return_value=(0, json.dumps(status), "")):
        ok, detail = gateway.lark_event_bus_health()

    assert ok is True
    assert "pid=123" in detail
    assert "received=4" in detail


def test_watchdog_check_once_requests_restart_on_unhealthy_bus():
    import gateway

    class Proc:
        returncode = None

        def poll(self):
            return None

    restarts = []
    with patch("gateway.is_worker_running", return_value=True), \
         patch("gateway.lark_event_bus_health", return_value=(False, "no consumer")):
        restarted = gateway.watchdog_check_once(Proc(), restarts.append)

    assert restarted is True
    assert restarts == ["event bus unhealthy: no consumer"]


def test_slash_plan_is_forwarded_to_claude_code():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="/plan inspect router"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "claude"
    assert job["prompt"] == "/plan inspect router"
    assert "已创建任务" in mock_reply.call_args[0][1]


def test_bang_plan_queues_gateway_quick_plan_job():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!plan inspect router"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "plan"
    assert job["prompt"] == "inspect router"
    assert "已创建任务" in mock_reply.call_args[0][1]


def test_slash_insights_is_forwarded_to_claude_code():
    import gateway

    with patch("gateway.send_reply"):
        gateway.handle_event(make_event(content="/insights"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "claude"
    assert job["prompt"] == "/insights"


def test_plan_job_uses_restricted_claude_flags():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "plan work",
        "default",
        gateway.PROJECTS["default"],
        job_type="plan",
    )
    job = gateway.get_job(job_id)

    captured = {}

    class DoneProc:
        pid = 1
        returncode = 0
        stdin = FakeStdin()

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return ('{"result":"ok"}', "")

    def fake_popen(cmd, cwd):
        captured["cmd"] = cmd
        return DoneProc()

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(job, threading.Event())

    assert ok is True
    assert result == "ok"
    cmd = captured["cmd"]
    assert "--permission-mode" in cmd
    assert "plan" in cmd
    assert "--tools" in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--max-turns") + 1] == "1"
    assert "--bare" in cmd
    assert "--no-session-persistence" in cmd
    assert "--effort" in cmd
    assert "low" in cmd
    assert "--max-budget-usd" in cmd


def test_normal_job_passes_claude_mcp_and_allowed_tool_flags(monkeypatch):
    import gateway

    monkeypatch.setattr(gateway, "CLAUDE_MCP_CONFIGS", [r"C:\Users\me\search-mcp.json"])
    monkeypatch.setattr(gateway, "CLAUDE_ALLOWED_TOOLS", ["WebSearch", "mcp__search__query"])
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "search current weather",
        "default",
        gateway.PROJECTS["default"],
        job_type="claude",
    )
    job = gateway.get_job(job_id)

    captured = {}

    class DoneProc:
        pid = 1
        returncode = 0
        stdin = FakeStdin()

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return ('{"result":"ok"}', "")

    def fake_popen(cmd, cwd):
        captured["cmd"] = cmd
        return DoneProc()

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(job, threading.Event())

    assert ok is True
    assert result == "ok"
    cmd = captured["cmd"]
    assert "--mcp-config" in cmd
    assert cmd[cmd.index("--mcp-config") + 1] == r"C:\Users\me\search-mcp.json"
    assert "--allowedTools" in cmd
    tools_idx = cmd.index("--allowedTools")
    assert cmd[tools_idx + 1 : tools_idx + 3] == ["WebSearch", "mcp__search__query"]
    assert "--permission-mode" not in cmd
    assert "--bare" not in cmd


def test_claude_session_id_is_saved_from_claude_output():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "park-dev")
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "remember this session",
        "default",
        gateway.PROJECTS["default"],
        session_id=session_id,
    )
    claude_session_id = "11111111-1111-1111-1111-111111111111"

    class DoneProc:
        pid = 1
        returncode = 0

        def __init__(self):
            self.stdin = FakeStdin()

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return (json.dumps({"result": "ok", "session_id": claude_session_id}), "")

    with patch("gateway._popen_claude", return_value=DoneProc()):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is True
    assert result == "ok"
    assert gateway.get_session(session_id)["claude_session_id"] == claude_session_id


def test_claude_session_resume_flag_is_used_when_bound():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "park-dev")
    claude_session_id = "22222222-2222-2222-2222-222222222222"
    gateway.set_session_claude_session_id(session_id, claude_session_id)
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "continue the implementation",
        "default",
        gateway.PROJECTS["default"],
        session_id=session_id,
    )
    captured = {}

    class DoneProc:
        pid = 1
        returncode = 0

        def __init__(self):
            self.stdin = FakeStdin()

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return ('{"result":"ok"}', "")

    def fake_popen(cmd, cwd):
        captured["cmd"] = cmd
        return DoneProc()

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is True
    assert result == "ok"
    cmd = captured["cmd"]
    assert "--resume" in cmd
    assert cmd[cmd.index("--resume") + 1] == claude_session_id
    assert "--name" not in cmd


def test_sessions_show_claude_binding():
    import gateway

    first_id = gateway.create_session("ou_user1", "default", "new-session")
    second_id = gateway.create_session("ou_user1", "default", "bound-session")
    gateway.set_session_claude_session_id(second_id, "33333333-3333-3333-3333-333333333333")

    text = gateway.format_sessions("ou_user1")

    assert f"#{first_id} `new-session` active claude=new" in text
    assert f"#{second_id} `bound-session` active claude=bound" in text


def test_plan_job_preloads_context_from_mentioned_file(tmp_path):
    import gateway

    source = tmp_path / "gateway.py"
    source.write_text(
        "\n".join([
            "def helper():",
            "    pass",
            "",
            "def handle_command(sender_id, message_id, text):",
            "    if command == '/diff':",
            "        return True",
        ]),
        encoding="utf-8",
    )
    gateway.PROJECTS = {"default": str(tmp_path)}
    gateway.init_db()
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "只读分析 gateway.py 的命令路由",
        "default",
        str(tmp_path),
        job_type="plan",
    )

    captured = {}

    class DoneProc:
        pid = 1
        returncode = 0

        def __init__(self):
            self.stdin = FakeStdin()

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return ('{"result":"ok"}', "")

    def fake_popen(cmd, cwd):
        proc = DoneProc()
        captured["stdin"] = proc.stdin
        return proc

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is True
    assert result == "ok"
    prompt = captured["stdin"].data.decode("utf-8")
    assert "只读上下文" in prompt
    assert "def handle_command" in prompt


def test_legacy_plan_prompt_is_unwrapped_before_execution(tmp_path):
    import gateway

    (tmp_path / "gateway.py").write_text("def handle_command():\n    pass\n", encoding="utf-8")
    legacy_prompt = (
        "只读分析并输出实施计划，不要修改文件、不要运行会改变仓库状态的命令。\n"
        "请优先阅读最相关的 1-3 个文件，在 90 秒内给出简洁计划。\n"
        "输出限制：最多 8 条 bullet，每条不超过 40 个汉字；不要做大范围代码扫描。\n"
        "目标：只读分析 gateway.py 的命令路由，输出下一步改进计划，不要修改文件"
    )
    gateway.PROJECTS = {"default": str(tmp_path)}
    gateway.init_db()
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        legacy_prompt,
        "default",
        str(tmp_path),
        job_type="plan",
    )

    prompt = gateway.build_plan_prompt(gateway.get_job(job_id))

    assert "用户目标：\n只读分析 gateway.py 的命令路由" in prompt
    assert prompt.count("90 秒") == 0
