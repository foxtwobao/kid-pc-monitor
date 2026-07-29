import pytest

from src.agent_auth import sign_message
from src.agent_polling import AgentPoller


def test_poller_executes_command_and_reports_result_on_next_poll():
    secret = b"agent-secret"
    requests = []
    responses = [
        {"command": {"id": "cmd-1", "body": {"command": "lock", "reason": "manual"}}},
        {"command": None},
    ]

    def transport(envelope):
        requests.append(envelope["body"])
        return sign_message(responses.pop(0), secret)

    handled = []
    poller = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=secret,
        status_provider=lambda: {"current_user": "kid"},
        handlers={"lock": lambda body: handled.append(body) or {"lock_requested": True}},
        transport=transport,
        agent_version="1.0.0",
    )

    assert poller.poll_once() is True
    assert handled == [{"command": "lock", "reason": "manual"}]
    assert poller.poll_once() is True
    assert requests[1]["results"] == [{
        "command_id": "cmd-1",
        "success": True,
        "body": {"lock_requested": True},
    }]


def test_poller_rejects_invalid_server_signature():
    poller = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=b"agent-secret",
        status_provider=lambda: {},
        handlers={},
        transport=lambda _envelope: {"body": {}, "timestamp": 1, "nonce": "bad", "signature": "bad"},
        now=lambda: 1,
    )

    with pytest.raises(Exception, match="signature"):
        poller.poll_once()


def test_poller_bootstraps_trusted_time_without_local_clock():
    secret = b"agent-secret"
    synchronized = []

    def time_transport(envelope):
        challenge = envelope["body"]["challenge"]
        return sign_message({
            "server_time": 2_000_000_000,
            "timezone": "Asia/Shanghai",
            "challenge": challenge,
        }, secret, now=2_000_000_000)

    poller = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=secret,
        status_provider=lambda: {},
        handlers={},
        time_transport=time_transport,
        time_handler=lambda server_time, timezone: synchronized.append((server_time, timezone)),
        local_now=lambda: 1,
    )

    assert poller.synchronize_time() is True
    assert synchronized == [(2_000_000_000, "Asia/Shanghai")]


def test_poller_refreshes_trusted_time_from_normal_poll():
    secret = b"agent-secret"
    synchronized = []
    response = sign_message({
        "command": None,
        "server_time": 2_000_000_000,
        "timezone": "UTC",
        "challenge": None,
    }, secret, now=2_000_000_000)
    poller = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=secret,
        status_provider=lambda: {},
        handlers={},
        transport=lambda _envelope: response,
        time_handler=lambda server_time, timezone: synchronized.append((server_time, timezone)),
        now=lambda: 2_000_000_000,
    )

    poller.poll_once()

    assert synchronized == [(2_000_000_000, "UTC")]


def test_poller_rejects_time_response_for_another_challenge():
    secret = b"agent-secret"
    poller = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=secret,
        status_provider=lambda: {},
        handlers={},
        time_transport=lambda _envelope: sign_message({
            "server_time": 2_000_000_000,
            "timezone": "UTC",
            "challenge": "wrong-challenge",
        }, secret, now=2_000_000_000),
        time_handler=lambda _server_time, _timezone: None,
        local_now=lambda: 1,
    )

    with pytest.raises(ValueError, match="challenge"):
        poller.synchronize_time()


def test_poller_applies_newer_update_manifest():
    secret = b"agent-secret"
    updates = []
    response = sign_message({
        "command": None,
        "update": {
            "version": "2.0.0",
            "url": "https://parent.example/api/agent/package/2.0.0",
            "sha256": "abc",
        },
    }, secret)
    poller = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=secret,
        status_provider=lambda: {},
        handlers={},
        transport=lambda _envelope: response,
        update_handler=updates.append,
        agent_version="1.0.0",
    )

    poller.poll_once()

    assert updates == [response["body"]["update"]]


def test_poller_persists_unacknowledged_command_result(tmp_path):
    secret = b"agent-secret"
    result_path = tmp_path / "results.json"
    response = sign_message({
        "command": {"id": "cmd-1", "body": {"command": "lock"}},
        "update": None,
    }, secret)
    first = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=secret,
        status_provider=lambda: {},
        handlers={"lock": lambda _body: {"lock_requested": True}},
        transport=lambda _envelope: response,
        result_path=result_path,
    )

    first.poll_once()
    restored = AgentPoller(
        server_url="https://parent.example",
        device_id="device-1",
        secret=secret,
        status_provider=lambda: {},
        handlers={},
        transport=lambda _envelope: sign_message({"command": None}, secret),
        result_path=result_path,
    )

    assert restored.pending_results[0]["command_id"] == "cmd-1"
    assert "cmd-1" in restored.completed_command_ids
