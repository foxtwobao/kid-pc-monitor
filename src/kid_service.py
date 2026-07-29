from __future__ import annotations

from datetime import datetime, timedelta, time as datetime_time
import json
import os
from pathlib import Path
import time
from typing import Callable
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.enforcement import (
    evaluate_policy,
    evaluate_policy_without_trusted_time,
    remaining_daily_limit_minutes,
    user_is_monitored,
)
from src.policy import BedtimeWindow, Policy
from src.state_store import AgentState, StateStore, atomic_write_json


def continuous_uptime() -> float:
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


class KidServiceCore:
    def __init__(
        self,
        policy_path: str | Path,
        state_path: str | Path,
        username_provider: Callable[[], str],
        now_provider: Callable[[], datetime],
        helper_sender: Callable[[dict], None],
        helper_clearer: Callable[[], None] | None = None,
        session_locker: Callable[[list[str]], None] | None = None,
        shutdown_sender: Callable[[int], None] | None = None,
        event_logger: Callable[[str, dict], None] | None = None,
        monotonic_provider: Callable[[], float] | None = None,
        maximum_usage_tick_interval: float = 60,
        require_trusted_time: bool = False,
        runtime_session_id: str | None = None,
    ):
        self.policy_path = Path(policy_path)
        self.state_store = StateStore(state_path)
        self.username_provider = username_provider
        self.now_provider = now_provider
        self.helper_sender = helper_sender
        self.helper_clearer = helper_clearer or (lambda: None)
        self.session_locker = session_locker or (lambda _users: None)
        self.shutdown_sender = shutdown_sender or self.default_shutdown_sender
        self.event_logger = event_logger or (lambda _event_type, _data: None)
        self.monotonic_provider = monotonic_provider
        self.maximum_usage_tick_interval = maximum_usage_tick_interval
        self.require_trusted_time = require_trusted_time
        self.runtime_session_id = runtime_session_id or uuid.uuid4().hex
        self.state = self.state_store.load(rollover=not require_trusted_time)
        self.sent_warnings: set[int] = set()
        self.last_tick_at: float | None = None
        self.last_tick_username: str | None = None
        self.last_remaining_minutes: int | None = None
        self.remaining_was_limited = False
        if require_trusted_time and monotonic_provider is None:
            raise ValueError("monotonic_provider is required when trusted time is enforced")

    @property
    def has_trusted_time(self) -> bool:
        return self.trusted_now() is not None

    def trusted_now(self) -> datetime | None:
        if self.monotonic_provider is None:
            return None
        server_time = self.state.trusted_server_time
        anchor_uptime = self.state.trusted_uptime_seconds
        timezone_name = self.state.trusted_timezone
        if server_time is None or anchor_uptime is None or not timezone_name:
            return None
        if self.state.trusted_session_id != self.runtime_session_id:
            return None
        uptime = float(self.monotonic_provider())
        if uptime < anchor_uptime:
            return None
        try:
            timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError:
            return None
        return datetime.fromtimestamp(server_time + uptime - anchor_uptime, tz=timezone)

    def trusted_unix_time(self) -> int | None:
        now = self.trusted_now()
        return int(now.timestamp()) if now is not None else None

    def synchronize_time(self, server_time: int, timezone_name: str) -> None:
        if self.monotonic_provider is None:
            raise ValueError("monotonic clock is required for trusted time")
        try:
            ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("invalid trusted timezone") from exc
        uptime = float(self.monotonic_provider())
        self.replace_state(
            trusted_server_time=int(server_time),
            trusted_uptime_seconds=uptime,
            trusted_timezone=timezone_name,
            trusted_session_id=self.runtime_session_id,
        )
        now = self.trusted_now()
        if now is None:
            raise ValueError("trusted time anchor is unavailable")
        previous_date = self.state.current_date
        self.state = self.state.for_today(now.date().isoformat())
        if self.state.current_date != previous_date:
            self.last_tick_at = None
            self.last_tick_username = None
        self.state_store.save(self.state)

    def effective_now(self) -> datetime | None:
        if self.require_trusted_time:
            return self.trusted_now()
        return self.now_provider()

    def command_now(self) -> datetime:
        now = self.effective_now()
        if now is None:
            raise ValueError("trusted time is unavailable")
        return now

    def tick_time(self, now: datetime | None) -> float:
        if self.monotonic_provider is not None:
            return float(self.monotonic_provider())
        if now is None:
            return continuous_uptime()
        return now.timestamp()

    @staticmethod
    def default_shutdown_sender(seconds: int) -> None:
        os.system(f'shutdown /s /t {seconds} /c "Computer will shutdown in {seconds} seconds"')

    def load_policy(self) -> Policy | None:
        if not self.policy_path.exists():
            return None
        return Policy.from_dict(json.loads(self.policy_path.read_text(encoding="utf-8-sig")))

    def save_policy(self, policy: Policy) -> None:
        policy.validate()
        atomic_write_json(self.policy_path, policy.to_dict())

    def default_policy(self) -> Policy:
        return Policy(
            device_id="local-device",
            policy_version=0,
            daily_limit_minutes=None,
            bedtime_windows=[],
            monitored_users=[],
            monitor_all_users=False,
            exempt_users=[],
            warning_minutes=[10],
            temporary_extensions={},
            parent_panel_allowed_ips=[],
            updated_at=self.command_now().isoformat(),
        )

    def next_policy(self, **changes) -> Policy:
        current = self.load_policy() or self.default_policy()
        data = current.to_dict()
        data.update(changes)
        data["policy_version"] = current.policy_version + 1
        data["updated_at"] = self.command_now().isoformat()
        return Policy.from_dict(data)

    def lock_targets(self, policy: Policy | None, username: str) -> list[str]:
        if policy is None:
            return [username] if username else []
        if policy.monitor_all_users:
            return [username] if username and user_is_monitored(policy, username) else []
        return list(policy.monitored_users)

    @staticmethod
    def policy_has_targets(policy: Policy | None) -> bool:
        return policy is None or policy.monitor_all_users or bool(policy.monitored_users)

    def replace_state(self, **changes) -> None:
        data = self.state.to_dict()
        data.update(changes)
        self.state = AgentState.from_dict(data)

    def tick(self) -> None:
        policy = self.load_policy()
        if policy is None:
            return
        now = self.effective_now()
        if now is not None:
            today = now.date().isoformat()
            if self.require_trusted_time or self.state.current_date < today:
                self.state = self.state.for_today(today)
        else:
            self.state = self.state.repair_impossible_usage()
        tick_time = self.tick_time(now)
        username = self.username_provider()
        if not username:
            self.last_tick_at = None
            self.last_tick_username = None
            self.state_store.save(self.state)
            return
        self.account_usage(username, tick_time)
        self.send_remaining_if_changed(policy, username)
        decision = (
            evaluate_policy(policy, self.state, username, now)
            if now is not None
            else evaluate_policy_without_trusted_time(policy, self.state, username)
        )
        if decision.should_lock:
            if decision.reason == "manual" and not self.policy_has_targets(policy):
                self.helper_clearer()
                self.replace_state(active_lock_reason=None, last_policy_version=policy.policy_version)
                self.state_store.save(self.state)
                return
            target_users = self.lock_targets(policy, username) if decision.reason == "manual" else [username]
            self.request_lock(decision.reason or "unknown", target_users)
            if self.state.active_lock_reason != decision.reason:
                self.event_logger("lock.requested", {"reason": decision.reason or "unknown"})
            self.replace_state(active_lock_reason=decision.reason, last_policy_version=policy.policy_version)
        elif decision.warning_minutes is not None and decision.warning_minutes not in self.sent_warnings:
            self.sent_warnings.add(decision.warning_minutes)
            self.helper_sender({
                "type": "warning",
                "minutes": decision.warning_minutes,
                "users": [username],
            })
        elif self.state.active_lock_reason == "manual":
            self.request_lock("manual", self.lock_targets(policy, username))
        elif self.state.active_lock_reason is not None:
            self.helper_clearer()
            self.replace_state(active_lock_reason=None, last_policy_version=policy.policy_version)
        self.state_store.save(self.state)

    def send_remaining_if_changed(self, policy: Policy, username: str) -> None:
        remaining_minutes = remaining_daily_limit_minutes(policy, self.state, username)
        if remaining_minutes is None:
            if self.remaining_was_limited:
                self.remaining_was_limited = False
                self.last_remaining_minutes = None
                self.helper_sender({"type": "remaining", "minutes": None, "users": [username]})
            return
        if remaining_minutes == self.last_remaining_minutes and self.remaining_was_limited:
            return
        self.last_remaining_minutes = remaining_minutes
        self.remaining_was_limited = True
        self.helper_sender({"type": "remaining", "minutes": remaining_minutes, "users": [username]})

    def account_usage(self, username: str, tick_time: float) -> None:
        if self.last_tick_at is None or self.last_tick_username != username:
            self.last_tick_at = tick_time
            self.last_tick_username = username
            return
        elapsed_seconds = tick_time - self.last_tick_at
        self.last_tick_at = tick_time
        self.last_tick_username = username
        if elapsed_seconds <= 0 or elapsed_seconds > self.maximum_usage_tick_interval:
            if elapsed_seconds > self.maximum_usage_tick_interval:
                self.event_logger("usage.interval_discarded", {"seconds": int(elapsed_seconds)})
            return
        usage = dict(self.state.usage_seconds_by_user)
        usage[username] = usage.get(username, 0) + int(elapsed_seconds)
        self.replace_state(usage_seconds_by_user=usage)

    def request_lock(self, reason: str, users: list[str] | None = None) -> bool:
        if users is not None and not users:
            return False
        target_users = users or []
        message = {"type": "lock", "reason": reason}
        if target_users:
            message["users"] = target_users
        self.helper_sender(message)
        try:
            self.session_locker(target_users)
        except Exception as exc:
            self.event_logger("lock.session_locker_failed", {"error": str(exc)})
        return True

    def handle_status(self, _body: dict) -> dict:
        policy = self.load_policy()
        return {
            "policy_version": policy.policy_version if policy else 0,
            "policy": policy.to_dict() if policy else None,
            "state": self.state.to_dict(),
            "current_user": self.username_provider(),
            "time_trusted": self.has_trusted_time,
        }

    def handle_apply_policy(self, body: dict) -> dict:
        policy = Policy.from_dict(body["policy"])
        return self.accept_policy(policy)

    def accept_policy(self, policy: Policy) -> dict:
        self.save_policy(policy)
        changes = {"last_policy_version": policy.policy_version}
        if not self.policy_has_targets(policy) and self.state.active_lock_reason == "manual":
            self.helper_clearer()
            changes["active_lock_reason"] = None
        self.replace_state(**changes)
        self.state_store.save(self.state)
        self.event_logger("policy.accepted", {"version": policy.policy_version})
        return {"accepted_policy_version": policy.policy_version}

    def handle_set_limit(self, body: dict) -> dict:
        policy = self.next_policy(daily_limit_minutes=int(body["minutes"]))
        self.sent_warnings.clear()
        response = self.accept_policy(policy)
        response["daily_limit_minutes"] = policy.daily_limit_minutes
        return response

    def handle_add_lock_time(self, body: dict) -> dict:
        lock_time = body["time"]
        current = self.load_policy() or self.default_policy()
        windows = current.bedtime_windows + [BedtimeWindow(start=lock_time, end="23:59")]
        policy = self.next_policy(bedtime_windows=[window.to_dict() for window in windows])
        response = self.accept_policy(policy)
        response["lock_times"] = [window.start for window in policy.bedtime_windows]
        return response

    def handle_clear_usage_limit(self, _body: dict) -> dict:
        policy = self.next_policy(daily_limit_minutes=None)
        return self.accept_policy(policy)

    def handle_clear_lock_times(self, _body: dict) -> dict:
        policy = self.next_policy(bedtime_windows=[])
        return self.accept_policy(policy)

    def handle_clear_all(self, _body: dict) -> dict:
        policy = self.next_policy(daily_limit_minutes=None, bedtime_windows=[])
        response = self.accept_policy(policy)
        self.helper_clearer()
        self.replace_state(active_lock_reason=None, temporary_unlock_until=None)
        self.state_store.save(self.state)
        return response

    def temporary_unlock_deadline(self, body: dict) -> datetime:
        now = self.command_now()
        if "minutes" in body:
            minutes = int(body["minutes"])
            if minutes < 1:
                raise ValueError("temporary unlock minutes must be positive")
            return now + timedelta(minutes=minutes)
        until = body.get("until")
        if until == "bedtime":
            return self.next_bedtime_deadline(now)
        if until == "end_of_day":
            return self.end_of_day(now)
        raise ValueError("temporary unlock requires minutes or until")

    def next_bedtime_deadline(self, now: datetime) -> datetime:
        policy = self.load_policy()
        if policy is None:
            return self.end_of_day(now)
        candidates = []
        for window in policy.bedtime_windows:
            hour, minute = map(int, window.start.split(":"))
            deadline = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if deadline > now:
                candidates.append(deadline)
        return min(candidates) if candidates else self.end_of_day(now)

    @staticmethod
    def end_of_day(now: datetime) -> datetime:
        return datetime.combine(now.date(), datetime_time(23, 59, 59), tzinfo=now.tzinfo)

    def handle_temporary_unlock(self, body: dict) -> dict:
        deadline = self.temporary_unlock_deadline(body)
        deadline_value = deadline.isoformat()
        self.helper_clearer()
        self.replace_state(active_lock_reason=None, temporary_unlock_until=deadline_value)
        self.state_store.save(self.state)
        self.event_logger("temporary_unlock.granted", {"until": deadline_value})
        return {"temporary_unlock_until": deadline_value}

    def handle_cancel_temporary_unlock(self, _body: dict) -> dict:
        self.replace_state(temporary_unlock_until=None)
        self.state_store.save(self.state)
        self.event_logger("temporary_unlock.cancelled", {})
        return {"temporary_unlock_cancelled": True}

    def handle_lock(self, body: dict) -> dict:
        reason = body.get("reason", "manual")
        policy = self.load_policy()
        if not self.policy_has_targets(policy):
            return {"lock_requested": False, "reason": reason}
        self.request_lock(reason, self.lock_targets(policy, self.username_provider()))
        self.replace_state(active_lock_reason=reason, temporary_unlock_until=None)
        self.state_store.save(self.state)
        self.event_logger("lock.requested", {"reason": reason})
        return {"lock_requested": True, "reason": reason}

    def handle_message(self, body: dict) -> dict:
        text = str(body.get("message", ""))
        policy = self.load_policy()
        if not self.policy_has_targets(policy):
            return {"message_sent": False}
        users = self.lock_targets(policy, self.username_provider())
        if not users:
            return {"message_sent": False}
        message = {"type": "message", "text": text}
        if users:
            message["users"] = users
        self.helper_sender(message)
        self.event_logger("message.sent", {"length": len(text)})
        return {"message_sent": True}

    def handle_shutdown(self, body: dict) -> dict:
        seconds = int(body.get("seconds", 60))
        self.shutdown_sender(seconds)
        self.event_logger("shutdown.requested", {"seconds": seconds})
        return {"shutdown_requested": True, "seconds": seconds}

    def handlers(self) -> dict[str, Callable[[dict], dict]]:
        return {
            "status": self.handle_status,
            "apply_policy": self.handle_apply_policy,
            "set_limit": self.handle_set_limit,
            "add_lock_time": self.handle_add_lock_time,
            "clear_usage_limit": self.handle_clear_usage_limit,
            "clear_lock_times": self.handle_clear_lock_times,
            "clear_all": self.handle_clear_all,
            "temporary_unlock": self.handle_temporary_unlock,
            "cancel_temporary_unlock": self.handle_cancel_temporary_unlock,
            "lock": self.handle_lock,
            "message": self.handle_message,
            "shutdown": self.handle_shutdown,
        }

    def run_forever(self, interval_seconds: int = 1) -> None:
        while True:
            self.tick()
            time.sleep(interval_seconds)
