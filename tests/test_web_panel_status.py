from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.web_panel import (
    DEVICE_SECRETS,
    PENDING_COMMANDS,
    child_install_command,
    mac_child_install_command,
    command_body_from_legacy,
    configured_device_secrets,
    current_user_from_status,
    discovered_pcs,
    ensure_paired_devices_visible,
    exclude_exempt_users,
    is_policy_command,
    load_pending_commands,
    panel_port,
    record_pending_command,
    save_pending_commands,
    save_device_secret,
    load_device_profiles,
    monitored_user_candidates_from_status,
    DESIRED_POLICIES,
    load_desired_policies,
    save_desired_policies,
    sync_pending_devices_once,
    update_desired_policy,
    sync_pending_command,
    account_usage_rows_from_status,
    apply_status_to_pc_info,
    client_status_from_status,
    temporary_unlock_from_status,
    today_usage_from_status,
    time_remaining_from_status,
    status_snapshot_is_from_today,
    app,
)


def test_time_remaining_from_status_uses_daily_limit_and_usage():
    status = {
        "policy": {"daily_limit_minutes": 60, "bedtime_windows": []},
        "state": {"usage_seconds_by_user": {"kid": 30 * 60}},
        "current_user": "kid",
    }

    assert time_remaining_from_status(status) == "30 minutes"


def test_offline_same_day_status_keeps_last_reported_usage(monkeypatch):
    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    seen_at = (now - timedelta(minutes=3)).timestamp()
    status = {
        "policy": {"daily_limit_minutes": 60, "bedtime_windows": [], "monitored_users": ["kid"]},
        "state": {
            "current_date": now.date().isoformat(),
            "usage_seconds_by_user": {"kid": 30 * 60},
        },
        "current_user": "kid",
    }
    pc_info = {"monitored_users": ["kid"]}

    apply_status_to_pc_info(pc_info, status, online=False, seen_at=seen_at)

    assert pc_info["client_status"] == "Offline"
    assert pc_info["today_usage"] == "30m"
    assert pc_info["usage_as_of"] == (now - timedelta(minutes=3)).strftime("%H:%M")
    assert pc_info["account_usage_rows"][0]["today_usage"] == "30m"
    assert pc_info["account_usage_rows"][0]["time_remaining"] == "-"
    assert "current_user" not in pc_info


def test_previous_day_snapshot_is_not_shown_as_today(monkeypatch):
    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    yesterday = now - timedelta(days=1)
    status = {
        "policy": {"daily_limit_minutes": 60, "bedtime_windows": [], "monitored_users": ["kid"]},
        "state": {"current_date": yesterday.date().isoformat(), "usage_seconds_by_user": {"kid": 3600}},
    }
    pc_info = {"monitored_users": ["kid"]}

    assert status_snapshot_is_from_today(status, now=now) is False
    apply_status_to_pc_info(pc_info, status, online=False, seen_at=yesterday.timestamp())
    assert pc_info["today_usage"] == "0m"
    assert pc_info["account_usage_rows"] == []
    assert "usage_as_of" not in pc_info


def test_time_remaining_from_status_rounds_positive_partial_minutes_up():
    status = {
        "policy": {"daily_limit_minutes": 4, "bedtime_windows": []},
        "state": {"usage_seconds_by_user": {"kid": 4}},
        "current_user": "kid",
    }

    assert time_remaining_from_status(status) == "4 minutes"


def test_time_remaining_from_status_uses_monitored_user_not_active_admin():
    status = {
        "policy": {"daily_limit_minutes": 120, "bedtime_windows": [], "monitored_users": ["Phil"]},
        "state": {
            "usage_seconds_by_user": {
                "DESKTOP\\Phil": 5775,
                "DESKTOP\\foxandcat": 1181,
            }
        },
        "current_user": "DESKTOP\\foxandcat",
    }

    assert time_remaining_from_status(status) == "24 minutes"


def test_time_remaining_from_status_handles_missing_limit():
    assert time_remaining_from_status({"policy": None, "state": {}}) == "No limits set"


def test_time_remaining_from_status_treats_zero_limit_as_zero_remaining():
    status = {
        "policy": {"daily_limit_minutes": 0, "bedtime_windows": []},
        "state": {"usage_seconds_by_user": {"kid": 0}},
        "current_user": "kid",
    }

    assert time_remaining_from_status(status) == "0 minutes"


def test_temporary_unlock_from_status_formats_deadline_in_policy_timezone(monkeypatch):
    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")

    assert temporary_unlock_from_status({
        "state": {"temporary_unlock_until": "2026-07-04T21:00:00+08:00"},
    }) == "Until 21:00 today"
    assert temporary_unlock_from_status({
        "state": {"temporary_unlock_until": "2026-07-04T13:00:00Z"},
    }) == "Until 21:00 today"


def test_temporary_unlock_from_status_handles_missing_deadline():
    assert temporary_unlock_from_status({"state": {}}) is None


def test_panel_port_defaults_and_reads_environment(monkeypatch):
    monkeypatch.delenv("KID_PC_PANEL_PORT", raising=False)
    assert panel_port() == 5000

    monkeypatch.setenv("KID_PC_PANEL_PORT", "5055")
    assert panel_port() == 5055


