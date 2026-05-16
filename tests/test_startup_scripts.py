import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform != "win32", reason="startup scripts are Windows-specific")
@pytest.mark.parametrize(
    ("script", "extra_args"),
    [
        ("start_gateway.ps1", []),
        ("stop_gateway.ps1", []),
        ("install_startup_task.ps1", ["-TaskName", "LarkCodingGatewayTest"]),
        ("uninstall_startup_task.ps1", ["-TaskName", "LarkCodingGatewayTest"]),
    ],
)
def test_startup_scripts_support_whatif(script, extra_args):
    script_path = ROOT / "scripts" / script
    assert script_path.exists()

    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            *extra_args,
            "-WhatIf",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip()
