"""阶段 2-4：上下文卫生、diff/test、恢复工作流。"""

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


def test_transient_results_do_not_pollute_session_memory():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "clean-memory")
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "今天东莞天气怎么样？",
        "default",
        gateway.PROJECTS["default"],
        session_id=session_id,
    )

    gateway.update_session_from_job(job_id, "我无法查询实时天气信息（网络搜索权限未开启）。")

    assert gateway.get_session(session_id)["summary"] == ""


def test_existing_transient_summary_is_filtered_from_claude_prompt():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "deep-work")
    with gateway._db_lock, gateway._connect() as conn:
        conn.execute(
            "UPDATE sessions SET summary = ? WHERE id = ?",
            (
                "- #1 设计决定 => 保留简洁命令模型\n"
                "- #2 今天东莞天气怎么样？ => 我无法查询实时天气信息（网络搜索权限未开启）。",
                session_id,
            ),
        )
        conn.commit()
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "继续优化交互体验",
        "default",
        gateway.PROJECTS["default"],
        session_id=session_id,
    )

    prompt = gateway.build_claude_prompt(gateway.get_job(job_id))

    assert "保留简洁命令模型" in prompt
    assert "网络搜索权限未开启" not in prompt


def test_fresh_lookup_prompt_does_not_attach_active_session():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "coding-work")
    with patch("gateway.send_reply"):
        gateway.handle_event(make_event(event_id="fresh1", message_id="m1", content="今天东莞天气怎么样？"))

    job = gateway.get_job(1)

    assert job["session_id"] is None
    assert gateway.get_active_session("ou_user1")["id"] == session_id


def test_fresh_lookup_prompt_is_forwarded_verbatim():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "今天上海天气怎么样？",
        "default",
        gateway.PROJECTS["default"],
    )

    prompt = gateway.build_claude_prompt(gateway.get_job(job_id))

    assert prompt == "今天上海天气怎么样？"


def test_prompt_policy_is_single_source_for_fresh_lookup(monkeypatch, tmp_path):
    import gateway

    neutral_cwd = tmp_path / "neutral"
    neutral_cwd.mkdir()
    project_cwd = str(tmp_path / "project")
    monkeypatch.setattr(gateway, "_default_fresh_lookup_cwd", lambda: str(neutral_cwd))

    policy = gateway.build_prompt_policy("what is the weather in Shanghai today?", project_cwd, "claude")

    assert policy.fresh_lookup is True
    assert policy.use_session is False
    assert policy.persist_claude_session is False
    assert policy.run_cwd == str(neutral_cwd)
    assert policy.append_system_prompt is not None


def test_prompt_policy_keeps_coding_jobs_in_project_context(tmp_path):
    import gateway

    project_cwd = str(tmp_path / "project")
    policy = gateway.build_prompt_policy("continue fixing the auth bug", project_cwd, "claude")

    assert policy.fresh_lookup is False
    assert policy.use_session is True
    assert policy.persist_claude_session is True
    assert policy.run_cwd == project_cwd
    assert policy.append_system_prompt is None


def test_fresh_lookup_job_does_not_resume_or_rewrite_prompt(monkeypatch, tmp_path):
    import gateway

    neutral_cwd = tmp_path / "neutral"
    neutral_cwd.mkdir()
    monkeypatch.setattr(gateway, "_default_fresh_lookup_cwd", lambda: str(neutral_cwd))
    gateway.CLAUDE_ALLOWED_TOOLS = ["WebSearch"]
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "今天上海天气怎么样？",
        "default",
        gateway.PROJECTS["default"],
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
            return ('{"result":"ok","session_id":"33333333-3333-3333-3333-333333333333"}', "")

    def fake_popen(cmd, cwd):
        proc = DoneProc()
        captured["cmd"] = cmd
        captured["cwd"] = cwd
        captured["stdin"] = proc.stdin
        return proc

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is True
    assert result == "ok"
    assert "--no-session-persistence" not in captured["cmd"]
    assert "--allowedTools" in captured["cmd"]
    assert "--resume" not in captured["cmd"]
    assert "--append-system-prompt" in captured["cmd"]
    system_prompt = captured["cmd"][captured["cmd"].index("--append-system-prompt") + 1]
    assert "Claude Code TUI" in system_prompt
    assert "Web Search" in system_prompt
    assert "官方日预报 URL" in system_prompt
    assert captured["cwd"] == str(neutral_cwd)
    prompt = captured["stdin"].data.decode("utf-8")
    assert prompt == "今天上海天气怎么样？"


