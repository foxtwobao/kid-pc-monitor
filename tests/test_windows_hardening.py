from src.windows_hardening import (
    DATA_DIR,
    PROGRAM_DIR,
    SERVICE_NAME,
    acl_script,
    firewall_script,
    remove_firewall_script,
    remove_agent_firewall_rule,
    service_recovery_command,
)


def test_acl_script_limits_standard_users_to_read_execute():
    script = acl_script()

    assert str(PROGRAM_DIR) in script
    assert str(DATA_DIR) in script
    assert '"Users:(OI)(CI)RX"' in script
    assert '"Administrators:(OI)(CI)F"' in script
    assert '"SYSTEM:(OI)(CI)F"' in script


def test_firewall_script_can_scope_parent_ip():
    script = firewall_script("192.168.10.10")

    assert "Kid PC Monitor Agent" in script
    assert "-LocalPort 9999" in script
    assert '-RemoteAddress "192.168.10.10"' in script
    assert "-Profile Any" in script
    assert "-Enabled True" in script


def test_service_recovery_command_restarts_service():
    command = service_recovery_command()

    assert command[:3] == ["sc.exe", "failure", SERVICE_NAME]
    assert "restart/10000/restart/10000/restart/10000" in command


def test_remove_firewall_script_removes_current_and_legacy_rules():
    script = remove_firewall_script()

    assert 'Kid PC Monitor Agent' in script
    assert 'Kid PC Monitor (agent)' in script


def test_remove_agent_firewall_rule_is_best_effort(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "src.windows_hardening.subprocess.run",
        lambda command, **kwargs: calls.append((command, kwargs)) or type("Result", (), {"returncode": 1})(),
    )

    remove_agent_firewall_rule()

    assert len(calls) == 3
    assert all(call[1]["check"] is False for call in calls)
    assert all(call[1]["errors"] == "replace" for call in calls)
    assert calls[1][0][-1] == "name=Kid PC Monitor Agent"
    assert calls[2][0][-1] == "name=Kid PC Monitor (agent)"
