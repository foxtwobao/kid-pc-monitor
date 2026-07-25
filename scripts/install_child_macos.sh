#!/bin/bash
set -euo pipefail

PARENT_URL=""
PAIRING_TOKEN=""
CHILD_USER=""
REPO_ZIP_URL="https://github.com/foxtwobao/kid-pc-monitor/archive/refs/heads/main.zip"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --parent-url)
            PARENT_URL="$2"
            shift 2
            ;;
        --pairing-token)
            PAIRING_TOKEN="$2"
            shift 2
            ;;
        --child-user)
            CHILD_USER="$2"
            shift 2
            ;;
        --repo-zip-url)
            REPO_ZIP_URL="$2"
            shift 2
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "This installer can only run on macOS." >&2
    exit 1
fi
if [[ "$EUID" -ne 0 ]]; then
    echo "Run this installer with sudo." >&2
    exit 1
fi
if [[ -z "$PARENT_URL" || -z "$PAIRING_TOKEN" ]]; then
    echo "--parent-url and --pairing-token are required." >&2
    exit 2
fi
if [[ "$PARENT_URL" != http://* && "$PARENT_URL" != https://* ]]; then
    PARENT_URL="http://$PARENT_URL"
fi

PYTHON=""
for candidate in \
    "$(command -v python3 || true)" \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    if [[ -n "$candidate" && -x "$candidate" ]]; then
        PYTHON="$candidate"
        break
    fi
done
if [[ -z "$PYTHON" ]]; then
    echo "Python 3.10+ is required. Install Python from python.org or Homebrew first." >&2
    exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "Python 3.10+ is required." >&2
    exit 1
fi

WORK_DIR="$(mktemp -d /tmp/kid-pc-monitor.XXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT
ZIP_PATH="$WORK_DIR/kid-pc-monitor.zip"

echo "Downloading Kid PC Monitor..."
/usr/bin/curl -fsSL "$REPO_ZIP_URL" -o "$ZIP_PATH"
/usr/bin/ditto -x -k "$ZIP_PATH" "$WORK_DIR/repo"
REPO_DIR="$(find "$WORK_DIR/repo" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [[ -z "$REPO_DIR" ]]; then
    echo "Could not find the extracted repository." >&2
    exit 1
fi

ARGS=(
    --parent-url "$PARENT_URL"
    --pairing-token "$PAIRING_TOKEN"
    --python "$PYTHON"
)
if [[ -n "$CHILD_USER" ]]; then
    ARGS+=(--child-user "$CHILD_USER")
fi

"$PYTHON" "$REPO_DIR/scripts/install_macos_service.py" "${ARGS[@]}"
