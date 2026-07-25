from __future__ import annotations

import argparse
from datetime import datetime
import grp
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import secrets
import shutil
import socket
import subprocess
import sys
import uuid
from urllib.parse import urlparse
from urllib.request import Request, urlopen

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.macos_paths import (
    AGENT_LABEL,
    DAEMON_PLIST_PATH,
    DATA_DIR,
    DEVICE_ID_PATH,
    HELPER_COMMAND_PATH,
    HELPER_LABEL,
    HELPER_PLIST_PATH,
    POLICY_PATH,
    PROGRAM_DIR,
    SECRET_PATH,
    SERVER_URL_PATH,
    STATE_PATH,
    UNINSTALL_HASH_PATH,
)
from src.state_store import atomic_write_json


ROOT = Path(__file__).resolve().parents[1]


def daemon_plist(python_executable: str) -> dict:
    return {
        "Label": AGENT_LABEL,
        "ProgramArguments": [python_executable, str(PROGRAM_DIR / "src" / "macos_agent.py")],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "ThrottleInterval": 10,
        "StandardOutPath": str(DATA_DIR / "agent.stdout.log"),
        "StandardErrorPath": str(DATA_DIR / "agent.stderr.log"),
    }


def helper_plist(python_executable: str) -> dict:
    return {
        "Label": HELPER_LABEL,
        "ProgramArguments": [
            python_executable,
            str(PROGRAM_DIR / "src" / "macos_helper.py"),
            "--command-file",
            str(HELPER_COMMAND_PATH),
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "ThrottleInterval": 10,
    }


def write_plist(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        plistlib.dump(data, handle, fmt=plistlib.FMT_XML, sort_keys=True)


def initial_policy(username: str, hostname: str) -> dict:
    exempt_users = sorted(
        admin for admin in admin_usernames()
        if admin.casefold() != username.casefold()
    )
    return {
        "device_id": hostname,
        "policy_version": 1,
        "daily_limit_minutes": None,
        "bedtime_windows": [],
        "monitored_users": [username] if username else [],
        "monitor_all_users": False,
        "exempt_users": exempt_users,
        "warning_minutes": [10],
        "temporary_extensions": {},
        "parent_panel_allowed_ips": [],
        "updated_at": datetime.now().astimezone().isoformat(),
    }


def selectable_users() -> list[pwd.struct_passwd]:
    users = []
    for user in pwd.getpwall():
        if user.pw_uid < 500 or user.pw_uid >= 60000:
            continue
        if not user.pw_dir.startswith("/Users/"):
            continue
        if user.pw_shell.endswith(("false", "nologin")):
            continue
        users.append(user)
    return sorted(users, key=lambda item: item.pw_name.lower())


def admin_usernames() -> set[str]:
    try:
        admin_group = grp.getgrnam("admin")
    except KeyError:
        return set()
    admins = set(admin_group.gr_mem)
    for user in selectable_users():
        try:
            group_ids = os.getgrouplist(user.pw_name, user.pw_gid)
        except OSError:
            group_ids = [user.pw_gid]
        if admin_group.gr_gid in group_ids:
            admins.add(user.pw_name)
    return admins


def selectable_child_users() -> list[pwd.struct_passwd]:
    admins = {username.casefold() for username in admin_usernames()}
    return [user for user in selectable_users() if user.pw_name.casefold() not in admins]


def choose_child_user(requested: str | None) -> pwd.struct_passwd:
    users = selectable_child_users()
    if requested:
        user = pwd.getpwnam(requested)
        if user not in users:
            raise ValueError(f"macOS child user must be a standard login account: {requested}")
        return user
    if not users:
        raise RuntimeError("No standard macOS user accounts were found. Create or demote the child account first.")
    if len(users) == 1:
        return users[0]
    print("Select the macOS user to monitor:")
    for index, user in enumerate(users, start=1):
        print(f"  [{index}] {user.pw_name}")
    with open("/dev/tty", "r+", encoding="utf-8") as terminal:
        while True:
            terminal.write("Enter user number: ")
            terminal.flush()
            choice = terminal.readline().strip()
            if choice.isdigit() and 1 <= int(choice) <= len(users):
                return users[int(choice) - 1]
            terminal.write(f"Enter a number from 1 to {len(users)}.\n")


def stop_existing_services() -> None:
    subprocess.run(["/bin/launchctl", "bootout", f"system/{AGENT_LABEL}"], check=False, capture_output=True)
    for user in selectable_users():
        subprocess.run(
            ["/bin/launchctl", "bootout", f"gui/{user.pw_uid}/{HELPER_LABEL}"],
            check=False,
            capture_output=True,
        )


def copy_agent_files() -> None:
    PROGRAM_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for item in ("src", "scripts"):
        source = ROOT / item
        target = PROGRAM_DIR / item
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)
    shutil.copy2(ROOT / "requirements.txt", PROGRAM_DIR / "requirements.txt")


def write_secret() -> str:
    if not SECRET_PATH.exists():
        SECRET_PATH.write_text(secrets.token_hex(32), encoding="utf-8")
    return SECRET_PATH.read_text(encoding="utf-8").strip()


def write_agent_config(parent_url: str) -> str:
    if not DEVICE_ID_PATH.exists():
        DEVICE_ID_PATH.write_text(uuid.uuid4().hex, encoding="utf-8")
    SERVER_URL_PATH.write_text(parent_url.rstrip("/"), encoding="utf-8")
    return DEVICE_ID_PATH.read_text(encoding="utf-8").strip()


def write_uninstall_hash(token: str) -> None:
    UNINSTALL_HASH_PATH.write_text(hashlib.sha256(token.encode("utf-8")).hexdigest(), encoding="utf-8")


def update_initial_policy(username: str, hostname: str) -> None:
    if not POLICY_PATH.exists():
        atomic_write_json(POLICY_PATH, initial_policy(username, hostname))
        return
    try:
        policy = json.loads(POLICY_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        policy = initial_policy(username, hostname)
    else:
        policy["device_id"] = str(policy.get("device_id") or hostname)
        policy["monitored_users"] = [username]
        policy["monitor_all_users"] = False
        exemptions = {
            str(exempt).strip()
            for exempt in policy.get("exempt_users", [])
            if str(exempt).strip()
        }
        exemptions.update(admin_usernames())
        policy["exempt_users"] = sorted(
            exempt for exempt in exemptions
            if exempt.casefold() != username.casefold()
        )
        policy["policy_version"] = max(0, int(policy.get("policy_version", 0))) + 1
        policy["updated_at"] = datetime.now().astimezone().isoformat()
    atomic_write_json(POLICY_PATH, policy)


def apply_permissions() -> None:
    wheel_gid = grp.getgrnam("wheel").gr_gid
    for directory in (PROGRAM_DIR, DATA_DIR, PROGRAM_DIR / "src", PROGRAM_DIR / "scripts"):
        os.chown(directory, 0, wheel_gid)
        os.chmod(directory, 0o755)
    for path in PROGRAM_DIR.rglob("*"):
        os.chown(path, 0, wheel_gid)
        if path.is_dir():
            os.chmod(path, 0o755)
        elif path.suffix == ".sh":
            os.chmod(path, 0o755)
        else:
            os.chmod(path, 0o644)
    for path in (SECRET_PATH, UNINSTALL_HASH_PATH):
        os.chmod(path, 0o600)
    for path in (POLICY_PATH, STATE_PATH, HELPER_COMMAND_PATH):
        if path.exists():
            os.chmod(path, 0o644)


def install_launchd_jobs(python_executable: str, child_uid: int) -> None:
    write_plist(DAEMON_PLIST_PATH, daemon_plist(python_executable))
    write_plist(HELPER_PLIST_PATH, helper_plist(python_executable))
    os.chown(DAEMON_PLIST_PATH, 0, 0)
    os.chown(HELPER_PLIST_PATH, 0, 0)
    os.chmod(DAEMON_PLIST_PATH, 0o644)
    os.chmod(HELPER_PLIST_PATH, 0o644)
    subprocess.run(["/bin/launchctl", "bootstrap", "system", str(DAEMON_PLIST_PATH)], check=True)
    subprocess.run(["/bin/launchctl", "enable", f"system/{AGENT_LABEL}"], check=True)
    subprocess.run(["/bin/launchctl", "kickstart", "-k", f"system/{AGENT_LABEL}"], check=True)
    subprocess.run(
        ["/bin/launchctl", "bootstrap", f"gui/{child_uid}", str(HELPER_PLIST_PATH)],
        check=False,
        capture_output=True,
    )
    subprocess.run(
        ["/bin/launchctl", "enable", f"gui/{child_uid}/{HELPER_LABEL}"],
        check=False,
        capture_output=True,
    )


def local_ip_for_parent(parent_url: str) -> str | None:
    parsed = urlparse(parent_url)
    host = parsed.hostname
    if not host:
        return None
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.connect((host, port))
            return str(client.getsockname()[0])
    except OSError:
        return None


def pair_with_parent(parent_url: str, pairing_token: str, secret: str, child_user: str, device_id: str) -> dict:
    body = {
        "token": pairing_token,
        "device_id": device_id,
        "hostname": socket.gethostname(),
        "secret": secret,
        "monitored_users": [child_user],
        "platform": "macos",
    }
    local_ip = local_ip_for_parent(parent_url)
    if local_ip:
        body["ip"] = local_ip
    request = Request(
        f"{parent_url.rstrip('/')}/api/pair",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("success"):
        raise RuntimeError(payload.get("error") or "Parent pairing failed.")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--parent-url", required=True)
    parser.add_argument("--pairing-token", required=True)
    parser.add_argument("--child-user")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("This installer can only run on macOS.")
    if os.geteuid() != 0:
        raise SystemExit("Run the macOS child installer with sudo.")
    if not args.parent_url.startswith(("http://", "https://")):
        args.parent_url = f"http://{args.parent_url}"
    child = choose_child_user(args.child_user)
    stop_existing_services()
    copy_agent_files()
    secret = write_secret()
    device_id = write_agent_config(args.parent_url)
    write_uninstall_hash(args.pairing_token)
    update_initial_policy(child.pw_name, socket.gethostname())
    HELPER_COMMAND_PATH.touch(exist_ok=True)
    apply_permissions()
    install_launchd_jobs(os.path.realpath(args.python), child.pw_uid)
    pair_with_parent(args.parent_url, args.pairing_token, secret, child.pw_name, device_id)
    print("Kid PC Monitor macOS child service installed and paired.")
    print(f"User: {child.pw_name}")
    print(f"Parent: {args.parent_url.rstrip('/')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
