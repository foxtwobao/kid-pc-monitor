#!/bin/bash
set -euo pipefail

TOKEN=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --token) TOKEN="$2"; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
if [[ "$(uname -s)" != "Darwin" || "$EUID" -ne 0 ]]; then
    echo "Run this uninstaller with sudo on macOS." >&2
    exit 1
fi
if [[ -z "$TOKEN" ]]; then
    echo "--token is required." >&2
    exit 2
fi

EXECUTABLE="/Library/Application Support/KidPCMonitor/kidpc-monitor"
if [[ ! -x "$EXECUTABLE" ]]; then
    echo "The Swift client is not installed." >&2
    exit 1
fi
"$EXECUTABLE" uninstall --token "$TOKEN"