def test_child_install_command_uses_parent_url_and_pairing_token(monkeypatch):
    monkeypatch.setenv("KID_PC_PAIRING_TOKEN", "pair-me")

    command = child_install_command("http://192.168.10.38:5000")

    assert "powershell -NoProfile -ExecutionPolicy Bypass -Command" in command
    assert "Install-KidPCMonitorChild" in command
    assert "-ParentUrl 'http://192.168.10.38:5000'" in command
    assert "-PairingToken 'pair-me'" in command


def test_mac_child_install_command_uses_parent_url_and_pairing_token(monkeypatch):
    monkeypatch.setenv("KID_PC_PAIRING_TOKEN", "pair-me")

    command = mac_child_install_command("http://192.168.10.38:5000")

    assert "install_child_macos_swift.sh" in command
    assert "--parent-url 'http://192.168.10.38:5000'" in command
    assert "--pairing-token 'pair-me'" in command


def test_current_user_from_status_reads_signed_status_body():
    assert current_user_from_status({"current_user": "DESKTOP\\kid"}) == "DESKTOP\\kid"


def test_exempt_users_are_not_monitoring_candidates():
    assert exclude_exempt_users(
        ["test", "DESKTOP\\hulei"],
        ["hulei"],
    ) == ["test"]


def test_monitoring_candidates_deduplicate_domain_username_variants():
    status = {
        "policy": {"monitored_users": ["test"], "exempt_users": []},
        "available_users": ["test"],
        "state": {"usage_seconds_by_user": {"DESKTOP-Q9SMH91\\test": 60}},
        "current_user": "DESKTOP-Q9SMH91\\test",
    }

    assert monitored_user_candidates_from_status(status) == ["test"]


def test_today_usage_from_status_matches_monitored_domain_user():
    status = {
        "policy": {"monitored_users": ["Phil"]},
        "state": {
            "usage_seconds_by_user": {
                "DESKTOP\\Phil": 65 * 60,
                "DESKTOP\\admin": 10 * 60,
            }
        },
    }

    assert today_usage_from_status(status) == "1h 5m"


def test_account_usage_rows_separate_monitored_and_active_unmonitored_users():
    status = {
        "policy": {"daily_limit_minutes": 120, "bedtime_windows": [], "monitored_users": ["Phil"]},
        "state": {
            "usage_seconds_by_user": {
                "DESKTOP\\Phil": 65 * 60,
                "DESKTOP\\foxandcat": 10 * 60,
            }
        },
        "current_user": "DESKTOP\\foxandcat",
    }

    rows = account_usage_rows_from_status(status)

    assert rows == [
        {
            "username": "Phil",
            "status": "Monitored",
            "today_usage": "1h 5m",
            "time_remaining": "55 minutes",
        },
        {
            "username": "DESKTOP\\foxandcat",
            "status": "Active (not monitored)",
            "today_usage": "10m",
            "time_remaining": "-",
        },
    ]


def test_account_usage_remaining_rounds_positive_partial_minutes_up():
    status = {
        "policy": {"daily_limit_minutes": 4, "bedtime_windows": [], "monitored_users": ["Phil", "test"]},
        "state": {
            "usage_seconds_by_user": {
                "DESKTOP\\Phil": 4,
                "DESKTOP\\test": 3 * 60 + 2,
            },
        },
        "current_user": "DESKTOP\\test",
    }

    rows = account_usage_rows_from_status(status)

    assert rows == [
        {
            "username": "Phil",
            "status": "Monitored",
            "today_usage": "0m",
            "time_remaining": "4 minutes",
        },
        {
            "username": "test",
            "status": "Active, monitored",
            "today_usage": "3m",
            "time_remaining": "1 minute",
        },
    ]


def test_account_usage_treats_zero_limit_as_zero_remaining():
    status = {
        "policy": {"daily_limit_minutes": 0, "bedtime_windows": [], "monitored_users": ["kid"]},
        "state": {"usage_seconds_by_user": {"kid": 0}},
        "current_user": "kid",
    }

    assert account_usage_rows_from_status(status) == [
        {
            "username": "kid",
            "status": "Active, monitored",
            "today_usage": "0m",
            "time_remaining": "0 minutes",
        }
    ]


def test_client_status_from_status_distinguishes_active_locked_and_offline(monkeypatch):
    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")

    assert client_status_from_status(None) == "Offline"
    assert client_status_from_status({"current_user": "DESKTOP\\kid", "state": {}}) == "Active"
    assert client_status_from_status({"current_user": "", "state": {}}) == "Locked/Disconnected"
    assert client_status_from_status({"state": {"active_lock_reason": "manual"}}) == "Locked (manual)"
    assert client_status_from_status({
        "current_user": "DESKTOP\\kid",
        "state": {"temporary_unlock_until": "2026-07-04T21:00:00+08:00"},
    }) == "Temporarily unlocked (until 21:00 today)"
    assert client_status_from_status({
        "current_user": "DESKTOP\\kid",
        "state": {
            "active_lock_reason": "manual",
            "temporary_unlock_until": "2026-07-04T21:00:00+08:00",
        },
    }) == "Locked (manual)"


def test_client_status_marks_active_unmonitored_user():
    status = {
        "policy": {"monitored_users": ["Phil"]},
        "state": {},
        "current_user": "DESKTOP\\foxandcat",
    }

    assert client_status_from_status(status) == "Active (not monitored)"


