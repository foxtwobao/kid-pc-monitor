from flask import Flask, Response, render_template_string, request, jsonify, redirect, url_for
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid
import zipfile
import hashlib
import hmac
from datetime import datetime

from src.agent_auth import NonceStore, sign_message, verify_message
from src.policy import Policy
from src.state_store import atomic_write_json
from src.version import AGENT_VERSION

app = Flask(__name__)

# Store discovered PCs
discovered_pcs = {}
last_scan_time = None
PENDING_COMMANDS = {}
DESIRED_POLICIES = {}
PENDING_COMMANDS_FILE = os.environ.get("KID_PC_PENDING_COMMANDS_FILE", "pending_commands.json")
DESIRED_POLICIES_FILE = os.environ.get("KID_PC_DESIRED_POLICIES_FILE", "desired_policies.json")
DEVICE_SECRETS_FILE = os.environ.get("KID_PC_DEVICE_SECRETS_FILE", "device_secrets.json")
DEVICE_PROFILES_FILE = os.environ.get("KID_PC_DEVICE_PROFILES_FILE", "device_profiles.json")
PAIRING_TOKEN_FILE = os.environ.get("KID_PC_PAIRING_TOKEN_FILE", "pairing.token")
AGENT_COMMANDS_FILE = os.environ.get("KID_PC_AGENT_COMMANDS_FILE", "agent_commands.json")
RAW_BASE = os.environ.get("KID_PC_RAW_BASE", "https://raw.githubusercontent.com/foxtwobao/kid-pc-monitor/main")
AGENT_COMMANDS = {}
AGENT_STATUSES = {}
AGENT_POLL_NONCES = NonceStore()
AGENT_GATEWAY_LOCK = threading.RLock()
AGENT_OFFLINE_SECONDS = 45
AGENT_PACKAGE_CACHE = {}


@app.before_request
def require_panel_authentication():
    if request.path == "/api/pair" or request.path.startswith("/api/agent/"):
        return None
    password = os.environ.get("KID_PC_PANEL_PASSWORD")
    if not password:
        return None
    auth = request.authorization
    if auth and auth.username == "admin" and hmac.compare_digest(auth.password or "", password):
        return None
    return Response(
        "Authentication required",
        401,
        {"WWW-Authenticate": 'Basic realm="Kid PC Monitor"'},
    )

# Custom PC names (optional) - Add your kids' PC names here
CUSTOM_PC_NAMES = {
    # Example: '192.168.1.105': 'Tommy\'s Laptop',
    # Example: '192.168.1.112': 'Sarah\'s Desktop',
}

# Child secrets are normally written automatically by the one-line pairing flow
# into DEVICE_SECRETS_FILE. You can still set KID_PC_DEVICE_SECRETS manually to
# override or add entries with a JSON object mapping IPs to hex secrets.
DEVICE_SECRETS = {
    # Example: '192.168.10.251': '0123abcd...',
}


def configured_device_secrets():
    secrets = dict(DEVICE_SECRETS)
    secrets.update(load_device_secrets())
    env_value = os.environ.get("KID_PC_DEVICE_SECRETS")
    if env_value:
        try:
            secrets.update(json.loads(env_value))
        except json.JSONDecodeError:
            print("Invalid KID_PC_DEVICE_SECRETS JSON; ignoring environment value")
    return secrets


def device_secret_for_host(host):
    return configured_device_secrets().get(host)


def load_device_secrets(secrets_file=None):
    path = os.fspath(secrets_file or os.environ.get("KID_PC_DEVICE_SECRETS_FILE", DEVICE_SECRETS_FILE))
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(ip): str(secret) for ip, secret in data.items()}


def save_device_secret(ip, secret, secrets_file=None):
    device_id = str(ip).strip()
    if not device_id:
        raise ValueError("device id is required")
    secret_value = str(secret).strip().lower()
    if len(secret_value) != 64:
        raise ValueError("device secret must be 64 hex characters")
    try:
        bytes.fromhex(secret_value)
    except ValueError as exc:
        raise ValueError("device secret must be 64 hex characters") from exc
    path = secrets_file or os.environ.get("KID_PC_DEVICE_SECRETS_FILE", DEVICE_SECRETS_FILE)
    secrets_map = load_device_secrets(path)
    secrets_map[device_id] = secret_value
    atomic_write_json(path, secrets_map)
    return secrets_map


def load_device_profiles(profiles_file=None):
    path = os.fspath(profiles_file or os.environ.get("KID_PC_DEVICE_PROFILES_FILE", DEVICE_PROFILES_FILE))
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_device_profile(
    ip,
    hostname,
    monitored_users,
    profiles_file=None,
    platform=None,
    last_ip=None,
    available_users=None,
):
    device_id = str(ip).strip()
    if not device_id:
        raise ValueError("device id is required")
    users = [str(user).strip() for user in monitored_users if str(user).strip()]
    path = profiles_file or os.environ.get("KID_PC_DEVICE_PROFILES_FILE", DEVICE_PROFILES_FILE)
    profiles = load_device_profiles(path)
    existing = profiles.get(device_id, {}) if isinstance(profiles.get(device_id), dict) else {}
    profile = dict(existing)
    profile.update({
        "device_id": device_id,
        "hostname": str(hostname or f"PC at {ip}"),
        "monitored_users": users,
        "paired_at": existing.get("paired_at") or datetime.now().isoformat(),
    })
    if available_users is not None:
        profile["available_users"] = clean_user_list(available_users)
    if platform:
        profile["platform"] = str(platform)
    if last_ip:
        profile["last_ip"] = str(last_ip)
    profiles[device_id] = profile
    atomic_write_json(path, profiles)
    return profiles


def update_device_profile_runtime(device_id, last_ip, agent_version, available_users=None, profiles_file=None):
    path = profiles_file or os.environ.get("KID_PC_DEVICE_PROFILES_FILE", DEVICE_PROFILES_FILE)
    profiles = load_device_profiles(path)
    profile = profiles.get(str(device_id))
    if not isinstance(profile, dict):
        return profiles
    changed = False
    for key, value in (("last_ip", last_ip), ("agent_version", agent_version)):
        if value and profile.get(key) != value:
            profile[key] = str(value)
            changed = True
    if available_users is not None:
        users = clean_user_list(available_users)
        if profile.get("available_users") != users:
            profile["available_users"] = users
            changed = True
    if changed:
        profiles[str(device_id)] = profile
        atomic_write_json(path, profiles)
    return profiles


def load_desired_policies(desired_file=None):
    path = os.fspath(desired_file or os.environ.get("KID_PC_DESIRED_POLICIES_FILE", DESIRED_POLICIES_FILE))
    if not os.path.exists(path):
        DESIRED_POLICIES.clear()
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    DESIRED_POLICIES.clear()
    DESIRED_POLICIES.update(data if isinstance(data, dict) else {})
    return DESIRED_POLICIES


def save_desired_policies(policies=None, desired_file=None):
    if policies is not None:
        DESIRED_POLICIES.clear()
        DESIRED_POLICIES.update(policies)
    atomic_write_json(desired_file or os.environ.get("KID_PC_DESIRED_POLICIES_FILE", DESIRED_POLICIES_FILE), DESIRED_POLICIES)


def default_policy_for_device(ip):
    profile = load_device_profiles().get(str(ip), {})
    if not isinstance(profile, dict):
        profile = {}
    return {
        "device_id": str(ip),
        "policy_version": 0,
        "daily_limit_minutes": None,
        "bedtime_windows": [],
        "monitored_users": [
            str(user).strip()
            for user in profile.get("monitored_users", [])
            if str(user).strip()
        ],
        "monitor_all_users": False,
        "exempt_users": [],
        "warning_minutes": [10],
        "temporary_extensions": {},
        "parent_panel_allowed_ips": [],
        "updated_at": "",
    }


def desired_policy_base(ip, current_status=None, desired_file=None):
    load_desired_policies(desired_file)
    if str(ip) in DESIRED_POLICIES:
        return dict(DESIRED_POLICIES[str(ip)])
    if current_status and current_status.get("policy"):
        return dict(current_status["policy"])
    return default_policy_for_device(ip)


