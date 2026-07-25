from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.macos_paths import (
    AGENT_LABEL,
    DAEMON_PLIST_PATH,
    HELPER_LABEL,
    HELPER_PLIST_PATH,
    PROGRAM_DIR,
    UNINSTALL_HASH_PATH,
)


def token_matches(token: str) -> bool:
    if not UNINSTALL_HASH_PATH.exists():
        return False
    expected = UNINSTALL_HASH_PATH.read_text(encoding="utf-8").strip()
    actual = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return __import__("hmac").compare_digest(expected, actual)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", required=True)
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("This uninstaller can only run on macOS.")
    if os.geteuid() != 0:
        raise SystemExit("Run the macOS child uninstaller with sudo.")
    if not token_matches(args.token):
        raise SystemExit("Invalid uninstall token.")
    subprocess.run(["/bin/launchctl", "bootout", f"system/{AGENT_LABEL}"], check=False)
    for user in pwd.getpwall():
        if 500 <= user.pw_uid < 60000:
            subprocess.run(
                ["/bin/launchctl", "bootout", f"gui/{user.pw_uid}/{HELPER_LABEL}"],
                check=False,
                capture_output=True,
            )
    DAEMON_PLIST_PATH.unlink(missing_ok=True)
    HELPER_PLIST_PATH.unlink(missing_ok=True)
    shutil.rmtree(PROGRAM_DIR, ignore_errors=True)
    print("Kid PC Monitor macOS child service removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
