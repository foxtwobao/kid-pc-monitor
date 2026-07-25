from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.helper_ipc import decode_message
from src.macos_sessions import CGSESSION_PATH


def _username_variants(username: str) -> set[str]:
    normalized = str(username or "").strip().lower()
    if not normalized:
        return set()
    variants = {normalized}
    if "\\" in normalized:
        variants.add(normalized.rsplit("\\", 1)[1])
    if "@" in normalized:
        variants.add(normalized.split("@", 1)[0])
    return variants


def message_targets_current_user(message: dict) -> bool:
    users = message.get("users") or []
    if not users:
        return True
    current_user = getpass.getuser()
    return any(_username_variants(str(user)) & _username_variants(current_user) for user in users)


def default_offset_path() -> Path:
    return Path.home() / "Library" / "Application Support" / "KidPCMonitor" / "helper.offset"


def load_offset(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        return int(path.read_text(encoding="utf-8").strip() or "0")
    except ValueError:
        return 0


def save_offset(path: Path, offset: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(offset), encoding="utf-8")


def show_notification(text: str, title: str = "Kid PC Monitor") -> None:
    script = "display notification (item 1 of argv) with title (item 2 of argv)"
    subprocess.run(
        ["/usr/bin/osascript", "-e", "on run argv", "-e", script, "-e", "end run", text, title],
        check=False,
    )


def warning_text(minutes: int) -> str:
    unit = "minute" if minutes == 1 else "minutes"
    return f"Computer will lock in {minutes} {unit}."


def show_warning(minutes: int) -> None:
    show_notification(warning_text(minutes))


def show_message(text: str) -> None:
    show_notification(text)


def lock_session() -> None:
    if Path(CGSESSION_PATH).exists():
        subprocess.run([CGSESSION_PATH, "-suspend"], check=False)


def handle_message(message: dict) -> None:
    if not message_targets_current_user(message):
        return
    message_type = message["type"]
    if message_type == "lock":
        lock_session()
    elif message_type == "warning":
        show_warning(int(message["minutes"]))
    elif message_type == "message":
        show_message(str(message.get("text", "")))
    elif message_type == "remaining":
        return
    else:
        raise ValueError(f"unknown helper message: {message_type}")


def run_command_file(path: Path, poll_seconds: float = 1.0, offset_path: Path | None = None) -> int:
    offset_file = offset_path or default_offset_path()
    offset = load_offset(offset_file)
    while True:
        if path.exists():
            with path.open("r", encoding="utf-8") as handle:
                file_size = path.stat().st_size
                if offset > file_size:
                    offset = 0
                handle.seek(offset)
                for line in handle:
                    line = line.strip()
                    if line:
                        handle_message(decode_message(line))
                offset = handle.tell()
                save_offset(offset_file, offset)
        time.sleep(poll_seconds)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--command-file", required=True)
    parser.add_argument("--offset-file")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    args = parser.parse_args()
    offset_path = Path(args.offset_file) if args.offset_file else None
    return run_command_file(Path(args.command_file), poll_seconds=args.poll_seconds, offset_path=offset_path)


if __name__ == "__main__":
    raise SystemExit(main())