def update_desired_policy(ip, body, current_status=None, desired_file=None, now_provider=None):
    base = desired_policy_base(ip, current_status=current_status, desired_file=desired_file)
    policy = dict(base)
    command = body.get("command")
    if command == "set_limit":
        policy["daily_limit_minutes"] = int(body["minutes"])
    elif command == "add_lock_time":
        windows = list(policy.get("bedtime_windows", []))
        windows.append({"start": str(body["time"]), "end": "23:59"})
        policy["bedtime_windows"] = windows
    elif command == "clear_usage_limit":
        policy["daily_limit_minutes"] = None
    elif command == "clear_lock_times":
        policy["bedtime_windows"] = []
    elif command == "clear_all":
        policy["daily_limit_minutes"] = None
        policy["bedtime_windows"] = []
    elif command == "set_monitored_users":
        policy["monitored_users"] = exclude_exempt_users(
            body.get("monitored_users", []),
            policy.get("exempt_users", []),
        )
        policy["monitor_all_users"] = False
    elif command == "apply_policy":
        policy = dict(body["policy"])
    else:
        raise ValueError(f"unsupported policy command: {command}")

    policy["device_id"] = str(policy.get("device_id") or ip)
    policy["policy_version"] = int(base.get("policy_version", 0)) + 1
    policy["updated_at"] = (now_provider or datetime.now)()
    if not isinstance(policy["updated_at"], str):
        policy["updated_at"] = policy["updated_at"].isoformat()
    validated = Policy.from_dict(policy).to_dict()
    load_desired_policies(desired_file)
    DESIRED_POLICIES[str(ip)] = validated
    save_desired_policies(desired_file=desired_file)
    return validated


def ensure_paired_devices_visible():
    load_desired_policies()
    profiles = load_device_profiles()
    secrets = load_device_secrets()
    for ip in sorted(set(profiles) | set(secrets)):
        profile = profiles.get(ip, {}) if isinstance(profiles.get(ip, {}), dict) else {}
        entry = discovered_pcs.setdefault(
            str(ip),
            {
                "hostname": str(profile.get("hostname") or f"PC at {ip}"),
                "status": "paired",
                "locked": False,
                "last_seen": None,
            },
        )
        if not entry.get("hostname") or entry.get("hostname", "").startswith("PC at "):
            entry["hostname"] = str(profile.get("hostname") or f"PC at {ip}")
        if profile.get("platform"):
            entry["platform"] = str(profile["platform"])
        if profile.get("last_ip"):
            entry["last_ip"] = str(profile["last_ip"])
        if profile.get("agent_version"):
            entry["agent_version"] = str(profile["agent_version"])
        entry["available_users"] = clean_user_list(profile.get("available_users", []))
        entry["pending_sync"] = str(ip) in PENDING_COMMANDS
        profile_users = [
            str(user).strip()
            for user in profile.get("monitored_users", [])
            if str(user).strip()
        ]
        desired_policy = DESIRED_POLICIES.get(str(ip))
        if desired_policy:
            entry["usage_limit"] = desired_policy.get("daily_limit_minutes")
            entry["lock_times"] = [window["start"] for window in desired_policy.get("bedtime_windows", [])]
            entry["monitored_users"] = list(desired_policy.get("monitored_users", []))
        else:
            entry["monitored_users"] = profile_users
    return discovered_pcs


