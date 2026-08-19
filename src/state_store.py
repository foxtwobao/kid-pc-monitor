from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
import json
import os
from pathlib import Path
import tempfile


@dataclass(frozen=True)
class AgentState:
    current_date: str
    usage_seconds_by_user: dict[str, int]
    active_lock_reason: str | None
    last_policy_version: int
    unsent_event_cursor: int
    helper_last_seen_at: str | None
    temporary_unlock_until: str | None = None
    trusted_server_time: int | None = None
    trusted_uptime_seconds: float | None = None
    trusted_timezone: str | None = None
    trusted_session_id: str | None = None

    @classmethod
    def default(cls) -> "AgentState":
        return cls(
            current_date=date.today().isoformat(),
            usage_seconds_by_user={},
            active_lock_reason=None,
            last_policy_version=0,
            unsent_event_cursor=0,
            helper_last_seen_at=None,
            temporary_unlock_until=None,
            trusted_server_time=None,
            trusted_uptime_seconds=None,
            trusted_timezone=None,
            trusted_session_id=None,
        )

    @classmethod
    def from_dict(cls, data: dict) -> "AgentState":
        return cls(
            current_date=data["current_date"],
            usage_seconds_by_user={k: int(v) for k, v in data.get("usage_seconds_by_user", {}).items()},
            active_lock_reason=data.get("active_lock_reason"),
            last_policy_version=int(data.get("last_policy_version", 0)),
            unsent_event_cursor=int(data.get("unsent_event_cursor", 0)),
            helper_last_seen_at=data.get("helper_last_seen_at"),
            temporary_unlock_until=data.get("temporary_unlock_until"),
            trusted_server_time=(
                int(data["trusted_server_time"])
                if data.get("trusted_server_time") is not None
                else None
            ),
            trusted_uptime_seconds=(
                float(data["trusted_uptime_seconds"])
                if data.get("trusted_uptime_seconds") is not None
                else None
            ),
            trusted_timezone=data.get("trusted_timezone"),
            trusted_session_id=data.get("trusted_session_id"),
        )

    def to_dict(self) -> dict:
        return asdict(self)

    def for_today(self, today: str | None = None) -> "AgentState":
        today_value = today or date.today().isoformat()
        if self.current_date == today_value:
            return self.repair_impossible_usage()
        return AgentState(
            current_date=today_value,
            usage_seconds_by_user={},
            active_lock_reason=None,
            last_policy_version=self.last_policy_version,
            unsent_event_cursor=self.unsent_event_cursor,
            helper_last_seen_at=None,
            temporary_unlock_until=None,
            trusted_server_time=self.trusted_server_time,
            trusted_uptime_seconds=self.trusted_uptime_seconds,
            trusted_timezone=self.trusted_timezone,
            trusted_session_id=self.trusted_session_id,
        )

    def repair_impossible_usage(self) -> "AgentState":
        values = list(self.usage_seconds_by_user.values())
        if all(value >= 0 for value in values) and sum(values) <= 25 * 60 * 60:
            return self
        data = self.to_dict()
        data["usage_seconds_by_user"] = {}
        return AgentState.from_dict(data)


class StateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.backup_path = self.path.with_name(f"{self.path.name}.bak")

    @staticmethod
    def _read(path: Path) -> AgentState:
        with path.open("r", encoding="utf-8-sig") as handle:
            return AgentState.from_dict(json.load(handle))

    def load(self, rollover: bool = True) -> AgentState:
        if not self.path.exists() and not self.backup_path.exists():
            return AgentState.default()
        recovered = False
        try:
            stored = self._read(self.path)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError):
            stored = self._read(self.backup_path)
            recovered = True
        current = stored.for_today() if rollover else stored.repair_impossible_usage()
        if recovered or current != stored:
            self.save(current)
        return current

    def save(self, state: AgentState) -> None:
        data = state.to_dict()
        atomic_write_json(self.path, data)
        try:
            atomic_write_json(self.backup_path, data)
        except OSError:
            # The primary state is already durable; a failed backup must not stop enforcement.
            pass


def atomic_write_json(path: str | Path, data: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(target.parent),
            delete=False,
        ) as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            temp_name = handle.name
        Path(temp_name).replace(target)
    except Exception:
        if temp_name is not None:
            Path(temp_name).unlink(missing_ok=True)
        raise
