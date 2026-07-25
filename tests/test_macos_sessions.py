import plistlib

from src import macos_sessions


def test_screen_locked_from_ioreg_plist_reads_locked_flag():
    payload = plistlib.dumps([{"CGSSessionScreenIsLocked": True}])

    assert macos_sessions.screen_locked_from_ioreg_plist(payload) is True


def test_screen_locked_from_ioreg_plist_defaults_to_unlocked():
    payload = plistlib.dumps([{"IOConsoleUsers": []}])

    assert macos_sessions.screen_locked_from_ioreg_plist(payload) is False


def test_current_console_username_filters_loginwindow():
    assert macos_sessions.normalize_console_username("loginwindow\n") == ""
    assert macos_sessions.normalize_console_username("root\n") == ""
    assert macos_sessions.normalize_console_username("kid\n") == "kid"


def test_current_interactive_username_hides_locked_session(monkeypatch):
    monkeypatch.setattr(macos_sessions, "current_console_username", lambda: "kid")
    monkeypatch.setattr(macos_sessions, "is_screen_locked", lambda: True)

    assert macos_sessions.current_interactive_username() == ""


def test_lock_active_session_runs_cgsession_for_matching_user(monkeypatch):
    calls = []
    monkeypatch.setattr(macos_sessions, "current_console_username", lambda: "kid")
    monkeypatch.setattr(macos_sessions, "uid_for_username", lambda _username: 502)
    monkeypatch.setattr(macos_sessions.subprocess, "run", lambda command, **kwargs: calls.append(command))

    macos_sessions.lock_active_session(["kid"])

    assert calls == [[
        "/bin/launchctl",
        "asuser",
        "502",
        "/usr/bin/sudo",
        "-u",
        "kid",
        "--",
        macos_sessions.CGSESSION_PATH,
        "-suspend",
    ]]


def test_lock_active_session_ignores_unmatched_user(monkeypatch):
    calls = []
    monkeypatch.setattr(macos_sessions, "current_console_username", lambda: "parent")
    monkeypatch.setattr(macos_sessions.subprocess, "run", lambda command, **kwargs: calls.append(command))

    macos_sessions.lock_active_session(["kid"])

    assert calls == []


def test_shutdown_converts_seconds_to_rounded_up_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(macos_sessions.subprocess, "run", lambda command, **kwargs: calls.append(command))

    macos_sessions.schedule_shutdown(61)

    assert calls == [["/sbin/shutdown", "-h", "+2"]]