def test_empty_monitored_users_marks_current_user_unmonitored():
    status = {
        "policy": {"daily_limit_minutes": 60, "bedtime_windows": [], "monitored_users": []},
        "state": {"usage_seconds_by_user": {"kid": 30 * 60}},
        "current_user": "kid",
    }

    assert client_status_from_status(status) == "Active (not monitored)"
    assert time_remaining_from_status(status) == "No monitored users"
    assert today_usage_from_status(status) == "0m"


def test_apply_status_sets_current_user_monitoring_flag():
    from src.web_panel import apply_status_to_pc_info

    pc_info = {}
    status = {
        "policy": {"monitored_users": ["Phil"], "daily_limit_minutes": 1, "bedtime_windows": []},
        "state": {"usage_seconds_by_user": {"DESKTOP\\Phil": 5775}},
        "current_user": "DESKTOP\\foxandcat",
    }

    apply_status_to_pc_info(pc_info, status)

    assert pc_info["client_status"] == "Active (not monitored)"
    assert pc_info["current_user_is_monitored"] is False
    assert pc_info["monitored_user_status"] == "No monitored user active"


def test_apply_status_sets_temporary_unlock_display(monkeypatch):
    from src.web_panel import apply_status_to_pc_info

    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")
    pc_info = {}
    status = {
        "policy": {"monitored_users": ["Phil"], "daily_limit_minutes": 1, "bedtime_windows": []},
        "state": {
            "usage_seconds_by_user": {"DESKTOP\\Phil": 60},
            "temporary_unlock_until": "2026-07-04T21:00:00+08:00",
        },
        "current_user": "DESKTOP\\foxandcat",
    }

    apply_status_to_pc_info(pc_info, status)

    assert pc_info["temporary_unlock"] == "Until 21:00 today"


def test_policy_commands_are_pending_sync_candidates():
    assert is_policy_command(command_body_from_legacy("SET_LIMIT:30")) is True
    assert is_policy_command(command_body_from_legacy("CLEAR_ALL")) is True
    assert is_policy_command(command_body_from_legacy("LOCK")) is False


def test_record_pending_command_tracks_latest_policy_change():
    PENDING_COMMANDS.clear()
    body = command_body_from_legacy("SET_LIMIT:30")

    record_pending_command("192.168.10.251", body, "offline")

    assert PENDING_COMMANDS["192.168.10.251"]["body"] == body
    assert PENDING_COMMANDS["192.168.10.251"]["last_error"] == "offline"


def test_sync_pending_command_removes_entry_after_success():
    PENDING_COMMANDS.clear()
    body = command_body_from_legacy("SET_LIMIT:30")
    record_pending_command("192.168.10.251", body, "offline")
    calls = []

    synced = sync_pending_command(
        "192.168.10.251",
        sender=lambda ip, pending_body: calls.append((ip, pending_body)) or (True, "ok"),
    )

    assert synced is True
    assert calls == [("192.168.10.251", body)]
    assert "192.168.10.251" not in PENDING_COMMANDS


def test_pending_commands_persist_to_disk(tmp_path):
    PENDING_COMMANDS.clear()
    pending_file = tmp_path / "pending.json"
    body = command_body_from_legacy("SET_LIMIT:30")

    record_pending_command("192.168.10.251", body, "offline", pending_file=pending_file)
    PENDING_COMMANDS.clear()
    load_pending_commands(pending_file)

    assert PENDING_COMMANDS["192.168.10.251"]["body"] == body


def test_sync_pending_command_updates_disk_after_success(tmp_path):
    PENDING_COMMANDS.clear()
    pending_file = tmp_path / "pending.json"
    body = command_body_from_legacy("SET_LIMIT:30")
    record_pending_command("192.168.10.251", body, "offline", pending_file=pending_file)

    synced = sync_pending_command(
        "192.168.10.251",
        sender=lambda _ip, _body: (True, "ok"),
        pending_file=pending_file,
    )

    assert synced is True
    assert load_pending_commands(pending_file) == {}


