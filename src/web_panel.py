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
from urllib.request import urlopen
from werkzeug.middleware.proxy_fix import ProxyFix
from zoneinfo import ZoneInfo

from src.agent_auth import AuthError, NonceStore, sign_message, verify_message
from src.policy import Policy
from src.state_store import atomic_write_json
from src.version import AGENT_VERSION

app = Flask(__name__, static_folder=str(Path(__file__).resolve().parent.parent / "static"))
if os.environ.get("KID_PC_TRUST_PROXY", "").strip().lower() in {"1", "true", "yes", "on"}:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

# Store discovered PCs
discovered_pcs = {}
last_scan_time = None
PENDING_COMMANDS = {}
DESIRED_POLICIES = {}
DATA_DIRECTORY = os.environ.get("KID_PC_DATA_DIR", "").strip()


def default_data_file(name):
    return os.path.join(DATA_DIRECTORY, name) if DATA_DIRECTORY else name


PENDING_COMMANDS_FILE = os.environ.get("KID_PC_PENDING_COMMANDS_FILE", default_data_file("pending_commands.json"))
DESIRED_POLICIES_FILE = os.environ.get("KID_PC_DESIRED_POLICIES_FILE", default_data_file("desired_policies.json"))
DEVICE_SECRETS_FILE = os.environ.get("KID_PC_DEVICE_SECRETS_FILE", default_data_file("device_secrets.json"))
DEVICE_PROFILES_FILE = os.environ.get("KID_PC_DEVICE_PROFILES_FILE", default_data_file("device_profiles.json"))
PAIRING_TOKEN_FILE = os.environ.get("KID_PC_PAIRING_TOKEN_FILE", default_data_file("pairing.token"))
PANEL_PASSWORD_FILE = os.environ.get("KID_PC_PANEL_PASSWORD_FILE", default_data_file("panel.password"))
AGENT_COMMANDS_FILE = os.environ.get("KID_PC_AGENT_COMMANDS_FILE", default_data_file("agent_commands.json"))
AGENT_STATUSES_FILE = os.environ.get("KID_PC_AGENT_STATUSES_FILE", default_data_file("agent_statuses.json"))
RAW_BASE = os.environ.get("KID_PC_RAW_BASE", "https://raw.githubusercontent.com/foxtwobao/kidone/main")
AGENT_COMMANDS = {}
AGENT_STATUSES = {}
AGENT_POLL_NONCES = NonceStore()
AGENT_TIME_NONCES = NonceStore()
AGENT_GATEWAY_LOCK = threading.RLock()
AGENT_OFFLINE_SECONDS = 45
AGENT_PACKAGE_CACHE = {}
SWIFT_UPDATE_MANIFEST_CACHE = {}


@app.before_request
def require_panel_authentication():
    if request.path == "/healthz" or request.path == "/api/pair" or request.path.startswith("/api/agent/"):
        return None
    password = current_panel_password()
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


