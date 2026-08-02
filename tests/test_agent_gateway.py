import json
from io import BytesIO
import zipfile

from src.agent_auth import NonceStore, sign_message, verify_message
from src.web_panel import (
    AGENT_COMMANDS,
    AGENT_STATUSES,
    AGENT_TIME_NONCES,
    AGENT_VERSION,
    app,
    load_agent_commands,
    load_agent_statuses,
    load_device_profiles,
    queue_agent_command,
    query_status,
    query_status_snapshot,
    record_agent_status,
    DESIRED_POLICIES,
    save_desired_policies,
    swift_agent_update_manifest,
)


def configure_gateway_files(tmp_path, monkeypatch):
    monkeypatch.setenv("KID_PC_PAIRING_TOKEN", "pair-me")
    monkeypatch.setenv("KID_PC_DEVICE_SECRETS_FILE", str(tmp_path / "secrets.json"))
    monkeypatch.setenv("KID_PC_DEVICE_PROFILES_FILE", str(tmp_path / "profiles.json"))
    monkeypatch.setenv("KID_PC_AGENT_COMMANDS_FILE", str(tmp_path / "commands.json"))
    monkeypatch.setenv("KID_PC_AGENT_STATUSES_FILE", str(tmp_path / "statuses.json"))
    monkeypatch.setenv("KID_PC_DESIRED_POLICIES_FILE", str(tmp_path / "desired.json"))
    AGENT_COMMANDS.clear()
    AGENT_STATUSES.clear()
    AGENT_TIME_NONCES.seen.clear()
    DESIRED_POLICIES.clear()


def test_agent_status_snapshot_persists_after_device_goes_offline(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    statuses_file = tmp_path / "statuses.json"
    status = {
        "current_user": "kid",
        "state": {"current_date": "2026-08-02", "usage_seconds_by_user": {"kid": 1800}},
    }
    record_agent_status("device-123", status, seen_at=100, statuses_file=statuses_file)

    AGENT_STATUSES.clear()
    load_agent_statuses(statuses_file)
    monkeypatch.setattr("src.web_panel.time.time", lambda: 146)

    assert query_status("device-123") is None
    assert query_status_snapshot("device-123")["status"] == status


def test_pairing_uses_stable_device_id_and_records_current_ip(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)

    response = app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": [],
        "available_users": ["kid", "teen"],
        "platform": "macos",
        "runtime": "swift",
        "architecture": "arm64",
    }, environ_base={"REMOTE_ADDR": "203.0.113.8"})

    assert response.status_code == 200
    profile = load_device_profiles()["device-123"]
    assert profile["last_ip"] == "203.0.113.8"
    assert profile["platform"] == "macos"
    assert profile["runtime"] == "swift"
    assert profile["architecture"] == "arm64"
    assert profile["monitored_users"] == []
    assert profile["available_users"] == ["kid", "teen"]


def test_repair_preserves_server_configured_users_and_reported_accounts(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    client = app.test_client()
    client.post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-pc",
        "secret": "ab" * 32,
        "monitored_users": [],
        "available_users": ["kid", "teen"],
    })
    DESIRED_POLICIES["device-123"] = {
        "device_id": "device-123",
        "policy_version": 2,
        "daily_limit_minutes": 60,
        "bedtime_windows": [],
        "monitored_users": ["kid"],
        "monitor_all_users": False,
        "exempt_users": [],
        "warning_minutes": [10],
        "temporary_extensions": {},
        "parent_panel_allowed_ips": [],
        "updated_at": "2026-07-25T12:00:00+08:00",
    }
    save_desired_policies()

    response = client.post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-pc",
        "secret": "ab" * 32,
        "monitored_users": [],
    })

    assert response.status_code == 200
    profile = load_device_profiles()["device-123"]
    assert profile["monitored_users"] == ["kid"]
    assert profile["available_users"] == ["kid", "teen"]


