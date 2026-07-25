#!/bin/bash
set -euo pipefail

PARENT_URL=""
PAIRING_TOKEN=""
BINARY_URL=""
CHECKSUM_URL=""
RELEASE_BASE="${KID_PC_SWIFT_RELEASE_BASE:-https://github.com/foxtwobao/kid-pc-monitor/releases/latest/download}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --parent-url) PARENT_URL="$2"; shift 2 ;;
        --pairing-token) PAIRING_TOKEN="$2"; shift 2 ;;
        --binary-url) BINARY_URL="$2"; shift 2 ;;
        --checksum-url) CHECKSUM_URL="$2"; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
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

case "$(uname -m)" in
    arm64) ARCH="arm64" ;;
    x86_64) ARCH="x86_64" ;;
    *) echo "Unsupported Mac architecture: $(uname -m)" >&2; exit 1 ;;
esac

ASSET="kidpc-monitor-macos-${ARCH}"
BINARY_URL="${BINARY_URL:-${RELEASE_BASE}/${ASSET}}"
CHECKSUM_URL="${CHECKSUM_URL:-${BINARY_URL}.sha256}"
WORK_DIR="$(mktemp -d /tmp/kid-pc-monitor-swift.XXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT

echo "Downloading the lightweight macOS client..."
/usr/bin/curl -fsSL "$BINARY_URL" -o "$WORK_DIR/$ASSET"
/usr/bin/curl -fsSL "$CHECKSUM_URL" -o "$WORK_DIR/$ASSET.sha256"
EXPECTED="$(/usr/bin/awk '{print $1}' "$WORK_DIR/$ASSET.sha256")"
ACTUAL="$(/usr/bin/shasum -a 256 "$WORK_DIR/$ASSET" | /usr/bin/awk '{print $1}')"
if [[ -z "$EXPECTED" || "$EXPECTED" != "$ACTUAL" ]]; then
    echo "Client checksum verification failed." >&2
    exit 1
fi

INSTALL_DIR="/Library/Application Support/KidPCMonitor"
/bin/mkdir -p "$INSTALL_DIR/data"
/usr/bin/install -o root -g wheel -m 0755 "$WORK_DIR/$ASSET" "$INSTALL_DIR/kidpc-monitor"
"$INSTALL_DIR/kidpc-monitor" install --parent-url "$PARENT_URL" --pairing-token "$PAIRING_TOKEN"
