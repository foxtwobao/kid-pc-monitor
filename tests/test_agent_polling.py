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