def current_panel_password():
    env_value = os.environ.get("KID_PC_PANEL_PASSWORD")
    if env_value:
        return env_value.strip()
    password_file = os.environ.get("KID_PC_PANEL_PASSWORD_FILE", PANEL_PASSWORD_FILE)
    if os.path.exists(password_file):
        try:
            with open(password_file, "r", encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError:
            return ""
    return ""


def public_base_url(fallback):
    configured = os.environ.get("KID_PC_PUBLIC_URL", "").strip()
    return (configured or str(fallback)).rstrip("/")


def policy_timezone_name():
    name = os.environ.get("KID_PC_TIMEZONE", "UTC").strip() or "UTC"
    ZoneInfo(name)
    return name


def trusted_time_body(challenge):
    return {
        "server_time": int(time.time()),
        "timezone": policy_timezone_name(),
        "challenge": challenge,
    }


def update_manifest_for_agent(agent_version, runtime, architecture):
    if agent_version == AGENT_VERSION:
        return None
    if runtime == "swift":
        try:
            return swift_agent_update_manifest(architecture)
        except (OSError, ValueError):
            return None
    _package, package_sha256 = agent_package()
    public_base = public_base_url(request.url_root)
    return {
        "version": AGENT_VERSION,
        "url": f"{public_base}/api/agent/package/{AGENT_VERSION}",
        "sha256": package_sha256,
    }


@app.get("/healthz")
def healthz():
    return jsonify({
        "status": "ok",
        "version": AGENT_VERSION,
        "timezone": policy_timezone_name(),
    })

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
    runtime=None,
    architecture=None,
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
    if runtime:
        profile["runtime"] = str(runtime)
    if architecture:
        profile["architecture"] = str(architecture)
    profiles[device_id] = profile
    atomic_write_json(path, profiles)
    return profiles


def update_device_profile_runtime(
    device_id,
    last_ip,
    agent_version,
    available_users=None,
    runtime=None,
    architecture=None,
    profiles_file=None,
):
    path = profiles_file or os.environ.get("KID_PC_DEVICE_PROFILES_FILE", DEVICE_PROFILES_FILE)
    profiles = load_device_profiles(path)
    profile = profiles.get(str(device_id))
    if not isinstance(profile, dict):
        return profiles
    changed = False
    for key, value in (
        ("last_ip", last_ip),
        ("agent_version", agent_version),
        ("runtime", runtime),
        ("architecture", architecture),
    ):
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
    updated_at = (now_provider or (lambda: datetime.now().astimezone()))()
    if not isinstance(updated_at, str):
        if updated_at.tzinfo is None:
            updated_at = updated_at.astimezone()
        updated_at = updated_at.isoformat()
    policy["updated_at"] = updated_at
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
    script_url = f"{RAW_BASE}/scripts/install_child_macos_swift.sh"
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


def load_agent_statuses(statuses_file=None):
    path = os.fspath(statuses_file or os.environ.get("KID_PC_AGENT_STATUSES_FILE", AGENT_STATUSES_FILE))
    if not os.path.exists(path):
        AGENT_STATUSES.clear()
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    valid = {
        str(device_id): runtime
        for device_id, runtime in data.items()
        if isinstance(runtime, dict) and isinstance(runtime.get("status"), dict)
    } if isinstance(data, dict) else {}
    AGENT_STATUSES.clear()
    AGENT_STATUSES.update(valid)
    return AGENT_STATUSES


def save_agent_statuses(statuses_file=None):
    atomic_write_json(
        statuses_file or os.environ.get("KID_PC_AGENT_STATUSES_FILE", AGENT_STATUSES_FILE),
        AGENT_STATUSES,
    )


def record_agent_status(device_id, status, *, seen_at=None, statuses_file=None, **metadata):
    identifier = str(device_id)
    now = float(time.time() if seen_at is None else seen_at)
    with AGENT_GATEWAY_LOCK:
        previous = AGENT_STATUSES.get(identifier, {})
        runtime = {
            "status": dict(status),
            "seen_at": now,
            **{key: value for key, value in metadata.items() if value is not None},
        }
        last_persisted_at = float(previous.get("persisted_at", 0))
        if last_persisted_at:
            runtime["persisted_at"] = last_persisted_at
        AGENT_STATUSES[identifier] = runtime
        if not last_persisted_at or now - last_persisted_at >= 30:
            runtime["persisted_at"] = now
            save_agent_statuses(statuses_file)
    return runtime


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
        try:
            import tzdata
        except ImportError:
            tzdata = None
        if tzdata is not None:
            tzdata_root = Path(tzdata.__file__).resolve().parent
            for path in tzdata_root.rglob("*"):
                if path.is_file() and path.suffix not in {".pyc", ".pyo"}:
                    archive.write(path, (Path("tzdata") / path.relative_to(tzdata_root)).as_posix())
        archive.write(root / "requirements.txt", "requirements.txt")
    package = output.getvalue()
    cached = (package, hashlib.sha256(package).hexdigest())
    AGENT_PACKAGE_CACHE[AGENT_VERSION] = cached
    return cached


def swift_agent_update_manifest(architecture, version=AGENT_VERSION, opener=urlopen):
    architecture = str(architecture or "").strip().lower()
    if architecture not in {"arm64", "x86_64"}:
        raise ValueError("unsupported Swift agent architecture")
    cache_key = (version, architecture)
    cached = SWIFT_UPDATE_MANIFEST_CACHE.get(cache_key)
    if cached:
        return dict(cached)
    release_base = os.environ.get(
        "KID_PC_SWIFT_RELEASE_BASE",
        f"https://github.com/foxtwobao/kidone/releases/download/swift-v{version}",
    ).rstrip("/")
    asset_url = f"{release_base}/kidpc-monitor-macos-{architecture}"
    with opener(f"{asset_url}.sha256", timeout=15) as response:
        checksum = response.read().decode("ascii").split()[0].lower()
    if len(checksum) != 64 or any(character not in "0123456789abcdef" for character in checksum):
        raise ValueError("invalid Swift agent checksum")
    manifest = {"version": version, "url": asset_url, "sha256": checksum}
    SWIFT_UPDATE_MANIFEST_CACHE[cache_key] = manifest
    return dict(manifest)


load_pending_commands()
load_desired_policies()
load_agent_commands()
load_agent_statuses()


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


def query_status_snapshot(ip):
    with AGENT_GATEWAY_LOCK:
        runtime = AGENT_STATUSES.get(str(ip))
        return dict(runtime) if runtime else None


def status_snapshot_is_from_today(status, seen_at=None, now=None):
    timezone = ZoneInfo(policy_timezone_name())
    current = now or datetime.now(timezone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone)
    else:
        current = current.astimezone(timezone)
    reported_date = (status.get("state") or {}).get("current_date")
    if reported_date:
        return str(reported_date) == current.date().isoformat()
    if seen_at is None:
        return False
    return datetime.fromtimestamp(float(seen_at), timezone).date() == current.date()


def format_status_reported_at(seen_at, include_date=False):
    if seen_at is None:
        return None
    reported = datetime.fromtimestamp(float(seen_at), ZoneInfo(policy_timezone_name()))
    return reported.strftime("%Y-%m-%d %H:%M" if include_date else "%H:%M")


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
    policy_timezone = ZoneInfo(policy_timezone_name())
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=policy_timezone)
    else:
        deadline = deadline.astimezone(policy_timezone)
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


