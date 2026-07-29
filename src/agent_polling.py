from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Callable
from urllib.request import Request, urlopen
import uuid

from src.agent_auth import NonceStore, sign_message, verify_message
from src.agent_update import is_newer_version
from src.version import AGENT_VERSION


Transport = Callable[[dict], dict]


class AgentPoller:
    def __init__(
        self,
        server_url: str,
        device_id: str,
        secret: bytes,
        status_provider: Callable[[], dict],
        handlers: dict[str, Callable[[dict], dict]],
        transport: Transport | None = None,
        update_handler: Callable[[dict], None] | None = None,
        result_path: str | Path | None = None,
        agent_version: str = AGENT_VERSION,
        now: Callable[[], int | None] | None = None,
        time_transport: Transport | None = None,
        time_handler: Callable[[int, str], None] | None = None,
        local_now: Callable[[], int] | None = None,
    ):
        self.server_url = server_url.rstrip("/")
        self.device_id = device_id
        self.secret = secret
        self.status_provider = status_provider
        self.handlers = handlers
        self.transport = transport or self._http_transport
        self.update_handler = update_handler or (lambda _manifest: None)
        self.agent_version = agent_version
        self.now = now or (lambda: int(time.time()))
        self.time_transport = time_transport or self._http_time_transport
        self.time_handler = time_handler
        self.local_now = local_now or (lambda: int(time.time()))
        self.response_nonces = NonceStore()
        self.pending_results: list[dict] = []
        self.completed_command_ids: set[str] = set()
        self.result_path = Path(result_path) if result_path else None
        self._load_results()

    def _load_results(self) -> None:
        if self.result_path is None or not self.result_path.exists():
            return
        try:
            data = json.loads(self.result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self.pending_results = list(data.get("pending_results") or [])
        self.completed_command_ids = set(data.get("completed_command_ids") or [])

    def _save_results(self) -> None:
        if self.result_path is None:
            return
        self.result_path.parent.mkdir(parents=True, exist_ok=True)
        completed = list(self.completed_command_ids)[-100:]
        self.result_path.write_text(json.dumps({
            "pending_results": self.pending_results,
            "completed_command_ids": completed,
        }, sort_keys=True), encoding="utf-8")

    def _http_transport(self, envelope: dict) -> dict:
        request = Request(
            f"{self.server_url}/api/agent/poll",
            data=json.dumps(envelope).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": f"KidPCMonitor/{self.agent_version}"},
            method="POST",
        )
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def _http_time_transport(self, envelope: dict) -> dict:
        request = Request(
            f"{self.server_url}/api/agent/time",
            data=json.dumps(envelope).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": f"KidPCMonitor/{self.agent_version}"},
            method="POST",
        )
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def poll_once(self) -> bool:
        now = self.now()
        if now is None:
            raise ValueError("trusted time is unavailable")
        sent_results = list(self.pending_results)
        request_body = {
            "device_id": self.device_id,
            "agent_version": self.agent_version,
            "status": self.status_provider(),
            "results": sent_results,
        }
        response_envelope = self.transport(sign_message(request_body, self.secret, now=now))
        response = verify_message(
            response_envelope,
            self.secret,
            now=now,
            nonce_store=self.response_nonces,
        )
        self._apply_trusted_time(response, response_envelope)
        if sent_results:
            self.pending_results = self.pending_results[len(sent_results):]
            self.completed_command_ids.difference_update(
                str(result.get("command_id"))
                for result in sent_results
                if result.get("command_id")
            )
            self._save_results()
        update = response.get("update")
        if update and is_newer_version(str(update.get("version", "0")), self.agent_version):
            self.update_handler(update)
        command = response.get("command")
        if command:
            self._execute_command(command)
        return True

    def synchronize_time(self) -> bool:
        challenge = uuid.uuid4().hex
        request_body = {"device_id": self.device_id, "challenge": challenge}
        response_envelope = self.time_transport(
            sign_message(request_body, self.secret, now=self.local_now())
        )
        response = verify_message(
            response_envelope,
            self.secret,
            now=self.local_now(),
            nonce_store=self.response_nonces,
            max_skew_seconds=None,
        )
        if response.get("challenge") != challenge:
            raise ValueError("invalid time challenge")
        self._apply_trusted_time(response, response_envelope, required=True)
        return True

    def _apply_trusted_time(self, response: dict, envelope: dict, required: bool = False) -> None:
        if self.time_handler is None and not required:
            return
        server_time = response.get("server_time")
        timezone_name = response.get("timezone")
        if (
            not isinstance(server_time, int)
            or not isinstance(timezone_name, str)
            or server_time != int(envelope.get("timestamp", -1))
        ):
            raise ValueError("invalid trusted time response")
        if self.time_handler is None:
            raise ValueError("trusted time handler is unavailable")
        self.time_handler(server_time, timezone_name)

    def _execute_command(self, command: dict) -> None:
        command_id = str(command["id"])
        if command_id in self.completed_command_ids:
            return
        body = dict(command["body"])
        command_name = body.get("command")
        try:
            if command_name not in self.handlers:
                raise ValueError(f"unknown command: {command_name}")
            result = {
                "command_id": command_id,
                "success": True,
                "body": self.handlers[command_name](body),
            }
        except Exception as exc:
            result = {"command_id": command_id, "success": False, "error": str(exc)}
        self.completed_command_ids.add(command_id)
        self.pending_results.append(result)
        self._save_results()


def run_polling_loop(
    core,
    poller: AgentPoller,
    refresh: Callable[[], None] | None = None,
    error_handler: Callable[[Exception], None] | None = None,
    stop_event=None,
    poll_interval_seconds: int = 5,
) -> None:
    next_poll_at = 0.0
    last_error = None
    while True:
        if refresh is not None:
            refresh()
        now = time.monotonic()
        requires_trusted_time = bool(getattr(core, "require_trusted_time", False))
        if requires_trusted_time and not core.has_trusted_time and now >= next_poll_at:
            try:
                poller.synchronize_time()
                last_error = None
            except Exception as exc:
                error_value = str(exc)
                if error_handler is not None and error_value != last_error:
                    error_handler(exc)
                last_error = error_value
                next_poll_at = time.monotonic() + poll_interval_seconds
        core.tick()
        now = time.monotonic()
        if now >= next_poll_at and (not requires_trusted_time or core.has_trusted_time):
            try:
                poller.poll_once()
                delay = 0 if poller.pending_results else poll_interval_seconds
                last_error = None
            except Exception as exc:
                error_value = str(exc)
                if error_handler is not None and error_value != last_error:
                    error_handler(exc)
                last_error = error_value
                delay = poll_interval_seconds
            next_poll_at = time.monotonic() + delay
        if stop_event is None:
            time.sleep(1)
        elif stop_event.wait(1):
            return