def current_pairing_token():
    env_value = os.environ.get("KID_PC_PAIRING_TOKEN")
    if env_value:
        return env_value.strip()
    token_file = os.environ.get("KID_PC_PAIRING_TOKEN_FILE", PAIRING_TOKEN_FILE)
    if os.path.exists(token_file):
        try:
            with open(token_file, "r", encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError:
            return ""
    return ""


def panel_port():
    return int(os.environ.get("KID_PC_PANEL_PORT", "5000"))


def powershell_single_quote(value):
    return str(value).replace("'", "''")


def shell_single_quote(value):
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def child_install_command(parent_url):
    parent = str(parent_url).rstrip("/")
    token = current_pairing_token()
    script_url = f"{RAW_BASE}/scripts/install_child.ps1"
    return (
        'powershell -NoProfile -ExecutionPolicy Bypass -Command '
        f'"iex (irm \'{powershell_single_quote(script_url)}\'); '
        f"Install-KidPCMonitorChild -ParentUrl '{powershell_single_quote(parent)}' "
        f"-PairingToken '{powershell_single_quote(token)}'\""
    )


def mac_child_install_command(parent_url):
    parent = str(parent_url).rstrip("/")
    token = current_pairing_token()
    script_url = f"{RAW_BASE}/scripts/install_child_macos.sh"
    return (
        f"curl -fsSL {shell_single_quote(script_url)} | sudo /bin/bash -s -- "
        f"--parent-url {shell_single_quote(parent)} --pairing-token {shell_single_quote(token)}"
    )


def build_signed_command(body, secret_hex, now=None, nonce=None):
    return sign_message(body, bytes.fromhex(secret_hex), now=now, nonce=nonce)


def command_body_from_legacy(command):
    if isinstance(command, dict):
        return command
    if command == "LOCK":
        return {"command": "lock", "reason": "manual"}
    if command == "GET_STATUS":
        return {"command": "status"}
    if command.startswith("MESSAGE:"):
        return {"command": "message", "message": command.split(":", 1)[1]}
    if command.startswith("SET_LIMIT:"):
        return {"command": "set_limit", "minutes": int(command.split(":", 1)[1])}
    if command.startswith("ADD_LOCK_TIME:"):
        return {"command": "add_lock_time", "time": command.split(":", 1)[1]}
    if command == "CLEAR_USAGE_LIMIT":
        return {"command": "clear_usage_limit"}
    if command == "CLEAR_LOCK_TIMES":
        return {"command": "clear_lock_times"}
    if command == "CLEAR_ALL":
        return {"command": "clear_all"}
    return {"command": command.lower()}


def is_policy_command(body):
    return body.get("command") in {
        "apply_policy",
        "set_limit",
        "add_lock_time",
        "clear_usage_limit",
        "clear_lock_times",
        "clear_all",
        "set_monitored_users",
    }


def load_pending_commands(pending_file=None):
    pending_path = os.fspath(pending_file or os.environ.get("KID_PC_PENDING_COMMANDS_FILE", PENDING_COMMANDS_FILE))
    if not os.path.exists(pending_path):
        return {}
    try:
        with open(pending_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    PENDING_COMMANDS.clear()
    PENDING_COMMANDS.update(data)
    return PENDING_COMMANDS


def save_pending_commands(pending_file=None):
    atomic_write_json(pending_file or os.environ.get("KID_PC_PENDING_COMMANDS_FILE", PENDING_COMMANDS_FILE), PENDING_COMMANDS)


def record_pending_command(ip, body, last_error, pending_file=None):
    PENDING_COMMANDS[ip] = {
        "body": body,
        "last_error": last_error,
        "created_at": datetime.now().isoformat(),
    }
    save_pending_commands(pending_file)


def sync_pending_command(ip, sender=None, pending_file=None):
    pending = PENDING_COMMANDS.get(ip)
    if not pending:
        return False
    sender = sender or send_signed_body
    success, response = sender(ip, pending["body"])
    if success:
        PENDING_COMMANDS.pop(ip, None)
        save_pending_commands(pending_file)
        return True
    pending["last_error"] = response
    save_pending_commands(pending_file)
    return False


def sync_pending_devices_once(sender=None, pending_file=None):
    synced = 0
    for ip in sorted(list(PENDING_COMMANDS)):
        if sync_pending_command(ip, sender=sender, pending_file=pending_file):
            synced += 1
    return synced


def run_pending_sync_loop(stop_event=None, interval_seconds=30):
    while True:
        sync_pending_devices_once()
        if stop_event is None:
            time.sleep(interval_seconds)
            continue
        if stop_event.wait(interval_seconds):
            return


def start_pending_sync_thread(interval_seconds=30):
    thread = threading.Thread(
        target=run_pending_sync_loop,
        kwargs={"interval_seconds": interval_seconds},
        daemon=True,
    )
    thread.start()
    return thread


def load_agent_commands(commands_file=None):
    path = os.fspath(commands_file or os.environ.get("KID_PC_AGENT_COMMANDS_FILE", AGENT_COMMANDS_FILE))
    if not os.path.exists(path):
        AGENT_COMMANDS.clear()
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    AGENT_COMMANDS.clear()
    AGENT_COMMANDS.update(data if isinstance(data, dict) else {})
    return AGENT_COMMANDS


def save_agent_commands(commands_file=None):
    atomic_write_json(
        commands_file or os.environ.get("KID_PC_AGENT_COMMANDS_FILE", AGENT_COMMANDS_FILE),
        AGENT_COMMANDS,
    )


def command_expiry_seconds(body):
    if body.get("command") == "apply_policy":
        return None
    if body.get("command") == "message":
        return 60 * 60
    return 10 * 60


def queue_agent_command(device_id, body, commands_file=None):
    identifier = str(device_id)
    now = int(time.time())
    command = {
        "id": uuid.uuid4().hex,
        "body": dict(body),
        "created_at": now,
    }
    expiry_seconds = command_expiry_seconds(body)
    if expiry_seconds is not None:
        command["expires_at"] = now + expiry_seconds
    with AGENT_GATEWAY_LOCK:
        load_agent_commands(commands_file)
        queue = list(AGENT_COMMANDS.get(identifier, []))
        if body.get("command") == "apply_policy":
            queue = [item for item in queue if item.get("body", {}).get("command") != "apply_policy"]
        queue.append(command)
        AGENT_COMMANDS[identifier] = queue
        save_agent_commands(commands_file)
    return command


def complete_agent_commands(device_id, results, commands_file=None):
    completed_ids = {str(result.get("command_id")) for result in results if result.get("command_id")}
    if not completed_ids:
        return
    identifier = str(device_id)
    with AGENT_GATEWAY_LOCK:
        load_agent_commands(commands_file)
        remaining = [
            command
            for command in AGENT_COMMANDS.get(identifier, [])
            if str(command.get("id")) not in completed_ids
        ]
        if remaining:
            AGENT_COMMANDS[identifier] = remaining
        else:
            AGENT_COMMANDS.pop(identifier, None)
        save_agent_commands(commands_file)


def next_agent_command(device_id, commands_file=None):
    identifier = str(device_id)
    now = int(time.time())
    with AGENT_GATEWAY_LOCK:
        load_agent_commands(commands_file)
        original_queue = list(AGENT_COMMANDS.get(identifier, []))
        queue = [
            command
            for command in original_queue
            if not command.get("expires_at") or int(command["expires_at"]) > now
        ]
        if queue != original_queue:
            if queue:
                AGENT_COMMANDS[identifier] = queue
            else:
                AGENT_COMMANDS.pop(identifier, None)
            save_agent_commands(commands_file)
        return queue[0] if queue else None


def ensure_desired_policy_command(device_id, status, commands_file=None):
    load_desired_policies()
    desired = DESIRED_POLICIES.get(str(device_id))
    if not desired:
        return None
    reported_policy = status.get("policy") if isinstance(status.get("policy"), dict) else {}
    reported_version = int(status.get("policy_version") or reported_policy.get("policy_version") or 0)
    if reported_version >= int(desired.get("policy_version", 0)):
        return None
    load_agent_commands(commands_file)
    for command in AGENT_COMMANDS.get(str(device_id), []):
        body = command.get("body", {})
        if body.get("command") == "apply_policy" and body.get("policy", {}).get("policy_version") == desired.get("policy_version"):
            return command
    return queue_agent_command(
        device_id,
        {"command": "apply_policy", "policy": desired},
        commands_file=commands_file,
    )


def agent_package() -> tuple[bytes, str]:
    cached = AGENT_PACKAGE_CACHE.get(AGENT_VERSION)
    if cached:
        return cached
    root = Path(__file__).resolve().parents[1]
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for directory in (root / "src", root / "scripts"):
            for path in directory.rglob("*"):
                if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                    continue
                archive.write(path, path.relative_to(root).as_posix())
        archive.write(root / "requirements.txt", "requirements.txt")
    package = output.getvalue()
    cached = (package, hashlib.sha256(package).hexdigest())
    AGENT_PACKAGE_CACHE[AGENT_VERSION] = cached
    return cached


load_pending_commands()
load_desired_policies()
load_agent_commands()


def send_signed_body(host, body, port=9999):
    if not device_secret_for_host(host):
        return False, "No device secret configured"
    command = queue_agent_command(host, body)
    return True, f"Command queued ({command['id']}); waiting for device poll"


def query_status(ip, port=9999):
    runtime = AGENT_STATUSES.get(str(ip))
    if not runtime:
        return None
    if time.time() - float(runtime.get("seen_at", 0)) > AGENT_OFFLINE_SECONDS:
        return None
    return runtime.get("status")


def time_remaining_from_status(status):
    policy = status.get("policy")
    if not policy or policy.get("daily_limit_minutes") is None:
        return "No limits set"
    if not policy_has_monitoring(policy):
        return "No monitored users"
    used_seconds = today_usage_seconds_from_status(status)
    remaining_minutes = remaining_minutes_for_display(policy["daily_limit_minutes"], used_seconds)
    return format_remaining_minutes(remaining_minutes)


def remaining_minutes_for_display(daily_limit_minutes, used_seconds):
    remaining_seconds = int(daily_limit_minutes) * 60 - int(used_seconds)
    if remaining_seconds <= 0:
        return 0
    return int((remaining_seconds + 59) / 60)


def format_remaining_minutes(minutes):
    unit = "minute" if minutes == 1 else "minutes"
    return f"{minutes} {unit}"


def temporary_unlock_from_status(status):
    state = status.get("state", {}) if status else {}
    unlock_until = state.get("temporary_unlock_until")
    if not unlock_until:
        return None
    try:
        deadline = datetime.fromisoformat(unlock_until)
    except ValueError:
        return str(unlock_until)
    return f"Until {deadline:%H:%M} today"


def current_user_from_status(status):
    return status.get("current_user")


def clean_user_list(users):
    if isinstance(users, str):
        users = users.split(",")
    cleaned = []
    seen = set()
    for user in users or []:
        value = str(user).strip()
        if not value or value in seen:
            continue
        cleaned.append(value)
        seen.add(value)
    return cleaned


def exclude_exempt_users(users, exempt_users):
    exemptions = clean_user_list(exempt_users)
    return [
        user
        for user in clean_user_list(users)
        if not any(_name_matches(exempt_user, user) for exempt_user in exemptions)
    ]


def monitored_user_candidates_from_status(status, fallback_users=None):
    candidates = []
    policy = status.get("policy") or {} if status else {}
    state = status.get("state", {}) if status else {}
    candidates.extend(policy.get("monitored_users") or [])
    candidates.extend(fallback_users or [])
    candidates.extend(status.get("available_users") or [] if status else [])
    candidates.extend((state.get("usage_seconds_by_user") or {}).keys())
    current_user = status.get("current_user") if status else None
    if current_user:
        candidates.append(current_user)
    return dedupe_user_variants(
        exclude_exempt_users(candidates, policy.get("exempt_users", []))
    )


def account_row_candidates_from_status(status, fallback_users=None):
    return dedupe_user_variants(monitored_user_candidates_from_status(status, fallback_users))


def _username_variants(username):
    normalized = str(username or "").strip()
    if not normalized:
        return set()
    variants = {normalized.lower()}
    if "\\" in normalized:
        variants.add(normalized.rsplit("\\", 1)[1].lower())
    if "@" in normalized:
        variants.add(normalized.split("@", 1)[0].lower())
    return variants


def _name_matches(configured, actual):
    return bool(_username_variants(configured) & _username_variants(actual))


def dedupe_user_variants(users):
    deduplicated = []
    for user in clean_user_list(users):
        if any(_name_matches(existing, user) for existing in deduplicated):
            continue
        deduplicated.append(user)
    return deduplicated


def policy_has_monitoring(policy):
    if "monitored_users" not in policy and "monitor_all_users" not in policy:
        return True
    return bool(policy.get("monitor_all_users") or policy.get("monitored_users"))


def status_user_is_monitored(status, username):
    if not status or not username:
        return False
    policy = status.get("policy") or {}
    exempt_users = policy.get("exempt_users") or []
    if any(_name_matches(exempt_user, username) for exempt_user in exempt_users):
        return False
    if "monitored_users" not in policy and "monitor_all_users" not in policy:
        return True
    if policy.get("monitor_all_users"):
        return True
    return any(_name_matches(monitored_user, username) for monitored_user in policy.get("monitored_users") or [])


def _usage_seconds_for_display_user(usage, username):
    return sum(
        int(seconds)
        for used_username, seconds in usage.items()
        if _name_matches(username, used_username)
    )


def format_usage_duration(seconds):
    minutes = max(0, int(seconds) // 60)
    hours, remaining_minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {remaining_minutes}m"
    return f"{remaining_minutes}m"


def today_usage_seconds_from_status(status, fallback_monitored_users=None):
    state = status.get("state", {}) if status else {}
    usage = state.get("usage_seconds_by_user", {})
    policy = status.get("policy") or {} if status else {}
    legacy_monitoring = "monitored_users" not in policy and "monitor_all_users" not in policy
    source_users = policy.get("monitored_users", fallback_monitored_users or [])
    monitored_users = [str(user).strip() for user in source_users if str(user).strip()]
    if policy.get("monitor_all_users"):
        exempt_users = policy.get("exempt_users") or []
        return sum(
            int(seconds)
            for username, seconds in usage.items()
            if not any(_name_matches(exempt_user, username) for exempt_user in exempt_users)
        )
    if monitored_users:
        return sum(
            int(seconds)
            for username, seconds in usage.items()
            if any(_name_matches(monitored, username) for monitored in monitored_users)
        )
    if legacy_monitoring:
        current_user = status.get("current_user") if status else None
        if current_user and current_user in usage:
            return int(usage[current_user])
        return sum(int(seconds) for seconds in usage.values())
    return 0


def today_usage_from_status(status, fallback_monitored_users=None):
    return format_usage_duration(today_usage_seconds_from_status(status, fallback_monitored_users))


def account_usage_rows_from_status(status, fallback_users=None):
    if not status:
        return []
    policy = status.get("policy") or {}
    state = status.get("state", {})
    usage = state.get("usage_seconds_by_user") or {}
    current_user = status.get("current_user")
    daily_limit = policy.get("daily_limit_minutes")
    rows = []
    for username in account_row_candidates_from_status(status, fallback_users):
        is_active = bool(current_user and _name_matches(username, current_user))
        is_monitored = status_user_is_monitored(status, username)
        used_seconds = _usage_seconds_for_display_user(usage, username)
        if is_active and is_monitored:
            status_label = "Active, monitored"
        elif is_active:
            status_label = "Active (not monitored)"
        elif is_monitored:
            status_label = "Monitored"
        else:
            status_label = "Not monitored"
        if not is_monitored:
            remaining = "-"
        elif daily_limit is not None:
            remaining_minutes = remaining_minutes_for_display(daily_limit, used_seconds)
            remaining = format_remaining_minutes(remaining_minutes)
        else:
            remaining = "No limit"
        rows.append({
            "username": username,
            "status": status_label,
            "today_usage": format_usage_duration(used_seconds),
            "time_remaining": remaining,
        })
    return rows


def monitored_users_from_status(status):
    policy = status.get("policy") or {} if status else {}
    return [
        str(user).strip()
        for user in policy.get("monitored_users", [])
        if str(user).strip()
    ]


def current_user_is_monitored(status):
    if not status or not status.get("current_user"):
        return False
    return status_user_is_monitored(status, status["current_user"])


def client_status_from_status(status):
    if not status:
        return "Offline"
    state = status.get("state", {})
    lock_reason = state.get("active_lock_reason")
    if lock_reason:
        return f"Locked ({lock_reason})"
    temporary_unlock = temporary_unlock_from_status(status)
    if temporary_unlock:
        temporary_unlock = temporary_unlock[:1].lower() + temporary_unlock[1:]
        return f"Temporarily unlocked ({temporary_unlock})"
    if status.get("current_user"):
        if not current_user_is_monitored(status):
            return "Active (not monitored)"
        return "Active"
    return "Locked/Disconnected"


def apply_desired_policy_to_pc_info(ip, pc_info):
    load_desired_policies()
    policy = DESIRED_POLICIES.get(str(ip))
    if not policy:
        return pc_info
    pc_info["usage_limit"] = policy.get("daily_limit_minutes")
    pc_info["lock_times"] = [window["start"] for window in policy.get("bedtime_windows", [])]
    pc_info["monitored_users"] = list(policy.get("monitored_users", []))
    pc_info["monitored_user_candidates"] = clean_user_list(
        list(pc_info.get("available_users", [])) + list(pc_info.get("monitored_users", []))
    )
    pc_info["account_usage_rows"] = []
    pc_info["time_remaining"] = None
    return pc_info


def apply_status_to_pc_info(pc_info, status, ip=None):
    if not status:
        pc_info["client_status"] = "Offline"
        pc_info["status"] = "offline"
        pc_info["locked"] = False
        pc_info.pop("current_user", None)
        pc_info["today_usage"] = "0m"
        pc_info["time_remaining"] = None
        pc_info["monitored_user_candidates"] = clean_user_list(
            list(pc_info.get("available_users", [])) + list(pc_info.get("monitored_users", []))
        )
        pc_info["account_usage_rows"] = []
        if ip:
            apply_desired_policy_to_pc_info(ip, pc_info)
        return pc_info

    policy = status.get("policy") or {}
    state = status.get("state", {})
    current_user = status.get("current_user")
    lock_reason = state.get("active_lock_reason")

    pc_info["status"] = "online"
    pc_info["client_status"] = client_status_from_status(status)
    pc_info["locked"] = bool(lock_reason)
    pc_info["current_user_is_monitored"] = current_user_is_monitored(status)
    pc_info["monitored_user_status"] = (
        "Active"
        if pc_info["current_user_is_monitored"]
        else "No monitored user active"
    )
    if current_user:
        pc_info["current_user"] = current_user
    else:
        pc_info.pop("current_user", None)
    if "monitored_users" in policy:
        pc_info["monitored_users"] = list(policy.get("monitored_users") or [])
    pc_info["monitored_user_candidates"] = monitored_user_candidates_from_status(
        status,
        list(pc_info.get("available_users", [])) + list(pc_info.get("monitored_users", [])),
    )
    pc_info["account_usage_rows"] = account_usage_rows_from_status(
        status,
        list(pc_info.get("available_users", [])) + list(pc_info.get("monitored_users", [])),
    )
    pc_info["usage_limit"] = policy.get("daily_limit_minutes")
    pc_info["lock_times"] = [window["start"] for window in policy.get("bedtime_windows", [])]
    pc_info["time_remaining"] = time_remaining_from_status(status)
    pc_info["temporary_unlock"] = temporary_unlock_from_status(status)
    pc_info["today_usage"] = today_usage_from_status(status, pc_info.get("monitored_users"))
    if ip and str(ip) in PENDING_COMMANDS:
        apply_desired_policy_to_pc_info(ip, pc_info)
    return pc_info


def get_local_ip():
    """Get the local IP address of this machine"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except:
        return "127.0.0.1"

def check_pc_status(ip, port=9999):
    """Check if a PC is locked"""
    status = query_status(ip, port=port)
    if not status:
        return "UNKNOWN"
    state = status.get("state", {})
    return "LOCKED" if state.get("active_lock_reason") else "UNLOCKED"

def get_current_user(ip, port=9999):
    """Get the current username logged in on the kid PC (as reported by the agent)."""
    status = query_status(ip, port=port)
    return current_user_from_status(status) if status else None

def get_usage_limit(ip, port=9999):
    """Get the current usage limit in minutes"""
    status = query_status(ip, port=port)
    policy = status.get("policy") if status else None
    return policy.get("daily_limit_minutes") if policy else None

def get_lock_times(ip, port=9999):
    """Get scheduled lock times"""
    status = query_status(ip, port=port)
    policy = status.get("policy") if status else None
    if not policy:
        return None
    return [window["start"] for window in policy.get("bedtime_windows", [])]

def get_time_remaining(ip, port=9999):
    """Get time remaining until next lock"""
    status = query_status(ip, port=port)
    return time_remaining_from_status(status) if status else None

def scan_for_servers(port=9999):
    """Refresh devices registered through client-initiated polling."""
    global last_scan_time
    ensure_paired_devices_visible()
    last_scan_time = datetime.now()
    return discovered_pcs

def send_command(host, command, port=9999):
    """Send a command to the remote PC"""
    body = command_body_from_legacy(command)
    success, response = send_signed_body(host, body, port=port)
    if not success and is_policy_command(body):
        record_pending_command(host, body, response)
    return success, response


def apply_policy_command(ip, body, current_status=None):
    policy = update_desired_policy(ip, body, current_status=current_status)
    apply_body = {"command": "apply_policy", "policy": policy}
    success, response = send_signed_body(ip, apply_body)
    if success:
        PENDING_COMMANDS.pop(ip, None)
        save_pending_commands()
        return True, response, False
    record_pending_command(ip, apply_body, response)
    return True, f"Policy saved on parent; pending sync ({response})", True

@app.route('/')
def index():
    """Main page showing all discovered PCs"""
    ensure_paired_devices_visible()

    # Update runtime status for all PCs from a single signed status request.
    for ip in list(discovered_pcs.keys()):
        if ip not in discovered_pcs:
            continue
        status = query_status(ip)
        apply_status_to_pc_info(discovered_pcs[ip], status, ip=ip)
        discovered_pcs[ip]['pending_sync'] = ip in PENDING_COMMANDS

    return render_template_string(INDEX_TEMPLATE,
                                  pcs=discovered_pcs,
                                  last_scan=last_scan_time,
                                  child_install_command=child_install_command(request.url_root),
                                  mac_child_install_command=mac_child_install_command(request.url_root))

@app.route('/scan')
def scan():
    """Scan for PCs and redirect to main page"""
    scan_for_servers()
    return redirect(url_for('index'))

@app.route('/control/<ip>')
def control(ip):
    """Control page for a specific PC"""
    pc_info = discovered_pcs.get(ip, {'hostname': 'Unknown', 'status': 'unknown'})
    sync_pending_command(ip)
    status = query_status(ip)
    apply_status_to_pc_info(pc_info, status, ip=ip)
    pc_info['pending_sync'] = ip in PENDING_COMMANDS

    return render_template_string(CONTROL_TEMPLATE, ip=ip, pc_info=pc_info)

@app.route('/action', methods=['POST'])
def action():
    """Execute an action on a PC"""
    data = request.json
    ip = data.get('ip')
    action_type = data.get('action')
    
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Action request: {action_type} for {ip}")
    
    if action_type == 'lock':
        success, response = send_command(ip, "LOCK")
    elif action_type == 'shutdown':
        success, response = send_command(ip, "SHUTDOWN")
    elif action_type == 'message':
        message = data.get('message', '')
        success, response = send_command(ip, f"MESSAGE:{message}")
    elif action_type == 'set_limit':
        minutes = data.get('minutes', 120)
        success, response, _ = apply_policy_command(
            ip,
            {"command": "set_limit", "minutes": int(minutes)},
            current_status=query_status(ip),
        )
    elif action_type == 'add_lock_time':
        lock_time = data.get('time', '21:00')
        success, response, _ = apply_policy_command(
            ip,
            {"command": "add_lock_time", "time": lock_time},
            current_status=query_status(ip),
        )
    elif action_type == 'clear_usage_limit':
        success, response, _ = apply_policy_command(
            ip,
            {"command": "clear_usage_limit"},
            current_status=query_status(ip),
        )
    elif action_type == 'clear_lock_times':
        success, response, _ = apply_policy_command(
            ip,
            {"command": "clear_lock_times"},
            current_status=query_status(ip),
        )
    elif action_type == 'set_monitored_users':
        success, response, _ = apply_policy_command(
            ip,
            {"command": "set_monitored_users", "monitored_users": clean_user_list(data.get("monitored_users", []))},
            current_status=query_status(ip),
        )
    elif action_type == 'temporary_unlock':
        body = {"command": "temporary_unlock"}
        if data.get("minutes") is not None:
            body["minutes"] = int(data["minutes"])
        elif data.get("until") in {"bedtime", "end_of_day"}:
            body["until"] = data["until"]
        else:
            body = None
            success, response = False, "Temporary unlock requires a duration"
        if body is not None:
            success, response = send_signed_body(ip, body)
    elif action_type == 'cancel_temporary_unlock':
        success, response = send_signed_body(ip, {"command": "cancel_temporary_unlock"})
    elif action_type == 'clear_all':
        success, response, _ = apply_policy_command(
            ip,
            {"command": "clear_all"},
            current_status=query_status(ip),
        )
    else:
        success, response = False, "Unknown action"

    pending = ip in PENDING_COMMANDS
    if pending and not success:
        response = f"{response}; policy change saved as pending sync"

    return jsonify({'success': success, 'response': response, 'pending': pending})


@app.route('/api/pair', methods=['POST'])
def pair_child():
    data = request.get_json(silent=True) or {}
    expected_token = current_pairing_token()
    if not expected_token or data.get("token") != expected_token:
        return jsonify({"success": False, "error": "invalid pairing token"}), 403

    last_ip = str(data.get("ip") or request.remote_addr or "").strip()
    device_id = str(data.get("device_id") or last_ip).strip()
    secret = str(data.get("secret") or "").strip()
    hostname = str(data.get("hostname") or f"Device {device_id}").strip()
    platform = str(data.get("platform") or "windows").strip().lower()
    monitored_users = data.get("monitored_users") or []
    if isinstance(monitored_users, str):
        monitored_users = [monitored_users]
    available_users = clean_user_list(data.get("available_users", [])) if "available_users" in data else None
    existing_profile = load_device_profiles().get(device_id, {})
    existing_policy = load_desired_policies().get(device_id, {})
    if isinstance(existing_policy, dict) and existing_policy.get("monitored_users") is not None:
        monitored_users = existing_policy.get("monitored_users") or []
    elif isinstance(existing_profile, dict) and existing_profile.get("monitored_users") is not None:
        monitored_users = existing_profile.get("monitored_users") or monitored_users
    try:
        save_device_secret(device_id, secret)
        profiles = save_device_profile(
            device_id,
            hostname,
            monitored_users,
            platform=platform,
            last_ip=last_ip,
            available_users=available_users,
        )
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    profile = profiles.get(device_id, {}) if isinstance(profiles.get(device_id), dict) else {}
    available_users = clean_user_list(profile.get("available_users", []))

    discovered_pcs[device_id] = {
        "hostname": hostname or f"Device {device_id}",
        "status": "online",
        "locked": False,
        "last_seen": datetime.now(),
        "pending_sync": device_id in PENDING_COMMANDS,
        "monitored_users": [str(user).strip() for user in monitored_users if str(user).strip()],
        "available_users": available_users,
        "platform": platform,
        "last_ip": last_ip,
    }
    return jsonify({
        "success": True,
        "ip": last_ip,
        "device_id": device_id,
        "hostname": hostname,
        "monitored_users": monitored_users,
        "available_users": available_users,
        "platform": platform,
    })


@app.route('/api/agent/poll', methods=['POST'])
def agent_poll():
    envelope = request.get_json(silent=True) or {}
    untrusted_body = envelope.get("body") if isinstance(envelope, dict) else None
    device_id = str((untrusted_body or {}).get("device_id") or "").strip()
    secret_hex = device_secret_for_host(device_id)
    if not device_id or not secret_hex:
        return jsonify({"success": False, "error": "unknown device"}), 403
    secret = bytes.fromhex(secret_hex)
    try:
        body = verify_message(envelope, secret, now=None, nonce_store=AGENT_POLL_NONCES)
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 403

    status = body.get("status") if isinstance(body.get("status"), dict) else {}
    agent_version = str(body.get("agent_version") or "0.0.0")
    last_ip = str(request.remote_addr or "")
    AGENT_STATUSES[device_id] = {
        "status": status,
        "seen_at": time.time(),
        "agent_version": agent_version,
        "last_ip": last_ip,
    }
    profiles = update_device_profile_runtime(
        device_id,
        last_ip,
        agent_version,
        available_users=status.get("available_users") if "available_users" in status else None,
    )
    profile = profiles.get(device_id, {}) if isinstance(profiles.get(device_id), dict) else {}
    entry = discovered_pcs.setdefault(device_id, {})
    entry.update({
        "hostname": profile.get("hostname") or f"Device {device_id}",
        "platform": profile.get("platform"),
        "last_ip": last_ip,
        "agent_version": agent_version,
        "available_users": clean_user_list(profile.get("available_users", [])),
        "last_seen": datetime.now(),
        "status": "online",
    })
    complete_agent_commands(device_id, body.get("results") or [])
    ensure_desired_policy_command(device_id, status)
    command = next_agent_command(device_id)
    update = None
    if agent_version != AGENT_VERSION:
        _package, package_sha256 = agent_package()
        public_base = os.environ.get("KID_PC_PUBLIC_URL", request.url_root).rstrip("/")
        update = {
            "version": AGENT_VERSION,
            "url": f"{public_base}/api/agent/package/{AGENT_VERSION}",
            "sha256": package_sha256,
        }
    response_body = {"command": command, "update": update, "poll_after_seconds": 5}
    return jsonify(sign_message(response_body, secret))


@app.route('/api/agent/package/<version>', methods=['GET'])
def agent_package_download(version):
    if version != AGENT_VERSION:
        return jsonify({"success": False, "error": "unknown agent version"}), 404
    package, package_sha256 = agent_package()
    return Response(
        package,
        mimetype="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="kid-pc-monitor-agent-{AGENT_VERSION}.zip"',
            "X-Content-SHA256": package_sha256,
        },
    )

# HTML Templates
INDEX_TEMPLATE = '''
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Kids PC Control Panel</title>
    <style>
        body {
            font-family: Arial, sans-serif;
            margin: 0;
            padding: 20px;
            background-color: #f0f0f0;
        }
        .container {
            max-width: 600px;
            margin: 0 auto;
        }
        h1 {
            color: #333;
            text-align: center;
        }
        .scan-btn {
            display: block;
            width: 100%;
            padding: 15px;
            margin: 20px 0;
            background-color: #4CAF50;
            color: white;
            border: none;
            border-radius: 5px;
            font-size: 16px;
            cursor: pointer;
        }
        .scan-btn:hover {
            background-color: #45a049;
        }
        .pc-card {
            background: white;
            padding: 20px;
            margin: 10px 0;
            border-radius: 10px;
            box-shadow: 0 2px 5px rgba(0,0,0,0.1);
            cursor: pointer;
            transition: transform 0.2s;
        }
        .pc-card:hover {
            transform: translateY(-2px);
            box-shadow: 0 4px 10px rgba(0,0,0,0.15);
        }
        .pc-name {
            font-size: 18px;
            font-weight: bold;
            color: #333;
        }
        .pc-ip {
            color: #666;
            font-size: 14px;
        }
        .status {
            display: inline-block;
            padding: 5px 10px;
            border-radius: 15px;
            font-size: 12px;
            margin-top: 10px;
        }
        .status.online {
            background-color: #4CAF50;
            color: white;
        }
        .status.locked {
            background-color: #ff9800;
            color: white;
        }
        .status.offline {
            background-color: #9e9e9e;
            color: white;
        }
        .last-scan {
            text-align: center;
            color: #666;
            font-size: 14px;
            margin-top: 20px;
        }
        .install-panel {
            background: white;
            padding: 16px;
            margin: 16px 0 20px;
            border-radius: 8px;
            box-shadow: 0 2px 5px rgba(0,0,0,0.1);
        }
        .install-panel h2 {
            margin: 0 0 10px;
            color: #333;
            font-size: 18px;
        }
        .install-command {
            width: 100%;
            min-height: 120px;
            box-sizing: border-box;
            padding: 10px;
            border: 1px solid #ddd;
            border-radius: 5px;
            font-family: Consolas, monospace;
            font-size: 13px;
            resize: vertical;
        }
        .copy-btn {
            width: 100%;
            padding: 12px;
            margin-top: 10px;
            background-color: #2196F3;
            color: white;
            border: none;
            border-radius: 5px;
            font-size: 15px;
            cursor: pointer;
        }
        .copy-btn:hover {
            background-color: #0b7dda;
        }
    </style>
    <script>
        // Auto-refresh every 30 seconds
        setTimeout(function() {
            location.reload();
        }, 30000);
        function copyInstallCommand(elementId) {
            const command = document.getElementById(elementId);
            command.select();
            command.setSelectionRange(0, command.value.length);
            navigator.clipboard.writeText(command.value).catch(function() {
                document.execCommand('copy');
            });
        }
    </script>
</head>
<body>
    <div class="container">
        <h1>👨‍👩‍👧‍👦 Kids PC Control Panel</h1>

        <div class="install-panel">
            <h2>Child Windows install command</h2>
            <textarea id="child-install-command" class="install-command" readonly>{{ child_install_command }}</textarea>
            <button type="button" class="copy-btn" onclick="copyInstallCommand('child-install-command')">Copy Windows command</button>
        </div>

        <div class="install-panel">
            <h2>Child macOS install command</h2>
            <textarea id="mac-child-install-command" class="install-command" readonly>{{ mac_child_install_command }}</textarea>
            <button type="button" class="copy-btn" onclick="copyInstallCommand('mac-child-install-command')">Copy macOS command</button>
        </div>
        
        <button onclick="location.href='/scan'" class="scan-btn">
            Refresh devices
        </button>
        
        {% if pcs %}
            <h2>Available devices:</h2>
            {% for ip, info in pcs.items() %}
            <div class="pc-card" onclick="location.href='/control/{{ ip }}'">
                <div class="pc-name">💻 {{ info.hostname }}</div>
                <div class="pc-ip">Device: {{ ip }}</div>
                {% if info.get('last_ip') %}
                <div class="pc-ip">Last IP: {{ info.last_ip }}</div>
                {% endif %}
                {% if info.get('platform') %}
                <div class="pc-ip">Platform: {{ info.platform }}</div>
                {% endif %}
                {% if info.get('agent_version') %}
                <div class="pc-ip">Agent: {{ info.agent_version }}</div>
                {% endif %}
                <div class="pc-ip">👥 Monitored Users:
                    {% if info.get('monitored_users') %}
                    {{ info.monitored_users|join(', ') }}
                    {% else %}
                    Not set
                    {% endif %}
                </div>
                {% if info.get('current_user') %}
                <div class="pc-ip">👤 User: {{ info.current_user }}</div>
                {% endif %}
                <div class="pc-ip">📡 Status: {{ info.get('client_status', 'Offline') }}</div>
                <div class="pc-ip">⏱️ Today: {{ info.get('today_usage', '0m') }}</div>
                {% if info.get('pending_sync') %}
                <div class="pc-ip" style="color: #ff9800;">⏳ Pending policy sync</div>
                {% endif %}
                {% if info.get('client_status') == 'Offline' %}
                <span class="status offline">● OFFLINE</span>
                {% elif info.locked %}
                <span class="status locked">🔒 LOCKED</span>
                {% else %}
                <span class="status online">● ONLINE</span>
                {% endif %}
            </div>
            {% endfor %}
        {% else %}
            <p style="text-align: center; color: #666;">
                No devices have connected yet.
            </p>
        {% endif %}
        
        {% if last_scan %}
        <div class="last-scan">
            Last scan: {{ last_scan.strftime('%I:%M %p') }}
        </div>
        {% endif %}
    </div>
</body>
</html>
'''

CONTROL_TEMPLATE = '''
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Control {{ pc_info.hostname }}</title>
    <style>
        body {
            font-family: Arial, sans-serif;
            margin: 0;
            padding: 20px;
            background-color: #f0f0f0;
        }
        .container {
            max-width: 500px;
            margin: 0 auto;
        }
        h1 {
            color: #333;
            text-align: center;
            font-size: 24px;
        }
        .back-btn {
            display: inline-block;
            padding: 10px 20px;
            background-color: #666;
            color: white;
            text-decoration: none;
            border-radius: 5px;
            margin-bottom: 20px;
        }
        .action-group {
            background: white;
            padding: 20px;
            margin: 15px 0;
            border-radius: 10px;
            box-shadow: 0 2px 5px rgba(0,0,0,0.1);
        }
        .action-title {
            font-size: 18px;
            font-weight: bold;
            margin-bottom: 15px;
            color: #333;
        }
        .btn {
            display: block;
            width: 100%;
            padding: 15px;
            margin: 10px 0;
            border: none;
            border-radius: 5px;
            font-size: 16px;
            cursor: pointer;
            transition: background-color 0.3s;
        }
        .btn-lock {
            background-color: #ff9800;
            color: white;
        }
        .btn-lock:hover {
            background-color: #e68900;
        }
        .btn-shutdown {
            background-color: #f44336;
            color: white;
        }
        .btn-shutdown:hover {
            background-color: #da190b;
        }
        .btn-message {
            background-color: #2196F3;
            color: white;
        }
        .btn-message:hover {
            background-color: #0b7dda;
        }
        .btn-limit {
            background-color: #9c27b0;
            color: white;
        }
        .btn-limit:hover {
            background-color: #7b1fa2;
        }
        input[type="text"], input[type="number"], input[type="time"] {
            width: 100%;
            padding: 10px;
            margin: 10px 0;
            border: 1px solid #ddd;
            border-radius: 5px;
            box-sizing: border-box;
            font-size: 16px;
        }
        .quick-limit {
            display: inline-block;
            padding: 8px 15px;
            margin: 5px;
            background-color: #e0e0e0;
            border-radius: 20px;
            cursor: pointer;
            font-size: 14px;
        }
        .quick-limit:hover {
            background-color: #d0d0d0;
        }
        .unlock-options {
            display: none;
            margin-top: 12px;
        }
        .unlock-grid {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 8px;
            margin-top: 10px;
        }
        .unlock-choice {
            padding: 10px;
            background-color: #2196F3;
            color: white;
            border: none;
            border-radius: 5px;
            cursor: pointer;
            font-size: 14px;
        }
        .unlock-choice:hover {
            background-color: #1976D2;
        }
        .monitored-users-form {
            margin-top: 10px;
        }
        .user-option {
            display: block;
            margin: 6px 0;
            font-size: 14px;
        }
        .user-option input {
            width: auto;
            margin-right: 6px;
        }
        .usage-table {
            width: 100%;
            border-collapse: collapse;
            margin-top: 10px;
            font-size: 14px;
        }
        .usage-table th,
        .usage-table td {
            border-bottom: 1px solid #eee;
            padding: 8px 4px;
            text-align: left;
            vertical-align: top;
        }
        .usage-table th {
            color: #555;
            font-weight: bold;
        }
        .status-message {
            padding: 15px;
            margin: 15px 0;
            border-radius: 5px;
            text-align: center;
            display: none;
        }
        .status-message.success {
            background-color: #d4edda;
            color: #155724;
        }
        .status-message.error {
            background-color: #f8d7da;
            color: #721c24;
        }
    </style>
</head>
<body>
    <div class="container">
        <a href="/" class="back-btn">← Back to PCs</a>

        <h1>💻 {{ pc_info.hostname }}</h1>
        <p style="text-align: center; color: #666;">{{ ip }}</p>
        {% if pc_info.get('current_user') %}
        <p style="text-align: center; color: #666;">👤 User: <strong>{{ pc_info.current_user }}</strong></p>
        {% endif %}
        {% if pc_info.get('pending_sync') %}
        <p style="text-align: center; color: #ff9800;">⏳ Pending policy sync. The child PC has not acknowledged the latest change yet.</p>
        {% endif %}

        <!-- Display Current Settings (Always Visible) -->
        <div class="action-group">
            <div class="action-title">📊 Current Settings</div>

            <p>📡 <strong>Client Status:</strong> {{ pc_info.get('client_status', 'Offline') }}</p>

            {% if pc_info.get('monitored_user_status') %}
            <p>👤 <strong>Monitored User Status:</strong> {{ pc_info.monitored_user_status }}</p>
            {% endif %}

            <p>👥 <strong>Monitored Users:</strong>
            {% if pc_info.get('monitored_users') %}
                {{ pc_info.monitored_users|join(', ') }}
            {% else %}
                <span style="color: #999;">Not set</span>
            {% endif %}
            </p>

            <div id="monitored-users-form" class="monitored-users-form">
                {% for user in pc_info.get('monitored_user_candidates', []) %}
                <label class="user-option">
                    <input type="checkbox" name="monitored-user" value="{{ user }}" {% if user in pc_info.get('monitored_users', []) %}checked{% endif %}>
                    {{ user }}
                </label>
                {% endfor %}
                {% if not pc_info.get('monitored_user_candidates') %}
                <p style="color: #999;">Waiting for the client to report local users.</p>
                {% endif %}
                <input type="text" id="extra-monitored-users" placeholder="Add users, comma separated">
                <button class="btn btn-limit" onclick="saveMonitoredUsers()">Save Monitored Users</button>
            </div>

            <!-- Daily Usage Limit -->
            <p>⏱️ <strong>Daily Limit Rule:</strong>
            {% if pc_info.get('usage_limit') is not none %}
                {{ pc_info.usage_limit }} minutes per monitored user ({{ (pc_info.usage_limit / 60)|round(1) }} hours)
                <button onclick="clearLimit('usage')" style="margin-left: 10px; padding: 5px 10px; background-color: #f44336; color: white; border: none; border-radius: 3px; cursor: pointer; font-size: 12px;">❌ Clear</button>
            {% else %}
                <span style="color: #999;">Not set</span>
            {% endif %}
            </p>

            {% if pc_info.get('account_usage_rows') %}
            <div>
                <strong>📈 Account Usage</strong>
                <table class="usage-table">
                    <thead>
                        <tr>
                            <th>User</th>
                            <th>Status</th>
                            <th>Today</th>
                            <th>Remaining</th>
                        </tr>
                    </thead>
                    <tbody>
                        {% for row in pc_info.account_usage_rows %}
                        <tr>
                            <td>{{ row.username }}</td>
                            <td>{{ row.status }}</td>
                            <td>{{ row.today_usage }}</td>
                            <td>{{ row.time_remaining }}</td>
                        </tr>
                        {% endfor %}
                    </tbody>
                </table>
            </div>
            {% endif %}

            {% if pc_info.get('temporary_unlock') %}
            <p>🔓 <strong>Temporary Unlock:</strong> {{ pc_info.temporary_unlock }}
                <button onclick="performAction('cancel_temporary_unlock')" style="margin-left: 10px; padding: 5px 10px; background-color: #f44336; color: white; border: none; border-radius: 3px; cursor: pointer; font-size: 12px;">Cancel Temporary Unlock</button>
            </p>
            {% endif %}

            <!-- Scheduled Locks -->
            <p>🕐 <strong>Scheduled Locks:</strong>
            {% if pc_info.get('lock_times') %}
                {{ pc_info.lock_times|join(', ') }}
                <button onclick="clearLimit('locks')" style="margin-left: 10px; padding: 5px 10px; background-color: #f44336; color: white; border: none; border-radius: 3px; cursor: pointer; font-size: 12px;">❌ Clear</button>
            {% else %}
                <span style="color: #999;">Not set</span>
            {% endif %}
            </p>

            <!-- Clear All Button -->
            {% if pc_info.get('usage_limit') is not none or pc_info.get('lock_times') %}
            <button onclick="clearLimit('all')" style="width: 100%; margin-top: 10px; padding: 10px; background-color: #ff5722; color: white; border: none; border-radius: 5px; cursor: pointer; font-size: 14px;">🗑️ Clear All Limits</button>
            {% endif %}
        </div>

        {% if pc_info.locked %}
        <div class="status-message" style="display: block; background-color: #fff3cd; color: #856404;">
            🔒 This computer is currently LOCKED
            <button class="btn btn-limit" style="margin-top: 12px;" onclick="showUnlockOptions()">
                Unlock Computer
            </button>
            <div id="unlock-options" class="unlock-options">
                <div class="unlock-grid">
                    <button class="unlock-choice" onclick="temporaryUnlockMinutes(30)">30 min</button>
                    <button class="unlock-choice" onclick="temporaryUnlockMinutes(60)">1 hour</button>
                    <button class="unlock-choice" onclick="temporaryUnlockMinutes(120)">2 hours</button>
                    <button class="unlock-choice" onclick="temporaryUnlockMinutes(180)">3 hours</button>
                    <button class="unlock-choice" onclick="temporaryUnlockUntil('bedtime')">Until bedtime</button>
                    <button class="unlock-choice" onclick="temporaryUnlockUntil('end_of_day')">All day</button>
                </div>
            </div>
        </div>
        {% endif %}
        
        <div id="status-message" class="status-message"></div>
        
        <div class="action-group">
            <div class="action-title">🔒 Quick Actions</div>
            <button class="btn btn-lock" onclick="performAction('lock')">
                Lock Computer Now
            </button>
            <button class="btn btn-shutdown" onclick="confirmAndPerform('shutdown')">
                Shutdown Computer
            </button>
        </div>
        
        <div class="action-group">
            <div class="action-title">💬 Send Message</div>
            <input type="text" id="message-text" placeholder="Type your message here...">
            <button class="btn btn-message" onclick="sendMessage()">
                Send Message
            </button>
        </div>
        
        <div class="action-group">
            <div class="action-title">⏱️ Set Time Limit</div>
            <div>Quick limits:</div>
            <div style="text-align: center;">
                <span class="quick-limit" onclick="setQuickLimit(30)">30 min</span>
                <span class="quick-limit" onclick="setQuickLimit(60)">1 hour</span>
                <span class="quick-limit" onclick="setQuickLimit(120)">2 hours</span>
                <span class="quick-limit" onclick="setQuickLimit(180)">3 hours</span>
            </div>
            <input type="number" id="limit-minutes" placeholder="Or enter minutes...">
            <button class="btn btn-limit" onclick="setLimit()">
                Set Time Limit
            </button>
        </div>
        
        <div class="action-group">
            <div class="action-title">🕐 Set Lock Time</div>
            <input type="time" id="lock-time" value="21:00">
            <button class="btn btn-limit" onclick="setLockTime()">
                Set Bedtime Lock
            </button>
        </div>
    </div>
    
    <script>
        setTimeout(function() { location.reload(); }, 30000);

        function showStatus(message, isSuccess) {
            const statusEl = document.getElementById('status-message');
            statusEl.textContent = message;
            statusEl.className = 'status-message ' + (isSuccess ? 'success' : 'error');
            statusEl.style.display = 'block';
            setTimeout(() => {
                statusEl.style.display = 'none';
            }, 3000);
        }
        
        function performAction(action) {
            fetch('/action', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    ip: '{{ ip }}',
                    action: action
                })
            })
            .then(response => response.json())
            .then(data => {
                showStatus(data.response, data.success);
                // Reload page after 2 seconds to update lock status
                if (data.success && (action === 'lock' || action === 'shutdown' || action === 'clear_all' || action === 'temporary_unlock' || action === 'cancel_temporary_unlock')) {
                    setTimeout(() => {
                        location.reload();
                    }, 2000);
                }
            });
        }

        function showUnlockOptions() {
            const options = document.getElementById('unlock-options');
            if (options) {
                options.style.display = 'block';
            }
        }

        function sendTemporaryUnlock(payload) {
            fetch('/action', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(Object.assign({
                    ip: '{{ ip }}',
                    action: 'temporary_unlock'
                }, payload))
            })
            .then(response => response.json())
            .then(data => {
                showStatus(data.response, data.success);
                if (data.success) {
                    setTimeout(() => {
                        location.reload();
                    }, 1000);
                }
            });
        }

        function temporaryUnlockMinutes(minutes) {
            sendTemporaryUnlock({minutes: minutes});
        }

        function temporaryUnlockUntil(until) {
            sendTemporaryUnlock({until: until});
        }
        
        function confirmAndPerform(action) {
            if (confirm('Are you sure you want to shutdown this computer?')) {
                performAction(action);
            }
        }
        
        function sendMessage() {
            const message = document.getElementById('message-text').value;
            if (!message) {
                showStatus('Please enter a message', false);
                return;
            }
            
            fetch('/action', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    ip: '{{ ip }}',
                    action: 'message',
                    message: message
                })
            })
            .then(response => response.json())
            .then(data => {
                showStatus(data.response, data.success);
                if (data.success) {
                    document.getElementById('message-text').value = '';
                }
            });
        }

        function saveMonitoredUsers() {
            const selected = Array.from(document.querySelectorAll('input[name="monitored-user"]:checked'))
                .map(input => input.value);
            const extraInput = document.getElementById('extra-monitored-users');
            const extraUsers = extraInput && extraInput.value
                ? extraInput.value.split(',').map(user => user.trim()).filter(Boolean)
                : [];
            const users = Array.from(new Set(selected.concat(extraUsers)));

            fetch('/action', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    ip: '{{ ip }}',
                    action: 'set_monitored_users',
                    monitored_users: users
                })
            })
            .then(response => response.json())
            .then(data => {
                showStatus(data.response, data.success);
                if (data.success) {
                    setTimeout(() => {
                        location.reload();
                    }, 1000);
                }
            });
        }
        
        function setQuickLimit(minutes) {
            document.getElementById('limit-minutes').value = minutes;
            setLimit();
        }
        
        function setLimit() {
            const minutes = document.getElementById('limit-minutes').value;
            if (!minutes) {
                showStatus('Please enter time in minutes', false);
                return;
            }

            fetch('/action', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    ip: '{{ ip }}',
                    action: 'set_limit',
                    minutes: parseInt(minutes)
                })
            })
            .then(response => response.json())
            .then(data => {
                showStatus(data.response, data.success);
                if (data.success) {
                    // Reload page after 1 second to show updated settings
                    setTimeout(() => {
                        location.reload();
                    }, 1000);
                }
            });
        }
        
        function setLockTime() {
            const time = document.getElementById('lock-time').value;
            if (!time) {
                showStatus('Please select a time', false);
                return;
            }

            fetch('/action', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    ip: '{{ ip }}',
                    action: 'add_lock_time',
                    time: time
                })
            })
            .then(response => response.json())
            .then(data => {
                showStatus(data.response, data.success);
                if (data.success) {
                    // Reload page after 1 second to show updated settings
                    setTimeout(() => {
                        location.reload();
                    }, 1000);
                }
            });
        }

        function clearLimit(type) {
            let confirmMsg, action;

            if (type === 'usage') {
                confirmMsg = 'Clear the daily usage limit?';
                action = 'clear_usage_limit';
            } else if (type === 'locks') {
                confirmMsg = 'Clear all scheduled lock times?';
                action = 'clear_lock_times';
            } else if (type === 'all') {
                confirmMsg = 'Clear ALL limits and scheduled locks?';
                action = 'clear_all';
            }

            if (!confirm(confirmMsg)) {
                return;
            }

            fetch('/action', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    ip: '{{ ip }}',
                    action: action
                })
            })
            .then(response => response.json())
            .then(data => {
                showStatus(data.response, data.success);
                if (data.success) {
                    // Reload page after 1 second to show updated settings
                    setTimeout(() => {
                        location.reload();
                    }, 1000);
                }
            });
        }
    </script>
</body>
</html>
'''

if __name__ == '__main__':
    port = panel_port()

    # Do initial scan
    print("Performing initial scan...")
    scan_for_servers()
    
    # Start the web server
    print(f"\nWeb Control Panel starting...")
    print(f"Access from your phone at: http://{get_local_ip()}:{port}")
    print(f"Or from this PC at: http://localhost:{port}")
    start_pending_sync_thread()
    app.run(host='0.0.0.0', port=port, debug=False)