def test_update_desired_policy_builds_full_policy_for_offline_limit(tmp_path, monkeypatch):
    desired_file = tmp_path / "desired.json"
    profile_file = tmp_path / "profiles.json"
    profile_file.write_text(
        '{"192.168.10.251": {"hostname": "kid-laptop", "monitored_users": ["Phil"]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(profile_file))
    DESIRED_POLICIES.clear()

    policy = update_desired_policy(
        "192.168.10.251",
        {"command": "set_limit", "minutes": 90},
        desired_file=desired_file,
        now_provider=lambda: "2026-06-28T10:00:00+08:00",
    )

    assert policy["device_id"] == "192.168.10.251"
    assert policy["policy_version"] == 1
    assert policy["daily_limit_minutes"] == 90
    assert policy["monitored_users"] == ["Phil"]
    assert load_desired_policies(desired_file)["192.168.10.251"]["daily_limit_minutes"] == 90


def test_update_desired_policy_adds_timezone_to_datetime_provider(tmp_path):
    DESIRED_POLICIES.clear()

    policy = update_desired_policy(
        "device-1",
        {"command": "set_monitored_users", "monitored_users": ["kid"]},
        desired_file=tmp_path / "desired.json",
        now_provider=lambda: datetime(2026, 7, 25, 19, 50, 24),
    )

    assert datetime.fromisoformat(policy["updated_at"]).tzinfo is not None


def test_update_desired_policy_accepts_zero_limit(tmp_path, monkeypatch):
    desired_file = tmp_path / "desired.json"
    profile_file = tmp_path / "profiles.json"
    profile_file.write_text(
        '{"192.168.10.251": {"hostname": "kid-laptop", "monitored_users": ["Phil"]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(profile_file))
    DESIRED_POLICIES.clear()

    policy = update_desired_policy(
        "192.168.10.251",
        {"command": "set_limit", "minutes": 0},
        desired_file=desired_file,
        now_provider=lambda: "2026-06-28T10:00:00+08:00",
    )

    assert policy["daily_limit_minutes"] == 0
    assert load_desired_policies(desired_file)["192.168.10.251"]["daily_limit_minutes"] == 0


def test_update_desired_policy_keeps_limit_when_adding_bedtime(tmp_path):
    desired_file = tmp_path / "desired.json"
    DESIRED_POLICIES.clear()
    save_desired_policies(
        {
            "192.168.10.251": {
                "device_id": "192.168.10.251",
                "policy_version": 3,
                "daily_limit_minutes": 90,
                "bedtime_windows": [],
                "monitored_users": ["Phil"],
                "exempt_users": [],
                "warning_minutes": [10],
                "temporary_extensions": {},
                "parent_panel_allowed_ips": [],
                "updated_at": "2026-06-28T09:00:00+08:00",
            }
        },
        desired_file,
    )

    policy = update_desired_policy(
        "192.168.10.251",
        {"command": "add_lock_time", "time": "21:30"},
        desired_file=desired_file,
        now_provider=lambda: "2026-06-28T10:00:00+08:00",
    )

    assert policy["policy_version"] == 4
    assert policy["daily_limit_minutes"] == 90
    assert policy["bedtime_windows"] == [{"start": "21:30", "end": "23:59"}]


def test_update_desired_policy_sets_monitored_users_without_clearing_limits(tmp_path):
    desired_file = tmp_path / "desired.json"
    DESIRED_POLICIES.clear()
    save_desired_policies(
        {
            "192.168.10.251": {
                "device_id": "192.168.10.251",
                "policy_version": 3,
                "daily_limit_minutes": 90,
                "bedtime_windows": [{"start": "21:30", "end": "23:59"}],
                "monitored_users": ["Phil"],
                "exempt_users": [],
                "warning_minutes": [10],
                "temporary_extensions": {},
                "parent_panel_allowed_ips": [],
                "updated_at": "2026-06-28T09:00:00+08:00",
            }
        },
        desired_file,
    )

    policy = update_desired_policy(
        "192.168.10.251",
        {"command": "set_monitored_users", "monitored_users": ["Phil", "foxandcat", "Phil", ""]},
        desired_file=desired_file,
        now_provider=lambda: "2026-06-28T10:00:00+08:00",
    )

    assert policy["policy_version"] == 4
    assert policy["daily_limit_minutes"] == 90
    assert policy["bedtime_windows"] == [{"start": "21:30", "end": "23:59"}]
    assert policy["monitored_users"] == ["Phil", "foxandcat"]


def test_update_desired_policy_excludes_admin_accounts(tmp_path):
    desired_file = tmp_path / "desired.json"
    DESIRED_POLICIES.clear()
    save_desired_policies(
        {
            "device-123": {
                "device_id": "device-123",
                "policy_version": 1,
                "daily_limit_minutes": None,
                "bedtime_windows": [],
                "monitored_users": [],
                "monitor_all_users": False,
                "exempt_users": ["hulei"],
                "warning_minutes": [10],
                "temporary_extensions": {},
                "parent_panel_allowed_ips": [],
                "updated_at": "2026-07-25T17:00:00+08:00",
            }
        },
        desired_file,
    )

    policy = update_desired_policy(
        "device-123",
        {"command": "set_monitored_users", "monitored_users": ["test", "DESKTOP\\hulei"]},
        desired_file=desired_file,
        now_provider=lambda: "2026-07-25T17:10:00+08:00",
    )

    assert policy["monitored_users"] == ["test"]


def test_sync_pending_command_sends_full_apply_policy(tmp_path):
    PENDING_COMMANDS.clear()
    pending_file = tmp_path / "pending.json"
    policy = {
        "device_id": "192.168.10.251",
        "policy_version": 1,
        "daily_limit_minutes": 90,
        "bedtime_windows": [],
        "monitored_users": ["Phil"],
        "exempt_users": [],
        "warning_minutes": [10],
        "temporary_extensions": {},
        "parent_panel_allowed_ips": [],
        "updated_at": "2026-06-28T10:00:00+08:00",
    }
    record_pending_command("192.168.10.251", {"command": "apply_policy", "policy": policy}, "offline", pending_file)
    calls = []

    synced = sync_pending_command(
        "192.168.10.251",
        sender=lambda ip, body: calls.append((ip, body)) or (True, '{"success": true}'),
        pending_file=pending_file,
    )

    assert synced is True
    assert calls == [("192.168.10.251", {"command": "apply_policy", "policy": policy})]
    assert load_pending_commands(pending_file) == {}


def test_offline_set_limit_action_saves_policy_and_returns_pending(tmp_path, monkeypatch):
    desired_file = tmp_path / "desired.json"
    pending_file = tmp_path / "pending.json"
    profile_file = tmp_path / "profiles.json"
    profile_file.write_text(
        '{"192.168.10.251": {"hostname": "kid-laptop", "monitored_users": ["Phil"]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("KID_PC_DESIRED_POLICIES_FILE", str(desired_file))
    monkeypatch.setenv("KID_PC_PENDING_COMMANDS_FILE", str(pending_file))
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(profile_file))
    monkeypatch.setattr("src.web_panel.query_status", lambda _ip: None)
    monkeypatch.setattr("src.web_panel.send_signed_body", lambda _ip, _body: (False, "offline"))
    PENDING_COMMANDS.clear()
    DESIRED_POLICIES.clear()

    response = app.test_client().post(
        "/action",
        json={"ip": "192.168.10.251", "action": "set_limit", "minutes": 45},
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body["success"] is True
    assert body["pending"] is True
    desired = load_desired_policies(desired_file)["192.168.10.251"]
    assert desired["daily_limit_minutes"] == 45
    pending = load_pending_commands(pending_file)["192.168.10.251"]["body"]
    assert pending == {"command": "apply_policy", "policy": desired}


def test_set_limit_action_accepts_zero_minutes(tmp_path, monkeypatch):
    calls = []
    desired_file = tmp_path / "desired.json"
    pending_file = tmp_path / "pending.json"
    monkeypatch.setenv("KID_PC_DESIRED_POLICIES_FILE", str(desired_file))
    monkeypatch.setenv("KID_PC_PENDING_COMMANDS_FILE", str(pending_file))
    DESIRED_POLICIES.clear()
    PENDING_COMMANDS.clear()
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {
                "device_id": "192.168.10.251",
                "policy_version": 3,
                "daily_limit_minutes": 90,
                "bedtime_windows": [],
                "monitored_users": ["Phil"],
                "exempt_users": [],
                "warning_minutes": [10],
                "temporary_extensions": {},
                "parent_panel_allowed_ips": [],
                "updated_at": "2026-06-28T09:00:00+08:00",
            },
            "state": {},
            "current_user": "DESKTOP\\Phil",
        },
    )
    monkeypatch.setattr(
        "src.web_panel.send_signed_body",
        lambda ip, body: calls.append((ip, body)) or (True, '{"success": true}'),
    )

    response = app.test_client().post(
        "/action",
        json={"ip": "192.168.10.251", "action": "set_limit", "minutes": 0},
    )

    body = response.get_json()
    assert body["success"] is True
    assert calls[0][1]["command"] == "apply_policy"
    assert calls[0][1]["policy"]["daily_limit_minutes"] == 0
    assert load_desired_policies(desired_file)["192.168.10.251"]["daily_limit_minutes"] == 0


def test_offline_control_page_shows_desired_policy(tmp_path, monkeypatch):
    desired_file = tmp_path / "desired.json"
    DESIRED_POLICIES.clear()
    save_desired_policies(
        {
            "192.168.10.251": {
                "device_id": "192.168.10.251",
                "policy_version": 2,
                "daily_limit_minutes": 45,
                "bedtime_windows": [{"start": "21:30", "end": "23:59"}],
                "monitored_users": ["Phil"],
                "exempt_users": [],
                "warning_minutes": [10],
                "temporary_extensions": {},
                "parent_panel_allowed_ips": [],
                "updated_at": "2026-06-28T10:00:00+08:00",
            }
        },
        desired_file,
    )
    monkeypatch.setenv("KID_PC_DESIRED_POLICIES_FILE", str(desired_file))
    monkeypatch.setattr("src.web_panel.query_status", lambda _ip: None)
    monkeypatch.setattr("src.web_panel.sync_pending_command", lambda _ip: False)
    discovered_pcs.clear()
    discovered_pcs["192.168.10.251"] = {"hostname": "kid-laptop", "pending_sync": True}

    response = app.test_client().get("/control/192.168.10.251")

    assert response.status_code == 200
    assert b"Client Status:" in response.data
    assert b"Offline" in response.data
    assert b"45 minutes" in response.data
    assert b"21:30" in response.data
    assert b"Phil" in response.data


def test_sync_pending_devices_once_attempts_all_pending_devices(tmp_path):
    PENDING_COMMANDS.clear()
    pending_file = tmp_path / "pending.json"
    record_pending_command("192.168.10.251", {"command": "apply_policy", "policy": {"device_id": "a"}}, "offline", pending_file)
    record_pending_command("192.168.10.252", {"command": "apply_policy", "policy": {"device_id": "b"}}, "offline", pending_file)
    calls = []

    synced = sync_pending_devices_once(
        sender=lambda ip, body: calls.append((ip, body)) or (True, '{"success": true}'),
        pending_file=pending_file,
    )

    assert synced == 2
    assert [call[0] for call in calls] == ["192.168.10.251", "192.168.10.252"]
    assert load_pending_commands(pending_file) == {}


def test_pair_endpoint_persists_child_secret(tmp_path, monkeypatch):
    secret_file = tmp_path / "device_secrets.json"
    profile_file = tmp_path / "device_profiles.json"
    monkeypatch.setenv("KID_PC_PAIRING_TOKEN", "pair-me")
    monkeypatch.setenv("KID_PC_DEVICE_SECRETS_FILE", str(secret_file))
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(profile_file))
    DEVICE_SECRETS.clear()

    response = app.test_client().post(
        "/api/pair",
        json={
            "token": "pair-me",
            "ip": "192.168.10.251",
            "hostname": "kid-laptop",
            "secret": "a" * 64,
            "monitored_users": [],
            "available_users": ["kid", "guest", "kid"],
        },
    )

    assert response.status_code == 200
    assert response.get_json()["success"] is True
    assert configured_device_secrets()["192.168.10.251"] == "a" * 64
    assert '"192.168.10.251"' in secret_file.read_text(encoding="utf-8")
    profiles = load_device_profiles(profile_file)
    assert profiles["192.168.10.251"]["hostname"] == "kid-laptop"
    assert profiles["192.168.10.251"]["monitored_users"] == []
    assert profiles["192.168.10.251"]["available_users"] == ["kid", "guest"]


