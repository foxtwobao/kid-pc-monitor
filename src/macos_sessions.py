from __future__ import annotations

import math
import plistlib
import pwd
import subprocess


CGSESSION_PATH = "/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession"
NON_INTERACTIVE_USERS = {"", "root", "loginwindow", "_mbsetupuser"}


def normalize_console_username(raw: str) -> str:
    username = str(raw or "").strip()
    if username.lower() in NON_INTERACTIVE_USERS:
        return ""
    return username


def current_console_username() -> str:
    result = subprocess.run(
        ["/usr/bin/stat", "-f", "%Su", "/dev/console"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return ""
    return normalize_console_username(result.stdout)


def _find_boolean(value, key: str) -> bool | None:
    if isinstance(value, dict):
        if key in value:
            return bool(value[key])
        for child in value.values():
            found = _find_boolean(child, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_boolean(child, key)
            if found is not None:
                return found
    return None


def screen_locked_from_ioreg_plist(payload: bytes) -> bool:
    try:
        data = plistlib.loads(payload)
    except (plistlib.InvalidFileException, ValueError):
        return False
    return bool(_find_boolean(data, "CGSSessionScreenIsLocked"))


def is_screen_locked() -> bool:
    result = subprocess.run(
        ["/usr/sbin/ioreg", "-n", "Root", "-d1", "-a"],
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        return False
    return screen_locked_from_ioreg_plist(result.stdout)


def current_interactive_username() -> str:
    username = current_console_username()
    if not username or is_screen_locked():
        return ""
    return username


def uid_for_username(username: str) -> int:
    return int(pwd.getpwnam(username).pw_uid)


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


def _name_matches(configured: str, actual: str) -> bool:
    return bool(_username_variants(configured) & _username_variants(actual))


def lock_active_session(usernames: list[str]) -> None:
    username = current_console_username()
    if not username:
        return
    if usernames and not any(_name_matches(configured, username) for configured in usernames):
        return
    subprocess.run(
        [
            "/bin/launchctl",
            "asuser",
            str(uid_for_username(username)),
            "/usr/bin/sudo",
            "-u",
            username,
            "--",
            CGSESSION_PATH,
            "-suspend",
        ],
        check=True,
    )


def schedule_shutdown(seconds: int) -> None:
    delay_seconds = max(0, int(seconds))
    delay = "now" if delay_seconds == 0 else f"+{math.ceil(delay_seconds / 60)}"
    subprocess.run(["/sbin/shutdown", "-h", delay], check=True)
