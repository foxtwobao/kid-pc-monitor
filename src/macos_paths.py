from pathlib import Path


AGENT_LABEL = "com.kidpcmonitor.agent"
HELPER_LABEL = "com.kidpcmonitor.helper"
PROGRAM_DIR = Path("/Library/Application Support/KidPCMonitor")
DATA_DIR = PROGRAM_DIR / "data"
POLICY_PATH = DATA_DIR / "policy.json"
STATE_PATH = DATA_DIR / "state.json"
SECRET_PATH = DATA_DIR / "agent.secret"
DEVICE_ID_PATH = DATA_DIR / "device.id"
SERVER_URL_PATH = DATA_DIR / "server.url"
COMMAND_RESULTS_PATH = DATA_DIR / "command_results.json"
HELPER_COMMAND_PATH = DATA_DIR / "helper_commands.jsonl"
EVENT_LOG_PATH = DATA_DIR / "events.jsonl"
UNINSTALL_HASH_PATH = DATA_DIR / "uninstall.sha256"
DAEMON_PLIST_PATH = Path("/Library/LaunchDaemons") / f"{AGENT_LABEL}.plist"
HELPER_PLIST_PATH = Path("/Library/LaunchAgents") / f"{HELPER_LABEL}.plist"