def test_coding_prompt_keeps_active_session():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "coding-work")
    with patch("gateway.send_reply"):
        gateway.handle_event(make_event(event_id="code1", message_id="m1", content="继续修复登录超时 bug"))

    job = gateway.get_job(1)

    assert job["session_id"] == session_id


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


def test_slash_delivery_commands_forward_to_claude_code():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(event_id="c1", message_id="m1", content="/commit test commit"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "claude"
    assert job["prompt"] == "/commit test commit"
    assert job["status"] == "queued"
    assert job["notification_mode"] == "quiet"
    mock_reply.assert_not_called()


def test_dashboard_stays_focused_on_core_controls():
    import gateway

    with patch("gateway.git_worktree_summary", return_value=(True, "clean", 0)), \
         patch("gateway.git_current_branch", return_value="main"), \
         patch("gateway.is_worker_running", return_value=True), \
         patch("gateway.is_watchdog_running", return_value=True):
        text = gateway.format_dashboard("ou_user1")

    assert "Mobile Coding Dashboard" in text
    assert "建议下一步" in text
    assert "`!doctor`" in text
    assert "`!sessions`" not in text
    assert "待审批" not in text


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


def test_dashboard_hides_failed_job_when_newer_same_prompt_succeeded():
    import gateway

    prompt = "fix login timeout"
    old_id = gateway.create_job("ou_user1", "om_1", prompt, "default", gateway.PROJECTS["default"])
    gateway.update_job(old_id, status="failed", finished_at=gateway._now(), result="timeout")
    new_id = gateway.create_job(
        "ou_user1",
        "om_2",
        prompt,
        "default",
        gateway.PROJECTS["default"],
    )
    gateway.update_job(new_id, status="succeeded", finished_at=gateway._now(), result="fixed")

    with patch("gateway.git_worktree_summary", return_value=(True, "clean", 0)), \
         patch("gateway.git_current_branch", return_value="main"):
        text = gateway.format_dashboard("ou_user1")

    assert f"#{new_id} `succeeded`" in text
    assert f"`!retry {old_id}`" not in text
    assert "最近失败：\n无" in text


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

    mock_reply.assert_not_called()
    jobs = gateway.list_recent_jobs("ou_user1", 2)
    prompts = {job["prompt"] for job in jobs}
    assert "/pr Add gateway workflow" in prompts
    assert "/ci" in prompts
    assert all(job["notification_mode"] == "quiet" for job in jobs)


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


def test_native_plan_completion_does_not_suggest_removed_gateway_plan_command():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "/plan feature",
        "default",
        gateway.PROJECTS["default"],
    )
    gateway.update_job(job_id, status="succeeded", finished_at=gateway._now(), result="plan ok")

    text = gateway.format_job_completion(job_id)

    assert "!plan" not in text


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
    assert job["status"] == "queued"
    assert job["notification_mode"] == "quiet"
    mock_reply.assert_not_called()


def test_bang_plan_is_removed_from_gateway_commands():
    import gateway

    with patch("gateway.send_reply") as mock_reply:
        gateway.handle_event(make_event(content="!plan inspect router"))

    assert gateway.list_recent_jobs("ou_user1") == []
    assert "未知网关命令" in mock_reply.call_args[0][1]


def test_slash_insights_is_forwarded_to_claude_code():
    import gateway

    with patch("gateway.send_reply"):
        gateway.handle_event(make_event(content="/insights"))

    job = gateway.list_recent_jobs("ou_user1", 1)[0]
    assert job["job_type"] == "claude"
    assert job["prompt"] == "/insights"


