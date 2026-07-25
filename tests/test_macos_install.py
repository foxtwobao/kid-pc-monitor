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


def test_initial_policy_monitors_selected_user(monkeypatch):
    monkeypatch.setattr(install_macos_service, "admin_usernames", lambda: {"parent"})

    policy = install_macos_service.initial_policy("kid", "kid-mac")

    assert policy["device_id"] == "kid-mac"
    assert policy["monitored_users"] == ["kid"]
    assert policy["exempt_users"] == ["parent"]
    assert policy["policy_version"] == 1


def test_initial_policy_does_not_put_selected_admin_in_both_lists(monkeypatch):
    monkeypatch.setattr(install_macos_service, "admin_usernames", lambda: {"kid", "parent"})

    policy = install_macos_service.initial_policy("kid", "kid-mac")

    assert policy["monitored_users"] == ["kid"]
    assert policy["exempt_users"] == ["parent"]


def test_choose_child_user_rejects_admin_account(monkeypatch):
    admin = type("User", (), {"pw_name": "parent"})()
    monkeypatch.setattr(install_macos_service.pwd, "getpwnam", lambda _username: admin)
    monkeypatch.setattr(install_macos_service, "selectable_child_users", lambda: [])

    try:
        install_macos_service.choose_child_user("parent")
    except ValueError as exc:
        assert "standard login account" in str(exc)
    else:
        raise AssertionError("admin account was accepted as a child user")


def test_reinstall_updates_user_without_clearing_existing_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(install_macos_service, "admin_usernames", lambda: {"parent"})
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({
        **install_macos_service.initial_policy("old-kid", "kid-mac"),
        "daily_limit_minutes": 90,
    }), encoding="utf-8")
    monkeypatch.setattr(install_macos_service, "POLICY_PATH", policy_path)

    install_macos_service.update_initial_policy("new-kid", "kid-mac")

    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    assert policy["daily_limit_minutes"] == 90
    assert policy["monitored_users"] == ["new-kid"]
    assert policy["exempt_users"] == ["parent"]
    assert policy["policy_version"] == 2


def test_macos_agent_config_preserves_device_id(tmp_path, monkeypatch):
    device_id_path = tmp_path / "device.id"
    server_url_path = tmp_path / "server.url"
    monkeypatch.setattr(install_macos_service, "DEVICE_ID_PATH", device_id_path)
    monkeypatch.setattr(install_macos_service, "SERVER_URL_PATH", server_url_path)

    first = install_macos_service.write_agent_config("https://parent.example/")
    second = install_macos_service.write_agent_config("https://new-parent.example/")

    assert second == first
    assert server_url_path.read_text(encoding="utf-8") == "https://new-parent.example"