def test_control_page_shows_reported_users_before_monitoring_is_configured(tmp_path, monkeypatch):
    secret_file = tmp_path / "device_secrets.json"
    profile_file = tmp_path / "device_profiles.json"
    secret_file.write_text('{"device-123": "' + "a" * 64 + '"}', encoding="utf-8")
    profile_file.write_text(
        '{"device-123": {"hostname": "kid-laptop", "monitored_users": [], "available_users": ["kid", "teen"]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("KID_PC_DEVICE_SECRETS_FILE", str(secret_file))
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(profile_file))
    monkeypatch.setattr("src.web_panel.query_status", lambda _device_id: None)
    discovered_pcs.clear()
    ensure_paired_devices_visible()

    response = app.test_client().get("/control/device-123")

    assert response.status_code == 200
    assert b'value="kid"' in response.data
    assert b'value="teen"' in response.data
    assert b'Waiting for the client to report local users.' not in response.data


def test_index_shows_paired_device_from_disk(tmp_path, monkeypatch):
    secret_file = tmp_path / "device_secrets.json"
    profile_file = tmp_path / "device_profiles.json"
    secret_file.write_text('{"192.168.10.251": "' + "a" * 64 + '"}', encoding="utf-8")
    profile_file.write_text(
        '{"192.168.10.251": {"hostname": "kid-laptop", "monitored_users": ["kid"]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("KID_PC_DEVICE_SECRETS_FILE", str(secret_file))
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(profile_file))
    monkeypatch.setattr("src.web_panel.query_status", lambda _ip: None)
    discovered_pcs.clear()

    response = app.test_client().get("/")

    assert response.status_code == 200
    assert b"kid-laptop" in response.data
    assert b"192.168.10.251" in response.data
    assert b"Monitored Users:" in response.data
    assert b"kid" in response.data