def test_authenticated_poll_receives_command_and_updates_cached_status(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": ["kid"],
    })
    command = queue_agent_command("device-123", {"command": "lock", "reason": "manual"})
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": AGENT_VERSION,
        "status": {"current_user": "kid", "policy": None, "state": {}},
        "results": [],
    }, bytes.fromhex("ab" * 32))

    response = app.test_client().post("/api/agent/poll", json=envelope)

    assert response.status_code == 200
    body = verify_message(
        response.get_json(),
        bytes.fromhex("ab" * 32),
        now=None,
        nonce_store=NonceStore(),
    )
    assert body["command"] == command
    assert isinstance(body["server_time"], int)
    assert body["timezone"] == "UTC"
    assert query_status("device-123")["current_user"] == "kid"


def test_time_bootstrap_accepts_skewed_authenticated_request(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": ["kid"],
    })
    secret = bytes.fromhex("ab" * 32)
    challenge = "challenge-0123456789abcdef"
    envelope = sign_message({
        "device_id": "device-123",
        "challenge": challenge,
    }, secret, now=1)

    response = app.test_client().post("/api/agent/time", json=envelope)

    assert response.status_code == 200
    body = verify_message(
        response.get_json(),
        secret,
        now=1,
        nonce_store=NonceStore(),
        max_skew_seconds=None,
    )
    assert body["challenge"] == challenge
    assert body["timezone"] == "Asia/Shanghai"
    assert isinstance(body["server_time"], int)


def test_time_bootstrap_rejects_invalid_signature(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": ["kid"],
    })

    response = app.test_client().post("/api/agent/time", json={
        "body": {"device_id": "device-123", "challenge": "a" * 32},
        "timestamp": 1,
        "nonce": "bad",
        "signature": "bad",
    })

    assert response.status_code == 403


def test_poll_preserves_original_pairing_timestamp(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": ["kid"],
    })
    paired_at = load_device_profiles()["device-123"]["paired_at"]
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": AGENT_VERSION,
        "status": {"current_user": "kid", "policy": None, "state": {}},
        "results": [],
    }, bytes.fromhex("ab" * 32))

    app.test_client().post("/api/agent/poll", json=envelope, environ_base={"REMOTE_ADDR": "203.0.113.9"})

    profile = load_device_profiles()["device-123"]
    assert profile["paired_at"] == paired_at
    assert profile["last_ip"] == "203.0.113.9"


def test_poll_ack_removes_persisted_command(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": ["kid"],
    })
    command = queue_agent_command("device-123", {"command": "message", "message": "Hi"})
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": AGENT_VERSION,
        "status": {"current_user": "kid", "policy": None, "state": {}},
        "results": [{"command_id": command["id"], "success": True, "body": {"message_sent": True}}],
    }, bytes.fromhex("ab" * 32))

    response = app.test_client().post("/api/agent/poll", json=envelope)

    assert response.status_code == 200
    AGENT_COMMANDS.clear()
    assert load_agent_commands() == {}


def test_old_agent_receives_signed_update_manifest(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": ["kid"],
    })
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": "0.1.0",
        "status": {"current_user": "kid", "policy": None, "state": {}},
        "results": [],
    }, bytes.fromhex("ab" * 32))

    response = app.test_client().post("/api/agent/poll", json=envelope)
    body = verify_message(response.get_json(), bytes.fromhex("ab" * 32), None, NonceStore())

    assert body["update"]["version"] == AGENT_VERSION
    assert len(body["update"]["sha256"]) == 64
    assert f"/api/agent/package/{AGENT_VERSION}" in body["update"]["url"]


def test_swift_agent_receives_native_update_manifest(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "platform": "macos",
        "runtime": "swift",
        "architecture": "arm64",
    })
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": "0.1.0",
        "runtime": "swift",
        "architecture": "arm64",
        "status": {"current_user": "kid", "policy": None, "state": {}},
        "results": [],
    }, bytes.fromhex("ab" * 32))
    monkeypatch.setattr(
        "src.web_panel.swift_agent_update_manifest",
        lambda architecture: {
            "version": AGENT_VERSION,
            "url": f"https://downloads.example/kidpc-monitor-{architecture}",
            "sha256": "c" * 64,
        },
    )

    response = app.test_client().post("/api/agent/poll", json=envelope)
    body = verify_message(response.get_json(), bytes.fromhex("ab" * 32), None, NonceStore())

    assert body["update"] == {
        "version": AGENT_VERSION,
        "url": "https://downloads.example/kidpc-monitor-arm64",
        "sha256": "c" * 64,
    }
    profile = load_device_profiles()["device-123"]
    assert profile["runtime"] == "swift"
    assert profile["architecture"] == "arm64"