def test_native_plan_uses_cli_plan_mode_without_gateway_summary():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "slash-session")
    gateway.update_session_from_job(
        gateway.create_job(
            "ou_user1",
            "om_prev",
            "previous task",
            "default",
            gateway.PROJECTS["default"],
            session_id=session_id,
        ),
        "previous summary",
    )
    gateway.set_session_claude_session_id(session_id, "22222222-2222-2222-2222-222222222222")
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "/plan inspect README",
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
        proc = DoneProc()
        captured["cmd"] = cmd
        captured["stdin"] = proc.stdin
        return proc

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is True
    assert result == "ok"
    prompt = captured["stdin"].data.decode("utf-8")
    assert prompt == "inspect README"
    assert "/plan" not in prompt
    assert "previous summary" not in prompt
    assert "用户本轮请求" not in prompt
    cmd = captured["cmd"]
    assert "--resume" in cmd
    assert cmd[cmd.index("--resume") + 1] == "22222222-2222-2222-2222-222222222222"
    assert "--permission-mode" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "plan"
    assert "--tools" not in cmd
    assert "--bare" not in cmd


def test_native_non_plan_slash_does_not_force_plan_mode():
    import gateway

    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "/insights",
        "default",
        gateway.PROJECTS["default"],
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
        captured["cmd"] = cmd
        captured["stdin"] = proc.stdin
        return proc

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is True
    assert result == "ok"
    assert captured["stdin"].data.decode("utf-8") == "/insights"
    assert "--permission-mode" not in captured["cmd"]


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


def test_failed_claude_run_clears_bound_session():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "park-dev")
    gateway.set_session_claude_session_id(session_id, "22222222-2222-2222-2222-222222222222")
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "continue the implementation",
        "default",
        gateway.PROJECTS["default"],
        session_id=session_id,
    )

    class FailedProc:
        pid = 1
        returncode = 1

        def __init__(self):
            self.stdin = FakeStdin()

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return (
                json.dumps({
                    "type": "result",
                    "subtype": "error_max_turns",
                    "is_error": True,
                    "terminal_reason": "max_turns",
                    "session_id": "33333333-3333-3333-3333-333333333333",
                    "errors": ["Reached maximum number of turns (20)"],
                }),
                "",
            )

    with patch("gateway._popen_claude", return_value=FailedProc()):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is False
    assert "达到最大轮数" in result
    assert gateway.get_session(session_id)["claude_session_id"] is None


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


def test_polluted_session_history_is_not_resumed():
    import gateway

    session_id = gateway.create_session("ou_user1", "default", "park-dev")
    gateway.set_session_claude_session_id(session_id, "22222222-2222-2222-2222-222222222222")
    with gateway._db_lock, gateway._connect() as conn:
        conn.execute(
            "UPDATE sessions SET summary = ? WHERE id = ?",
            (
                "- #1 产品原则 => 直接发送自然语言\n"
                "- #2 天气 => 我无法查询实时天气信息（网络搜索权限未开启）。",
                session_id,
            ),
        )
        conn.commit()
    job_id = gateway.create_job(
        "ou_user1",
        "om_1",
        "继续优化默认体验",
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
            return ('{"result":"ok","session_id":"33333333-3333-3333-3333-333333333333"}', "")

    def fake_popen(cmd, cwd):
        proc = DoneProc()
        captured["cmd"] = cmd
        captured["stdin"] = proc.stdin
        return proc

    with patch("gateway._popen_claude", side_effect=fake_popen):
        result, ok = gateway.run_claude_for_job(gateway.get_job(job_id), threading.Event())

    assert ok is True
    assert result == "ok"
    cmd = captured["cmd"]
    prompt = captured["stdin"].data.decode("utf-8")
    assert "--resume" not in cmd
    assert "直接发送自然语言" in prompt
    assert "网络搜索权限未开启" not in prompt
    assert gateway.get_session(session_id)["claude_session_id"] == "33333333-3333-3333-3333-333333333333"