def apply_status_to_pc_info(pc_info, status, ip=None, online=True, seen_at=None):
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
        pc_info.pop("usage_as_of", None)
        pc_info.pop("last_reported_at", None)
        if ip:
            apply_desired_policy_to_pc_info(ip, pc_info)
        return pc_info

    if not online:
        pc_info["client_status"] = "Offline"
        pc_info["status"] = "offline"
        pc_info["locked"] = False
        pc_info.pop("current_user", None)
        pc_info.pop("temporary_unlock", None)
        pc_info["current_user_is_monitored"] = False
        pc_info["monitored_user_status"] = "No monitored user active"
        pc_info["last_reported_at"] = format_status_reported_at(seen_at, include_date=True)
        if ip:
            apply_desired_policy_to_pc_info(ip, pc_info)
        if status_snapshot_is_from_today(status, seen_at=seen_at):
            offline_status = dict(status)
            offline_status["current_user"] = None
            pc_info["today_usage"] = today_usage_from_status(
                offline_status,
                pc_info.get("monitored_users"),
            )
            pc_info["usage_as_of"] = format_status_reported_at(seen_at)
            pc_info["account_usage_rows"] = account_usage_rows_from_status(
                offline_status,
                list(pc_info.get("available_users", [])) + list(pc_info.get("monitored_users", [])),
            )
            for row in pc_info["account_usage_rows"]:
                row["time_remaining"] = "-"
        else:
            pc_info["today_usage"] = "0m"
            pc_info["account_usage_rows"] = []
            pc_info.pop("usage_as_of", None)
        pc_info["time_remaining"] = None
        pc_info["monitored_user_candidates"] = monitored_user_candidates_from_status(
            status,
            list(pc_info.get("available_users", [])) + list(pc_info.get("monitored_users", [])),
        )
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
    pc_info.pop("usage_as_of", None)
    pc_info.pop("last_reported_at", None)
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


