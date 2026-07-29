from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agent_polling import AgentPoller, run_polling_loop
from src.agent_update import silent_update_handler
from src.event_log import append_event
from src.helper_ipc import append_command, clear_command_file
from src.kid_service import KidServiceCore, continuous_uptime
from src.macos_paths import (
    COMMAND_RESULTS_PATH,
    DEVICE_ID_PATH,
    EVENT_LOG_PATH,
    HELPER_COMMAND_PATH,
    POLICY_PATH,
    PROGRAM_DIR,
    SECRET_PATH,
    SERVER_URL_PATH,
    STATE_PATH,
)
from src.macos_sessions import current_interactive_username, lock_active_session, schedule_shutdown


def load_secret() -> bytes:
    return bytes.fromhex(Path(SECRET_PATH).read_text(encoding="utf-8").strip())


def send_helper_message(message: dict) -> None:
    append_command(HELPER_COMMAND_PATH, message)
    os.chmod(HELPER_COMMAND_PATH, 0o644)


def clear_helper_messages() -> None:
    clear_command_file(HELPER_COMMAND_PATH)
    os.chmod(HELPER_COMMAND_PATH, 0o644)


def build_core() -> KidServiceCore:
    return KidServiceCore(
        policy_path=POLICY_PATH,
        state_path=STATE_PATH,
        username_provider=current_interactive_username,
        now_provider=lambda: datetime.now().astimezone(),
        helper_sender=send_helper_message,
        helper_clearer=clear_helper_messages,
        session_locker=lock_active_session,
        shutdown_sender=schedule_shutdown,
        event_logger=lambda event_type, data: append_event(EVENT_LOG_PATH, event_type, data),
        monotonic_provider=continuous_uptime,
        require_trusted_time=True,
    )


def build_poller(core: KidServiceCore) -> AgentPoller:
    return AgentPoller(
        server_url=SERVER_URL_PATH.read_text(encoding="utf-8").strip(),
        device_id=DEVICE_ID_PATH.read_text(encoding="utf-8").strip(),
        secret=load_secret(),
        status_provider=lambda: core.handle_status({}),
        handlers=core.handlers(),
        update_handler=silent_update_handler(PROGRAM_DIR),
        result_path=COMMAND_RESULTS_PATH,
        now=core.trusted_unix_time,
        time_handler=core.synchronize_time,
    )


def run_agent(stop_event=None, poll_interval_seconds: int = 5) -> None:
    core = build_core()
    run_polling_loop(
        core,
        build_poller(core),
        error_handler=lambda exc: append_event(EVENT_LOG_PATH, "agent.poll_failed", {"error": str(exc)}),
        stop_event=stop_event,
        poll_interval_seconds=poll_interval_seconds,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--poll-seconds", type=int, default=5)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if sys.platform != "darwin":
        print("macos_agent.py can only run on macOS.", file=sys.stderr)
        return 1
    if args.once:
        build_core().tick()
        return 0
    run_agent(poll_interval_seconds=args.poll_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
