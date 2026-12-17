from __future__ import annotations

from unittest import mock

from agentcore import skills


def _proc(returncode=0, stdout="Successfully installed pypdf2\n", stderr=""):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)


def test_rejects_malicious_package_name(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    result = skills.install_python_package(str(tmp_path), "pypdf2; rm -rf /")
    assert result["refused"] is True
    assert not skills._requirements_path(str(tmp_path)).exists()


def test_rejects_flag_injection(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    result = skills.install_python_package(str(tmp_path), "--index-url=http://evil")
    assert result["refused"] is True


def test_successful_install_records_requirement(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    with mock.patch.object(skills.subprocess, "run", return_value=_proc()) as run:
        result = skills.install_python_package(str(tmp_path), "pypdf2")

    args = run.call_args.args[0]
    assert args[1:4] == ["-m", "pip", "install"]
    assert args[-1] == "pypdf2"
    assert result["executed"] is True
    assert result["exit"] == 0

    req = skills._requirements_path(str(tmp_path)).read_text()
    assert "pypdf2" in req.splitlines()


def test_repeated_install_does_not_duplicate_requirement(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    with mock.patch.object(skills.subprocess, "run", return_value=_proc()):
        skills.install_python_package(str(tmp_path), "pypdf2")
        skills.install_python_package(str(tmp_path), "pypdf2")

    req = skills._requirements_path(str(tmp_path)).read_text()
    assert req.splitlines().count("pypdf2") == 1


def test_install_is_isolated_per_role(tmp_path, monkeypatch):
    """Critical fix: Marcus's installs must never land in sysadmin's/finance's
    reinstall file — they share the same /data volume in compose.yaml."""
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    with mock.patch.object(skills.subprocess, "run", return_value=_proc()):
        skills.install_python_package(str(tmp_path), "pypdf2")

    monkeypatch.setenv("AGENT_ROLE", "sysadmin")
    assert skills.install_extra_requirements(str(tmp_path)) is None  # nothing for sysadmin to reinstall
    assert not skills._requirements_path(str(tmp_path)).exists()  # sysadmin's own file, untouched


def test_install_extra_requirements_noop_when_file_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    with mock.patch.object(skills.subprocess, "run") as run:
        result = skills.install_extra_requirements(str(tmp_path))
    run.assert_not_called()
    assert result is None


def test_install_extra_requirements_installs_from_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    req = skills._requirements_path(str(tmp_path))
    req.parent.mkdir(parents=True, exist_ok=True)
    req.write_text("pypdf2\nrequests\n")
    with mock.patch.object(skills.subprocess, "run", return_value=_proc(stdout="ok\n")) as run:
        result = skills.install_extra_requirements(str(tmp_path))
    args = run.call_args.args[0]
    assert args[1:4] == ["-m", "pip", "install"]
    assert args[-2:] == ["-r", str(req)]
    assert result["executed"] is True


def test_failed_install_does_not_touch_requirements(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    with mock.patch.object(
        skills.subprocess, "run", return_value=_proc(returncode=1, stdout="", stderr="no matching distribution")
    ):
        result = skills.install_python_package(str(tmp_path), "no-existe-este-paquete")

    assert result["executed"] is False
    assert result["exit"] == 1
    assert "no matching distribution" in result["stderr"]
    assert not skills._requirements_path(str(tmp_path)).exists()