def test_control_page_shows_monitored_users(monkeypatch):
    discovered_pcs.clear()
    discovered_pcs["192.168.10.251"] = {
        "hostname": "kid-laptop",
        "locked": False,
        "monitored_users": ["Phil"],
    }
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {"monitored_users": ["Phil"], "daily_limit_minutes": 120, "bedtime_windows": []},
            "state": {"usage_seconds_by_user": {"DESKTOP\\Phil": 30 * 60}},
            "current_user": "DESKTOP\\Phil",
        },
    )
    monkeypatch.setattr("src.web_panel.sync_pending_command", lambda _ip: False)

    response = app.test_client().get("/control/192.168.10.251")

    assert response.status_code == 200
    assert b"Monitored Users:" in response.data
    assert b"Phil" in response.data
    assert b"Client Status:" in response.data
    assert b"Active" in response.data
    assert b"Account Usage" in response.data
    assert b"30m" in response.data
    assert b"90 minutes" in response.data
    assert b"per monitored user" in response.data
    assert b"Time Remaining:" not in response.data


def test_control_page_shows_account_usage_by_user(monkeypatch):
    discovered_pcs.clear()
    discovered_pcs["192.168.10.251"] = {
        "hostname": "kid-laptop",
        "locked": False,
        "monitored_users": ["Phil"],
    }
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {"monitored_users": ["Phil"], "daily_limit_minutes": 120, "bedtime_windows": []},
            "state": {
                "usage_seconds_by_user": {
                    "DESKTOP\\Phil": 65 * 60,
                    "DESKTOP\\foxandcat": 10 * 60,
                }
            },
            "current_user": "DESKTOP\\foxandcat",
        },
    )
    monkeypatch.setattr("src.web_panel.sync_pending_command", lambda _ip: False)

    response = app.test_client().get("/control/192.168.10.251")

    assert response.status_code == 200
    assert b"Account Usage" in response.data
    assert b"Phil" in response.data
    assert b"1h 5m" in response.data
    assert b"55 minutes" in response.data
    assert b"DESKTOP\\foxandcat" in response.data
    assert b"Active (not monitored)" in response.data


def test_control_page_shows_zero_limit_as_configured(monkeypatch):
    discovered_pcs.clear()
    discovered_pcs["192.168.10.251"] = {"hostname": "kid-laptop", "locked": False}
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {"monitored_users": ["Phil"], "daily_limit_minutes": 0, "bedtime_windows": []},
            "state": {"usage_seconds_by_user": {"DESKTOP\\Phil": 0}},
            "current_user": "DESKTOP\\Phil",
        },
    )
    monkeypatch.setattr("src.web_panel.sync_pending_command", lambda _ip: False)

    response = app.test_client().get("/control/192.168.10.251")

    assert response.status_code == 200
    assert b"0 minutes per monitored user" in response.data
    assert b"0 minutes" in response.data
    assert b"Clear All Limits" in response.data


