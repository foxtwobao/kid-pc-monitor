from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
import math

from src.policy import Policy
from src.state_store import AgentState


@dataclass(frozen=True)
class EnforcementDecision:
    should_lock: bool
    reason: str | None
    warning_minutes: int | None


def _parse_clock(value: str) -> time:
    hour, minute = map(int, value.split(":"))
    return time(hour=hour, minute=minute)


def _inside_window(now_time: time, start: time, end: time) -> bool:
    if start <= end:
        return start <= now_time < end
    return now_time >= start or now_time < end


def _username_variants(username: str) -> set[str]:
    normalized = username.strip()
    variants = {normalized, normalized.lower()}
    if "\\" in normalized:
        short = normalized.rsplit("\\", 1)[1]
        variants.update({short, short.lower()})
    if "@" in normalized:
        short = normalized.split("@", 1)[0]
        variants.update({short, short.lower()})
    return variants


def _name_matches(configured: str, actual_variants: set[str]) -> bool:
    configured_name = configured.strip()
    return configured_name in actual_variants or configured_name.lower() in actual_variants


def user_is_monitored(policy: Policy, username: str) -> bool:
    variants = _username_variants(username)
    if any(_name_matches(user, variants) for user in policy.exempt_users):
        return False
    if policy.monitor_all_users:
        return True
    return any(_name_matches(user, variants) for user in policy.monitored_users)


def _usage_seconds_for_user(state: AgentState, username: str) -> int:
    variants = _username_variants(username)
    for key, seconds in state.usage_seconds_by_user.items():
        if _name_matches(key, variants):
            return seconds
    return 0


def _has_active_temporary_unlock(state: AgentState, now: datetime) -> bool:
    if not state.temporary_unlock_until:
        return False
    unlock_until = datetime.fromisoformat(state.temporary_unlock_until)
    compare_now = now
    if unlock_until.tzinfo is None and compare_now.tzinfo is not None:
        compare_now = compare_now.replace(tzinfo=None)
    elif unlock_until.tzinfo is not None and compare_now.tzinfo is None:
        unlock_until = unlock_until.replace(tzinfo=None)
    return compare_now < unlock_until


def remaining_daily_limit_minutes(policy: Policy, state: AgentState, username: str) -> int | None:
    if policy.daily_limit_minutes is None or not user_is_monitored(policy, username):
        return None
    used_seconds = _usage_seconds_for_user(state, username)
    remaining_seconds = policy.daily_limit_minutes * 60 - used_seconds
    if remaining_seconds <= 0:
        return 0
    return math.ceil(remaining_seconds / 60)


def evaluate_policy(
    policy: Policy,
    state: AgentState,
    username: str,
    now: datetime,
) -> EnforcementDecision:
    if state.active_lock_reason == "manual":
        return EnforcementDecision(True, "manual", None)

    if _has_active_temporary_unlock(state, now):
        return EnforcementDecision(False, None, None)

    if not user_is_monitored(policy, username):
        return EnforcementDecision(False, None, None)

    now_time = now.time().replace(tzinfo=None)
    for window in policy.bedtime_windows:
        if _inside_window(now_time, _parse_clock(window.start), _parse_clock(window.end)):
            return EnforcementDecision(True, "bedtime", None)

    if policy.daily_limit_minutes is not None:
        remaining_minutes = remaining_daily_limit_minutes(policy, state, username)
        if remaining_minutes is not None and remaining_minutes <= 0:
            return EnforcementDecision(True, "daily_limit", None)
        remaining_minutes = max(1, remaining_minutes or 0)
        matching_warnings = [
            warning for warning in sorted(policy.warning_minutes, reverse=True)
            if remaining_minutes <= warning
        ]
        if matching_warnings:
            return EnforcementDecision(False, None, min(matching_warnings))

    return EnforcementDecision(False, None, None)


def evaluate_policy_without_trusted_time(
    policy: Policy,
    state: AgentState,
    username: str,
) -> EnforcementDecision:
    if state.active_lock_reason == "manual":
        return EnforcementDecision(True, "manual", None)
    if not user_is_monitored(policy, username):
        return EnforcementDecision(False, None, None)
    if state.temporary_unlock_until is not None or policy.bedtime_windows:
        return EnforcementDecision(True, "untrusted_time", None)
    if policy.daily_limit_minutes is not None:
        remaining_minutes = remaining_daily_limit_minutes(policy, state, username)
        if remaining_minutes is not None and remaining_minutes <= 0:
            return EnforcementDecision(True, "daily_limit", None)
        remaining_minutes = max(1, remaining_minutes or 0)
        matching_warnings = [
            warning for warning in sorted(policy.warning_minutes, reverse=True)
            if remaining_minutes <= warning
        ]
        if matching_warnings:
            return EnforcementDecision(False, None, min(matching_warnings))
    return EnforcementDecision(False, None, None)
