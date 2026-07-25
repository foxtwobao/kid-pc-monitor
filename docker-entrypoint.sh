#!/bin/sh
set -eu

DATA_DIR="${KID_PC_DATA_DIR:-/data}"
PAIRING_TOKEN_FILE="${KID_PC_PAIRING_TOKEN_FILE:-$DATA_DIR/pairing.token}"
PANEL_PASSWORD_FILE="${KID_PC_PANEL_PASSWORD_FILE:-$DATA_DIR/panel.password}"

export KID_PC_DATA_DIR="$DATA_DIR"
export KID_PC_PAIRING_TOKEN_FILE="$PAIRING_TOKEN_FILE"
export KID_PC_PANEL_PASSWORD_FILE="$PANEL_PASSWORD_FILE"

umask 077
mkdir -p "$DATA_DIR"

if [ ! -s "$PAIRING_TOKEN_FILE" ]; then
    python -c 'import secrets; print(secrets.token_urlsafe(24))' >"$PAIRING_TOKEN_FILE"
    echo "Generated pairing token: $PAIRING_TOKEN_FILE"
fi

if [ ! -s "$PANEL_PASSWORD_FILE" ]; then
    python -c 'import secrets; print(secrets.token_urlsafe(18))' >"$PANEL_PASSWORD_FILE"
    echo "Generated panel password: $PANEL_PASSWORD_FILE"
fi

chmod 600 "$PAIRING_TOKEN_FILE" "$PANEL_PASSWORD_FILE"
exec "$@"