def display_status(ip):
    status = query_status(ip)
    if status is not None:
        snapshot = query_status_snapshot(ip)
        return status, True, snapshot.get("seen_at") if snapshot else None
    snapshot = query_status_snapshot(ip)
    if not snapshot:
        return None, False, None
    return snapshot.get("status"), False, snapshot.get("seen_at")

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
        status, online, seen_at = display_status(ip)
        apply_status_to_pc_info(discovered_pcs[ip], status, ip=ip, online=online, seen_at=seen_at)
        discovered_pcs[ip]['pending_sync'] = ip in PENDING_COMMANDS

    parent_url = public_base_url(request.url_root)
    return render_template_string(INDEX_TEMPLATE,
                                  pcs=discovered_pcs,
                                  last_scan=last_scan_time,
                                  child_install_command=child_install_command(parent_url),
                                  mac_child_install_command=mac_child_install_command(parent_url))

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
    status, online, seen_at = display_status(ip)
    apply_status_to_pc_info(pc_info, status, ip=ip, online=online, seen_at=seen_at)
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
    runtime = str(data.get("runtime") or "python").strip().lower()
    architecture = str(data.get("architecture") or "").strip().lower()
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
            runtime=runtime,
            architecture=architecture,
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
        "runtime": runtime,
        "architecture": architecture,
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
        "runtime": runtime,
        "architecture": architecture,
    })


@app.route('/api/agent/time', methods=['POST'])
def agent_time():
    envelope = request.get_json(silent=True) or {}
    untrusted_body = envelope.get("body") if isinstance(envelope, dict) else None
    device_id = str((untrusted_body or {}).get("device_id") or "").strip()
    secret_hex = device_secret_for_host(device_id)
    if not device_id or not secret_hex:
        return jsonify({"success": False, "error": "unknown device"}), 403
    secret = bytes.fromhex(secret_hex)
    try:
        body = verify_message(
            envelope,
            secret,
            now=None,
            nonce_store=AGENT_TIME_NONCES,
            max_skew_seconds=None,
        )
        challenge = str(body.get("challenge") or "")
        if not 16 <= len(challenge) <= 128:
            raise ValueError("invalid time challenge")
        response_body = trusted_time_body(challenge)
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    return jsonify(sign_message(response_body, secret, now=response_body["server_time"]))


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
    except AuthError as exc:
        if str(exc) != "stale timestamp":
            return jsonify({"success": False, "error": str(exc)}), 403
        try:
            body = verify_message(
                envelope,
                secret,
                now=None,
                nonce_store=AGENT_POLL_NONCES,
                max_skew_seconds=None,
            )
            agent_version = str(body.get("agent_version") or "0.0.0")
            runtime = str(body.get("runtime") or "python").strip().lower()
            architecture = str(body.get("architecture") or "").strip().lower()
            update = update_manifest_for_agent(agent_version, runtime, architecture)
            if update is None:
                raise AuthError("stale timestamp")
            response_body = {"command": None, "update": update, "poll_after_seconds": 5}
            return jsonify(sign_message(response_body, secret, now=int(envelope["timestamp"])))
        except Exception as recovery_exc:
            return jsonify({"success": False, "error": str(recovery_exc)}), 403
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 403

    status = body.get("status") if isinstance(body.get("status"), dict) else {}
    agent_version = str(body.get("agent_version") or "0.0.0")
    runtime = str(body.get("runtime") or "python").strip().lower()
    architecture = str(body.get("architecture") or "").strip().lower()
    last_ip = str(request.remote_addr or "")
    record_agent_status(
        device_id,
        status,
        agent_version=agent_version,
        runtime=runtime,
        architecture=architecture,
        last_ip=last_ip,
    )
    profiles = update_device_profile_runtime(
        device_id,
        last_ip,
        agent_version,
        available_users=status.get("available_users") if "available_users" in status else None,
        runtime=runtime,
        architecture=architecture,
    )
    profile = profiles.get(device_id, {}) if isinstance(profiles.get(device_id), dict) else {}
    entry = discovered_pcs.setdefault(device_id, {})
    entry.update({
        "hostname": profile.get("hostname") or f"Device {device_id}",
        "platform": profile.get("platform"),
        "last_ip": last_ip,
        "agent_version": agent_version,
        "runtime": runtime,
        "architecture": architecture,
        "available_users": clean_user_list(profile.get("available_users", [])),
        "last_seen": datetime.now(),
        "status": "online",
    })
    complete_agent_commands(device_id, body.get("results") or [])
    ensure_desired_policy_command(device_id, status)
    command = next_agent_command(device_id)
    update = update_manifest_for_agent(agent_version, runtime, architecture)
    response_body = {
        "command": command,
        "update": update,
        "poll_after_seconds": 5,
        **trusted_time_body(None),
    }
    return jsonify(sign_message(response_body, secret, now=response_body["server_time"]))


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
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Kid PC Monitor</title>
    <link rel="icon" href="{{ url_for('static', filename='favicon.svg') }}">
    <link rel="stylesheet" href="{{ url_for('static', filename='panel.css') }}">
    <script>
        setTimeout(function() {
            location.reload();
        }, 30000);

        function copyInstallCommand(elementId, button) {
            const command = document.getElementById(elementId);
            command.select();
            command.setSelectionRange(0, command.value.length);
            const copy = navigator.clipboard
                ? navigator.clipboard.writeText(command.value)
                : Promise.reject();
            copy.catch(function() {
                document.execCommand('copy');
            }).finally(function() {
                const label = button.querySelector('span');
                if (!label) return;
                const original = label.textContent;
                label.textContent = 'Copied';
                setTimeout(function() { label.textContent = original; }, 1600);
            });
        }

        function selectInstallTab(name) {
            document.querySelectorAll('.tab-button').forEach(function(button) {
                const active = button.dataset.tab === name;
                button.classList.toggle('active', active);
                button.setAttribute('aria-selected', active ? 'true' : 'false');
            });
            document.querySelectorAll('.tab-panel').forEach(function(panel) {
                panel.hidden = panel.dataset.panel !== name;
            });
        }

        function openInstallPanel() {
            const panel = document.getElementById('install-disclosure');
            panel.open = true;
            panel.scrollIntoView({behavior: 'smooth', block: 'start'});
        }
    </script>