def test_control_page_shows_monitored_user_checkboxes(monkeypatch):
    discovered_pcs.clear()
    discovered_pcs["192.168.10.251"] = {
        "hostname": "kid-laptop",
        "locked": False,
        "monitored_users": ["Phil"],
    }
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {"monitored_users": ["Phil"], "daily_limit_minutes": 120, "bedtime_windows": []},
            "state": {"usage_seconds_by_user": {"DESKTOP\\Phil": 30 * 60, "DESKTOP\\foxandcat": 10 * 60}},
            "current_user": "DESKTOP\\foxandcat",
        },
    )
    monkeypatch.setattr("src.web_panel.sync_pending_command", lambda _ip: False)

    response = app.test_client().get("/control/192.168.10.251")

    assert response.status_code == 200
    assert b"monitored-users-form" in response.data
    assert b'id="monitored-users-summary"' in response.data
    assert b'value="Phil" checked' in response.data
    assert b'value="DESKTOP\\foxandcat"' in response.data
    assert b"saveMonitoredUsers()" in response.data
    page = response.data.decode("utf-8")
    save_function = page.split("function saveMonitoredUsers()", 1)[1].split("function setQuickLimit", 1)[0]
    unlock_function = page.split("function sendTemporaryUnlock(payload)", 1)[1].split("function temporaryUnlockMinutes", 1)[0]
    assert "summary.textContent = users.length ? users.join(', ') : 'Not set';" in save_function
    assert "summary.textContent" not in unlock_function


def test_set_monitored_users_action_sends_full_policy(tmp_path, monkeypatch):
    calls = []
    desired_file = tmp_path / "desired.json"
    pending_file = tmp_path / "pending.json"
    monkeypatch.setenv("KID_PC_DESIRED_POLICIES_FILE", str(desired_file))
    monkeypatch.setenv("KID_PC_PENDING_COMMANDS_FILE", str(pending_file))
    DESIRED_POLICIES.clear()
    PENDING_COMMANDS.clear()
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {
                "device_id": "192.168.10.251",
                "policy_version": 3,
                "daily_limit_minutes": 90,
                "bedtime_windows": [{"start": "21:30", "end": "23:59"}],
                "monitored_users": ["Phil"],
                "exempt_users": [],
                "warning_minutes": [10],
                "temporary_extensions": {},
                "parent_panel_allowed_ips": [],
                "updated_at": "2026-06-28T09:00:00+08:00",
            },
            "state": {},
            "current_user": "DESKTOP\\foxandcat",
        },
    )
    monkeypatch.setattr(
        "src.web_panel.send_signed_body",
        lambda ip, body: calls.append((ip, body)) or (True, '{"success": true}'),
    )

    response = app.test_client().post(
        "/action",
        json={
            "ip": "192.168.10.251",
            "action": "set_monitored_users",
            "monitored_users": ["Phil", "DESKTOP\\foxandcat"],
        },
    )

    body = response.get_json()
    assert body["success"] is True
    assert calls[0][0] == "192.168.10.251"
    assert calls[0][1]["command"] == "apply_policy"
    assert calls[0][1]["policy"]["daily_limit_minutes"] == 90
    assert calls[0][1]["policy"]["bedtime_windows"] == [{"start": "21:30", "end": "23:59"}]
    assert calls[0][1]["policy"]["monitored_users"] == ["Phil", "DESKTOP\\foxandcat"]


def test_ensure_paired_devices_visible_keeps_existing_runtime_status(tmp_path, monkeypatch):
    secret_file = tmp_path / "device_secrets.json"
    profile_file = tmp_path / "device_profiles.json"
    secret_file.write_text('{"192.168.10.251": "' + "a" * 64 + '"}', encoding="utf-8")
    profile_file.write_text(
        '{"192.168.10.251": {"hostname": "kid-laptop", "monitored_users": ["kid"]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("KID_PC_DEVICE_SECRETS_FILE", str(secret_file))
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(profile_file))
    discovered_pcs.clear()
    discovered_pcs["192.168.10.251"] = {"hostname": "old-name", "locked": True}

    ensure_paired_devices_visible()

    assert discovered_pcs["192.168.10.251"]["hostname"] == "old-name"
    assert discovered_pcs["192.168.10.251"]["locked"] is True
    assert discovered_pcs["192.168.10.251"]["monitored_users"] == ["kid"]


def test_pair_endpoint_rejects_wrong_token(tmp_path, monkeypatch):
    secret_file = tmp_path / "device_secrets.json"
    monkeypatch.setenv("KID_PC_PAIRING_TOKEN", "pair-me")
    monkeypatch.setenv("KID_PC_DEVICE_SECRETS_FILE", str(secret_file))
    DEVICE_SECRETS.clear()

    response = app.test_client().post(
        "/api/pair",
        json={"token": "wrong", "ip": "192.168.10.251", "secret": "b" * 64},
    )

    assert response.status_code == 403
    assert not secret_file.exists()


def test_web_panel_pages_render_from_bundled_templates():
    client = app.test_client()

    index_response = client.get("/", base_url="http://192.168.10.38:5000")
    control_response = client.get("/control/192.168.10.251")

    assert index_response.status_code == 200
    assert b"Install-KidPCMonitorChild" in index_response.data
    assert control_response.status_code == 200
    assert b"setTimeout(function() { location.reload(); }, 30000);" in control_response.data


