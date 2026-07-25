# macOS Swift Client

The native macOS child client replaces the Python runtime with one small Swift
executable. Windows and the parent web panel continue to use the existing
Python implementation.

## Runtime layout

The same executable runs in two launchd contexts:

```text
/Library/Application Support/KidPCMonitor/kidpc-monitor agent
/Library/Application Support/KidPCMonitor/kidpc-monitor helper
```

The root LaunchDaemon polls the parent, evaluates policy, records usage, and
requests locks or shutdowns. The per-user LaunchAgent displays notifications
and consumes the root-owned JSONL helper command file.

Existing policy, state, device ID, secret, and uninstall-token hash files stay
under `/Library/Application Support/KidPCMonitor/data`. Reinstalling the Swift
client therefore preserves device identity and policy when migrating from the
Python macOS client.

## Build

Run on a Mac with Xcode installed:

```bash
scripts/build_macos_swift.sh
```

The script runs Swift tests, builds a universal release executable, then emits
separate checked and ad-hoc-signed assets:

```text
dist/kidpc-monitor-macos-arm64
dist/kidpc-monitor-macos-arm64.sha256
dist/kidpc-monitor-macos-x86_64
dist/kidpc-monitor-macos-x86_64.sha256
```

Pushing a `swift-v*` tag publishes the same files as GitHub release assets.
The child installer selects only the current Mac architecture.

## Install

The parent panel generates the command, or it can be run directly:

```bash
curl -fsSL https://raw.githubusercontent.com/foxtwobao/kid-pc-monitor/main/scripts/install_child_macos_swift.sh \
  | sudo /bin/bash -s -- \
      --parent-url 'https://parent.example.com' \
      --pairing-token '<token>'
```

No Python, Homebrew, or Xcode installation is required on the child Mac.

## Verification still required on a real Mac

The cross-platform core is tested in a Swift Linux container and the release
workflow builds on macOS. The following integration points must still be
checked on supported Intel and Apple Silicon Macs before production rollout:

- launchd bootstrap at boot and user login
- locked-screen usage accounting
- notification permission behavior
- immediate and repeated `CGSession` locks
- shutdown scheduling
- upgrade from an existing Python macOS installation
- uninstall-token validation and complete service removal