def test_stale_old_agent_receives_upgrade_only_response(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "platform": "macos",
        "runtime": "swift",
        "architecture": "arm64",
    })
    secret = bytes.fromhex("ab" * 32)
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": "0.4.7",
        "runtime": "swift",
        "architecture": "arm64",
        "status": {"current_user": "kid", "state": {}},
        "results": [],
    }, secret, now=1)
    monkeypatch.setattr(
        "src.web_panel.swift_agent_update_manifest",
        lambda architecture: {
            "version": AGENT_VERSION,
            "url": f"https://downloads.example/kidpc-monitor-{architecture}",
            "sha256": "c" * 64,
        },
    )

    response = app.test_client().post("/api/agent/poll", json=envelope)

    assert response.status_code == 200
    body = verify_message(response.get_json(), secret, now=1, nonce_store=NonceStore())
    assert body["command"] is None
    assert body["update"]["version"] == AGENT_VERSION
    assert "device-123" not in AGENT_STATUSES


def test_stale_current_agent_is_rejected(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
    })
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": AGENT_VERSION,
        "status": {},
        "results": [],
    }, bytes.fromhex("ab" * 32), now=1)

    response = app.test_client().post("/api/agent/poll", json=envelope)

    assert response.status_code == 403
    assert "stale timestamp" in response.get_json()["error"]


def test_swift_update_manifest_reads_release_checksum(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return ("a" * 64 + "  kidpc-monitor-macos-arm64\n").encode("ascii")

    calls = []
    monkeypatch.setenv("KID_PC_SWIFT_RELEASE_BASE", "https://downloads.example/swift-v9.0.0")

    manifest = swift_agent_update_manifest(
        "arm64",
        version="9.0.0",
        opener=lambda url, timeout: calls.append((url, timeout)) or Response(),
    )

    assert manifest == {
        "version": "9.0.0",
        "url": "https://downloads.example/swift-v9.0.0/kidpc-monitor-macos-arm64",
        "sha256": "a" * 64,
    }
    assert calls == [("https://downloads.example/swift-v9.0.0/kidpc-monitor-macos-arm64.sha256", 15)]


def test_agent_package_endpoint_contains_cross_platform_runtime():
    response = app.test_client().get(f"/api/agent/package/{AGENT_VERSION}")

    assert response.status_code == 200
    with zipfile.ZipFile(BytesIO(response.data)) as archive:
        names = set(archive.namelist())
    assert "src/windows_service.py" in names
    assert "src/macos_agent.py" in names
    assert "src/version.py" in names


def test_poll_requeues_newer_desired_policy(tmp_path, monkeypatch):
    configure_gateway_files(tmp_path, monkeypatch)
    app.test_client().post("/api/pair", json={
        "token": "pair-me",
        "device_id": "device-123",
        "hostname": "kid-mac",
        "secret": "ab" * 32,
        "monitored_users": ["kid"],
    })
    DESIRED_POLICIES["device-123"] = {
        "device_id": "device-123",
        "policy_version": 5,
        "daily_limit_minutes": 60,
        "bedtime_windows": [],
        "monitored_users": ["kid"],
        "monitor_all_users": False,
        "exempt_users": [],
        "warning_minutes": [10],
        "temporary_extensions": {},
        "parent_panel_allowed_ips": [],
        "updated_at": "2026-07-25T12:00:00+08:00",
    }
    save_desired_policies()
    envelope = sign_message({
        "device_id": "device-123",
        "agent_version": AGENT_VERSION,
        "status": {"current_user": "kid", "policy_version": 1, "policy": None, "state": {}},
        "results": [],
    }, bytes.fromhex("ab" * 32))

    response = app.test_client().post("/api/agent/poll", json=envelope)
    body = verify_message(response.get_json(), bytes.fromhex("ab" * 32), None, NonceStore())

    assert body["command"]["body"]["command"] == "apply_policy"
    assert body["command"]["body"]["policy"]["policy_version"] == 5