def test_locked_control_page_shows_unlock_action(monkeypatch):
    discovered_pcs.clear()
    discovered_pcs["192.168.10.251"] = {"hostname": "kid-laptop", "locked": True}
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {"monitored_users": ["kid"], "daily_limit_minutes": None, "bedtime_windows": []},
            "state": {"active_lock_reason": "manual", "usage_seconds_by_user": {}},
            "current_user": "",
        },
    )
    monkeypatch.setattr("src.web_panel.sync_pending_command", lambda _ip: False)

    response = app.test_client().get("/control/192.168.10.251")

    assert response.status_code == 200
    assert b"Unlock Computer" in response.data
    assert b"unlock-options" in response.data
    assert b"Until bedtime" in response.data
    assert b"All day" in response.data
    assert b"performAction('clear_all')" not in response.data


def test_control_page_shows_temporary_unlock_deadline(monkeypatch):
    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")
    discovered_pcs.clear()
    discovered_pcs["192.168.31.44"] = {"hostname": "kid-laptop", "locked": False}
    monkeypatch.setattr(
        "src.web_panel.query_status",
        lambda _ip: {
            "policy": {"monitored_users": ["Phil"], "daily_limit_minutes": 1, "bedtime_windows": []},
            "state": {
                "temporary_unlock_until": "2026-07-04T21:00:00+08:00",
                "usage_seconds_by_user": {"DESKTOP\\Phil": 60},
            },
            "current_user": "DESKTOP\\foxandcat",
        },
    )
    monkeypatch.setattr("src.web_panel.sync_pending_command", lambda _ip: False)

    response = app.test_client().get("/control/192.168.31.44")

    assert response.status_code == 200
    assert b"Client Status:</strong> Temporarily unlocked (until 21:00 today)" in response.data
    assert b"Temporary Unlock" in response.data
    assert b"Until 21:00 today" in response.data
    assert b"Cancel Temporary Unlock" in response.data


def test_temporary_unlock_action_sends_minutes_without_pending(monkeypatch):
    calls = []
    PENDING_COMMANDS.clear()
    monkeypatch.setattr(
        "src.web_panel.send_signed_body",
        lambda ip, body: calls.append((ip, body)) or (True, '{"success": true}'),
    )

    response = app.test_client().post(
        "/action",
        json={"ip": "192.168.10.251", "action": "temporary_unlock", "minutes": 30},
    )

    body = response.get_json()
    assert body["success"] is True
    assert body["pending"] is False
    assert calls == [("192.168.10.251", {"command": "temporary_unlock", "minutes": 30})]
    assert PENDING_COMMANDS == {}


def test_temporary_unlock_action_sends_until_bedtime(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "src.web_panel.send_signed_body",
        lambda ip, body: calls.append((ip, body)) or (True, '{"success": true}'),
    )

    response = app.test_client().post(
        "/action",
        json={"ip": "192.168.10.251", "action": "temporary_unlock", "until": "bedtime"},
    )

    body = response.get_json()
    assert body["success"] is True
    assert calls == [("192.168.10.251", {"command": "temporary_unlock", "until": "bedtime"})]


def test_cancel_temporary_unlock_action_sends_cancel_without_pending(monkeypatch):
    calls = []
    PENDING_COMMANDS.clear()
    monkeypatch.setattr(
        "src.web_panel.send_signed_body",
        lambda ip, body: calls.append((ip, body)) or (True, '{"success": true}'),
    )

    response = app.test_client().post(
        "/action",
        json={"ip": "192.168.10.251", "action": "cancel_temporary_unlock"},
    )

    body = response.get_json()
    assert body["success"] is True
    assert body["pending"] is False
    assert calls == [("192.168.10.251", {"command": "cancel_temporary_unlock"})]
    assert PENDING_COMMANDS == {}


def test_offline_temporary_unlock_is_not_saved_as_pending(tmp_path, monkeypatch):
    pending_file = tmp_path / "pending.json"
    monkeypatch.setenv("KID_PC_PENDING_COMMANDS_FILE", str(pending_file))
    monkeypatch.setattr("src.web_panel.send_signed_body", lambda _ip, _body: (False, "offline"))
    PENDING_COMMANDS.clear()

    response = app.test_client().post(
        "/action",
        json={"ip": "192.168.10.251", "action": "temporary_unlock", "minutes": 30},
    )

    body = response.get_json()
    assert body["success"] is False
    assert body["pending"] is False
    assert body["response"] == "offline"
    assert PENDING_COMMANDS == {}
    assert load_pending_commands(pending_file) == {}


def test_save_device_secret_rejects_non_hex_secret(tmp_path):
    try:
        save_device_secret("192.168.10.251", "not-hex", secrets_file=tmp_path / "secrets.json")
    except ValueError as exc:
        assert "64 hex" in str(exc)
    else:
        raise AssertionError("expected invalid secret to be rejected")


def test_panel_static_assets_are_served():
    client = app.test_client()

    css_response = client.get("/static/panel.css")
    icons_response = client.get("/static/icons.svg")
    favicon_response = client.get("/static/favicon.svg")

    assert css_response.status_code == 200
    assert b"--accent: #177a58" in css_response.data
    assert icons_response.status_code == 200
    assert b'id="shield"' in icons_response.data
    assert favicon_response.status_code == 200
