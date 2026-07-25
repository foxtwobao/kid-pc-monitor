#!/bin/bash
set -euo pipefail

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "This build must run on macOS with Xcode installed." >&2
    exit 1
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
rm -rf .build/macos-universal dist
swift test
swift build -c release --arch arm64 --arch x86_64 --scratch-path .build/macos-universal

BINARY="$(find .build/macos-universal -type f -path '*/release/kidpc-monitor' | head -n 1)"
if [[ -z "$BINARY" ]]; then
    echo "Could not find the release executable." >&2
    exit 1
fi
/usr/bin/lipo "$BINARY" -verify_arch arm64 x86_64
/bin/mkdir -p dist

for arch in arm64 x86_64; do
    asset="dist/kidpc-monitor-macos-$arch"
    /usr/bin/lipo "$BINARY" -thin "$arch" -output "$asset"
    /usr/bin/codesign --force --sign - "$asset"
    /usr/bin/shasum -a 256 "$asset" > "$asset.sha256"
done

ls -lh dist/kidpc-monitor-macos-*
