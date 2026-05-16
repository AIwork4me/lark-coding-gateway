"""测试 worker 取消和崩溃兜底。"""

import subprocess
import threading
from unittest.mock import patch


def test_recover_running_requeues_but_cancelling_becomes_cancelled():
    import gateway

    running_id = gateway.create_job("ou_user1", "om_1", "running", "default", gateway.PROJECTS["default"])
    cancelling_id = gateway.create_job("ou_user1", "om_2", "cancelling", "default", gateway.PROJECTS["default"])
    gateway.update_job(running_id, status="running", started_at="2026-01-01T00:00:00")
    gateway.update_job(cancelling_id, status="cancelling", started_at="2026-01-01T00:00:00")

    gateway.init_db(recover_running=True)

    assert gateway.get_job(running_id)["status"] == "queued"
    cancelled = gateway.get_job(cancelling_id)
    assert cancelled["status"] == "cancelled"
    assert "已取消" in cancelled["result"]


def test_communicate_timeout_kills_tree_and_returns_empty_output():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_1", "task", "default", gateway.PROJECTS["default"])

    class StuckProc:
        pid = 123
        args = ["claude"]

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(self.args, timeout)

        def poll(self):
            return None

    with patch("gateway._kill_process_tree") as mock_kill:
        stdout, stderr = gateway._communicate_safely(StuckProc(), job_id)

    mock_kill.assert_called_once()
    assert stdout == b""
    assert stderr == b""


def test_cancelled_job_does_not_raise_when_communicate_times_out():
    import gateway

    job_id = gateway.create_job("ou_user1", "om_1", "task", "default", gateway.PROJECTS["default"])
    job = gateway.claim_next_job()

    class CancelProc:
        pid = 456
        args = ["claude"]
        returncode = None
        stdin = None

        def poll(self):
            return None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(self.args, timeout)

    cancel_event = threading.Event()
    cancel_event.set()

    with patch("gateway._popen_claude", return_value=CancelProc()), \
         patch("gateway._kill_process_tree") as mock_kill:
        result, ok = gateway.run_claude_for_job(job, cancel_event)

    assert ok is True
    assert f"#{job_id}" in result
    assert mock_kill.call_count >= 1
