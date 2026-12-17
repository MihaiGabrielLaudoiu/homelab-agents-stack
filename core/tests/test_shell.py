from __future__ import annotations

from agentcore.shell import run_command


def test_runs_and_returns_stdout():
    result = run_command("echo hola")
    assert result["exit"] == 0
    assert "hola" in result["stdout"]


def test_reports_nonzero_exit():
    result = run_command("exit 3")
    assert result["exit"] == 3


def test_stderr_is_captured():
    result = run_command("ls /ruta/que/no/existe")
    assert result["exit"] != 0
    assert result["stderr"]


def test_dangerous_command_blocked():
    assert "error" in run_command("rm -rf /")
    assert "error" in run_command("dd if=/dev/zero of=/dev/sda")


def test_timeout_is_enforced():
    # A command that outlives the limit must be killed and reported, not hang.
    result = run_command("sleep 30", timeout=5)
    assert "timeout" in result.get("error", "")


def test_output_is_capped():
    result = run_command("python3 -c \"print('x' * 20000)\"")
    assert len(result["stdout"]) < 9000


def test_empty_command_rejected():
    assert "error" in run_command("   ")