</head>
<body>
    <header class="topbar">
        <div class="topbar-inner">
            <a href="/" class="brand" aria-label="Kid PC Monitor home">
                <span class="brand-mark">
                    <svg class="icon icon-lg" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#shield"></use></svg>
                </span>
                <span>Kid PC Monitor</span>
            </a>
            <div class="topbar-actions">
                <button type="button" class="button" onclick="openInstallPanel()">
                    <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#plus"></use></svg>
                    <span>Add device</span>
                </button>
                <a href="/scan" class="button button-primary">
                    <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#refresh"></use></svg>
                    <span>Refresh</span>
                </a>
            </div>
        </div>
    </header>

    <main class="page">
        <section class="page-heading">
            <div>
                <h1>Devices</h1>
                <p>{{ pcs|length }} registered device{% if pcs|length != 1 %}s{% endif %}</p>
            </div>
            {% if last_scan %}
            <p>Last refreshed {{ last_scan.strftime('%H:%M') }}</p>
            {% endif %}
        </section>

        {% if pcs %}
        <section class="device-list" aria-label="Registered devices">
            {% for ip, info in pcs.items() %}
            <a class="device-row" href="/control/{{ ip }}">
                <div class="device-identity">
                    <span class="device-icon">
                        <svg class="icon icon-lg" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#monitor"></use></svg>
                    </span>
                    <div>
                        <h2 class="device-name">{{ info.hostname }}</h2>
                        <div class="device-meta">
                            {{ info.get('platform', 'Legacy device')|capitalize }}
                            {% if info.get('last_ip') %} · {{ info.last_ip }}{% endif %}
                        </div>
                        <div class="device-meta">{{ ip }}</div>
                        <div class="device-status-line">
                            {% if info.get('client_status') == 'Offline' %}
                            <span class="status-chip status-offline"><span class="status-dot"></span>Offline</span>
                            {% elif info.locked %}
                            <span class="status-chip status-locked"><svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#lock"></use></svg>Locked</span>
                            {% else %}
                            <span class="status-chip status-online"><span class="status-dot"></span>Online</span>
                            {% endif %}
                            {% if info.get('pending_sync') %}
                            <span class="status-chip status-pending">Pending sync</span>
                            {% endif %}
                        </div>
                    </div>
                </div>

                <div class="device-data">
                    <span class="data-label">Current user</span>
                    <span class="data-value">{{ info.get('current_user', 'No active user') }}</span>
                </div>
                <div class="device-data">
                    <span class="data-label">Monitored Users:</span>
                    <span class="data-value">
                        {% if info.get('monitored_users') %}{{ info.monitored_users|join(', ') }}{% else %}Not set{% endif %}
                    </span>
                </div>
                <div class="device-data device-agent">
                    <span class="data-label">Today / Agent</span>
                    <span class="data-value">{{ info.get('today_usage', '0m') }}{% if info.get('usage_as_of') %} as of {{ info.usage_as_of }}{% endif %}{% if info.get('agent_version') %} · {{ info.agent_version }}{% endif %}</span>
                </div>
                <svg class="icon device-chevron" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#chevron-right"></use></svg>
            </a>
            {% endfor %}
        </section>
        {% else %}
        <section class="device-list empty-state">
            <span class="device-icon">
                <svg class="icon icon-lg" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#monitor"></use></svg>
            </span>
            <h2>No devices connected</h2>
            <p>Add a Windows PC or Mac to begin.</p>
        </section>
        {% endif %}

        <details class="install-disclosure" id="install-disclosure">
            <summary>
                <span class="install-summary-title">
                    <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#plus"></use></svg>
                    Add a device
                </span>
                <svg class="icon install-chevron" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#chevron-down"></use></svg>
            </summary>
            <div class="install-content">
                <div class="tab-list" role="tablist" aria-label="Install platform">
                    <button type="button" class="tab-button active" data-tab="windows" role="tab" aria-selected="true" onclick="selectInstallTab('windows')">Windows</button>
                    <button type="button" class="tab-button" data-tab="macos" role="tab" aria-selected="false" onclick="selectInstallTab('macos')">macOS</button>
                </div>

                <div class="tab-panel" data-panel="windows">
                    <textarea id="child-install-command" class="command-box" readonly aria-label="Windows install command">{{ child_install_command }}</textarea>
                    <div class="command-actions">
                        <button type="button" class="button button-primary" onclick="copyInstallCommand('child-install-command', this)">
                            <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#copy"></use></svg>
                            <span>Copy command</span>
                        </button>
                    </div>
                </div>

                <div class="tab-panel" data-panel="macos" hidden>
                    <textarea id="mac-child-install-command" class="command-box" readonly aria-label="macOS install command">{{ mac_child_install_command }}</textarea>
                    <div class="command-actions">
                        <button type="button" class="button button-primary" onclick="copyInstallCommand('mac-child-install-command', this)">
                            <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#copy"></use></svg>
                            <span>Copy command</span>
                        </button>
                    </div>
                </div>
            </div>
        </details>

        {% if last_scan %}
        <div class="footer-meta">Last scan: {{ last_scan.strftime('%I:%M %p') }}</div>
        {% endif %}
    </main>
