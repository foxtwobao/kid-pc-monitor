import plistlib
import json

from scripts import install_macos_service


def test_daemon_plist_runs_agent_as_root():
    plist = install_macos_service.daemon_plist("/opt/homebrew/bin/python3")

    assert plist["Label"] == "com.kidpcmonitor.agent"
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] is True
    assert plist["ProgramArguments"] == [
        "/opt/homebrew/bin/python3",
        str(install_macos_service.PROGRAM_DIR / "src" / "macos_agent.py"),
    ]


def test_helper_plist_runs_for_logged_in_users():
    plist = install_macos_service.helper_plist("/usr/local/bin/python3")

    assert plist["Label"] == "com.kidpcmonitor.helper"
    assert plist["LimitLoadToSessionType"] == "Aqua"
    assert "--command-file" in plist["ProgramArguments"]


def test_write_plist_creates_valid_xml(tmp_path):
    path = tmp_path / "agent.plist"

    install_macos_service.write_plist(path, install_macos_service.daemon_plist("/usr/bin/python3"))

    with path.open("rb") as handle:
        assert plistlib.load(handle)["Label"] == "com.kidpcmonitor.agent"


def test_initial_policy_starts_without_monitored_users(monkeypatch):
    monkeypatch.setattr(install_macos_service, "admin_usernames", lambda: {"parent"})

    policy = install_macos_service.initial_policy("kid-mac")

    assert policy["device_id"] == "kid-mac"
    assert policy["monitored_users"] == []
    assert policy["exempt_users"] == ["parent"]
    assert policy["policy_version"] == 1


def test_initial_policy_exempts_all_admins(monkeypatch):
    monkeypatch.setattr(install_macos_service, "admin_usernames", lambda: {"parent", "second-admin"})

    policy = install_macos_service.initial_policy("kid-mac")

    assert policy["monitored_users"] == []
    assert policy["exempt_users"] == ["parent", "second-admin"]


def test_reinstall_preserves_users_and_existing_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(install_macos_service, "admin_usernames", lambda: {"parent"})
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({
        **install_macos_service.initial_policy("kid-mac"),
        "monitored_users": ["old-kid"],
        "daily_limit_minutes": 90,
    }), encoding="utf-8")
    monkeypatch.setattr(install_macos_service, "POLICY_PATH", policy_path)

    install_macos_service.update_initial_policy("kid-mac")

    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    assert policy["daily_limit_minutes"] == 90
    assert policy["monitored_users"] == ["old-kid"]
    assert policy["exempt_users"] == ["parent"]
    assert policy["policy_version"] == 2


def test_reinstall_removes_admin_from_monitored_users(tmp_path, monkeypatch):
    monkeypatch.setattr(install_macos_service, "admin_usernames", lambda: {"parent"})
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({
        **install_macos_service.initial_policy("kid-mac"),
        "monitored_users": ["kid", "parent"],
    }), encoding="utf-8")
    monkeypatch.setattr(install_macos_service, "POLICY_PATH", policy_path)

    install_macos_service.update_initial_policy("kid-mac")

    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    assert policy["monitored_users"] == ["kid"]
    assert policy["exempt_users"] == ["parent"]


def test_macos_agent_config_preserves_device_id(tmp_path, monkeypatch):
    device_id_path = tmp_path / "device.id"
    server_url_path = tmp_path / "server.url"
    monkeypatch.setattr(install_macos_service, "DEVICE_ID_PATH", device_id_path)
    monkeypatch.setattr(install_macos_service, "SERVER_URL_PATH", server_url_path)

    first = install_macos_service.write_agent_config("https://parent.example/")
    second = install_macos_service.write_agent_config("https://new-parent.example/")

    assert second == first
    assert server_url_path.read_text(encoding="utf-8") == "https://new-parent.example"