</body>
</html>
'''

CONTROL_TEMPLATE = '''
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{{ pc_info.hostname }} · Kid PC Monitor</title>
    <link rel="icon" href="{{ url_for('static', filename='favicon.svg') }}">
    <link rel="stylesheet" href="{{ url_for('static', filename='panel.css') }}">
</head>
<body>
    <header class="topbar">
        <div class="topbar-inner">
            <a href="/" class="brand" aria-label="Kid PC Monitor home">
                <span class="brand-mark">
                    <svg class="icon icon-lg" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#shield"></use></svg>
                </span>
                <span>Kid PC Monitor</span>
            </a>
            <a href="/" class="back-link">
                <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#arrow-left"></use></svg>
                <span class="back-label">Devices</span>
            </a>
        </div>
    </header>

    <main class="page">
        <section class="device-heading">
            <div>
                <div class="device-title-row">
                    <h1>{{ pc_info.hostname }}</h1>
                    {% if pc_info.get('client_status') == 'Offline' %}
                    <span class="status-chip status-offline"><span class="status-dot"></span>Offline</span>
                    {% elif pc_info.locked %}
                    <span class="status-chip status-locked"><svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#lock"></use></svg>Locked</span>
                    {% else %}
                    <span class="status-chip status-online"><span class="status-dot"></span>Online</span>
                    {% endif %}
                </div>
                <div class="device-submeta">
                    <span>{{ ip }}</span>
                    {% if pc_info.get('current_user') %}<span>Current user: {{ pc_info.current_user }}</span>{% endif %}
                    {% if pc_info.get('platform') %}<span>{{ pc_info.platform|capitalize }}</span>{% endif %}
                    {% if pc_info.get('agent_version') %}<span>Agent {{ pc_info.agent_version }}</span>{% endif %}
                    {% if pc_info.get('last_reported_at') %}<span>Last report: {{ pc_info.last_reported_at }}</span>{% endif %}
                </div>
            </div>
        </section>

        {% if pc_info.get('pending_sync') %}
        <div class="notice">
            <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#alert"></use></svg>
            <span>Pending policy sync. The child PC has not acknowledged the latest change yet.</span>
        </div>
        {% endif %}

        <section class="summary-grid" aria-label="Device status summary">
            <div class="summary-item">
                <span class="summary-label">Connection</span>
                <div class="summary-value"><strong>Client Status:</strong> {{ pc_info.get('client_status', 'Offline') }}</div>
            </div>
            <div class="summary-item">
                <span class="summary-label">Monitoring</span>
                <div class="summary-value">{{ pc_info.get('monitored_user_status', 'No monitored user active') }}</div>
            </div>
            <div class="summary-item">
                <span class="summary-label">Today usage{% if pc_info.get('usage_as_of') %} as of {{ pc_info.usage_as_of }}{% endif %}</span>
                <div class="summary-value">{{ pc_info.get('today_usage', '0m') }}</div>
            </div>
            <div class="summary-item">
                <span class="summary-label">Daily limit</span>
                <div class="summary-value">
                    {% if pc_info.get('usage_limit') is not none %}
                    {{ pc_info.usage_limit }} minutes per monitored user
                    {% else %}Not set{% endif %}
                </div>
            </div>
        </section>

        <div id="status-message" class="status-message" role="status" aria-live="polite"></div>

        <div class="content-grid">
            <div class="column-stack">
                <section class="panel">
                    <div class="panel-header">
                        <div>
                            <h2>Monitored users</h2>
                            <p><strong>Monitored Users:</strong> <span id="monitored-users-summary">{% if pc_info.get('monitored_users') %}{{ pc_info.monitored_users|join(', ') }}{% else %}Not set{% endif %}</span></p>
                        </div>
                        <svg class="icon icon-lg muted" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#users"></use></svg>
                    </div>

                    <div id="monitored-users-form">
                        <div class="checkbox-grid">
                {% for user in pc_info.get('monitored_user_candidates', []) %}
                            <label class="checkbox-option">
                                <input type="checkbox" name="monitored-user" value="{{ user }}" {% if user in pc_info.get('monitored_users', []) %}checked{% endif %}>
                                <span>{{ user }}</span>
                            </label>
                {% endfor %}
                        </div>
                {% if not pc_info.get('monitored_user_candidates') %}
                        <p class="muted">Waiting for the client to report local users.</p>
                {% endif %}
                        <div class="input-row">
                            <div class="field">
                                <label for="extra-monitored-users">Additional users</label>
                                <input type="text" id="extra-monitored-users" placeholder="Comma separated">
                            </div>
                            <button class="button button-primary" onclick="saveMonitoredUsers()">Save users</button>
                        </div>
                    </div>
                </section>

                {% if pc_info.get('account_usage_rows') %}
                <section class="panel">
                    <div class="panel-header">
                        <div>
                            <h2>Account Usage</h2>
                            <p>{% if pc_info.get('usage_as_of') %}Snapshot as of {{ pc_info.usage_as_of }}.{% else %}Today across reported Windows or macOS sessions.{% endif %}</p>
                        </div>
                        <svg class="icon icon-lg muted" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#clock"></use></svg>
                    </div>
                    <div class="usage-table-wrap">
                        <table class="usage-table">
                            <thead><tr><th>User</th><th>Status</th><th>Today</th><th>Remaining</th></tr></thead>
                            <tbody>
                                {% for row in pc_info.account_usage_rows %}
                                <tr><td>{{ row.username }}</td><td>{{ row.status }}</td><td>{{ row.today_usage }}</td><td>{{ row.time_remaining }}</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </section>
                {% endif %}

                <section class="panel">
                    <div class="panel-header">
                        <div>
                            <h2>Daily limit</h2>
                            <p><strong>Daily Limit Rule:</strong> {% if pc_info.get('usage_limit') is not none %}{{ pc_info.usage_limit }} minutes per monitored user ({{ (pc_info.usage_limit / 60)|round(1) }} hours){% else %}Not set{% endif %}</p>
                        </div>
                        {% if pc_info.get('usage_limit') is not none %}<button class="button button-small button-danger-quiet" onclick="clearLimit('usage')">Clear</button>{% endif %}
                    </div>
                    <div class="quick-options" aria-label="Quick daily limits">
                        <button class="quick-option" onclick="setQuickLimit(30)">30 min</button>
                        <button class="quick-option" onclick="setQuickLimit(60)">1 hour</button>
                        <button class="quick-option" onclick="setQuickLimit(120)">2 hours</button>
                        <button class="quick-option" onclick="setQuickLimit(180)">3 hours</button>
                    </div>
                    <div class="input-row">
                        <div class="field">
                            <label for="limit-minutes">Minutes per day</label>
                            <input type="number" id="limit-minutes" min="1" placeholder="Enter minutes">
                        </div>
                        <button class="button button-primary" onclick="setLimit()">Set limit</button>
                    </div>
                </section>

                <section class="panel">
                    <div class="panel-header">
                        <div>
                            <h2>Bedtime</h2>
                            <p><strong>Scheduled Locks:</strong> {% if pc_info.get('lock_times') %}{{ pc_info.lock_times|join(', ') }}{% else %}Not set{% endif %}</p>
                        </div>
                        {% if pc_info.get('lock_times') %}<button class="button button-small button-danger-quiet" onclick="clearLimit('locks')">Clear</button>{% endif %}
                    </div>
                    <div class="input-row">
                        <div class="field">
                            <label for="lock-time">Lock time</label>
                            <input type="time" id="lock-time" value="21:00">
                        </div>
                        <button class="button button-primary" onclick="setLockTime()">Add bedtime</button>
                    </div>
                    {% if pc_info.get('usage_limit') is not none or pc_info.get('lock_times') %}
                    <div class="section-actions" style="margin-top: 16px;">
                        <button class="button button-small button-danger-quiet" onclick="clearLimit('all')">
                            <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#trash"></use></svg>
                            Clear All Limits
                        </button>
                    </div>
                    {% endif %}
                </section>
            </div>

            <aside class="column-stack">
                <section class="panel">
                    <div class="panel-header">
                        <div>
                            <h2>Quick actions</h2>
                            <p>Immediate commands for this device.</p>
                        </div>
                        <svg class="icon icon-lg muted" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#lock"></use></svg>
                    </div>

                    {% if pc_info.locked %}
                    <div class="locked-banner">This computer is currently locked.</div>
                    <button class="button button-primary button-block" onclick="showUnlockOptions()">
                        <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#unlock"></use></svg>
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
                    <div class="action-divider"></div>
                    {% endif %}

                    {% if pc_info.get('temporary_unlock') %}
                    <div class="setting-row">
                        <div><div class="setting-name">Temporary Unlock</div><div class="field-help">{{ pc_info.temporary_unlock }}</div></div>
                        <button class="button button-small button-danger-quiet" onclick="performAction('cancel_temporary_unlock')">Cancel Temporary Unlock</button>
                    </div>
                    {% endif %}

                    <div class="action-stack">
                        <button class="button button-primary button-block" onclick="performAction('lock')">
                            <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#lock"></use></svg>
                            Lock now
                        </button>
                        <div class="field" style="margin-top: 6px;">
                            <label for="message-text">Send message</label>
                            <input type="text" id="message-text" placeholder="Message shown on the device">
                        </div>
                        <button class="button button-block" onclick="sendMessage()">
                            <svg class="icon" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#message"></use></svg>
                            Send message
                        </button>
                    </div>
                </section>

                <section class="panel panel-danger">
                    <div class="panel-header">
                        <div>
                            <h2 class="text-danger">Shutdown</h2>
                            <p>Power off this computer immediately.</p>
                        </div>
                        <svg class="icon icon-lg text-danger" aria-hidden="true"><use href="{{ url_for('static', filename='icons.svg') }}#power"></use></svg>
                    </div>
                    <button class="button button-danger button-block" onclick="confirmAndPerform('shutdown')">Shutdown computer</button>
                </section>
            </aside>
        </div>
    </main>
    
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
                    const summary = document.getElementById('monitored-users-summary');
                    if (summary) {
                        summary.textContent = users.length ? users.join(', ') : 'Not set';
                    }
                    if (extraInput) {
                        extraInput.value = '';
                    }
                    setTimeout(() => {
                        location.reload();
                    }, 11000);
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
