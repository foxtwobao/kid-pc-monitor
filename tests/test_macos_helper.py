from src import macos_helper


def test_macos_helper_targets_short_username(monkeypatch):
    shown = []
    monkeypatch.setattr(macos_helper.getpass, "getuser", lambda: "kid")
    monkeypatch.setattr(macos_helper, "show_message", lambda text: shown.append(text))

    macos_helper.handle_message({"type": "message", "text": "Dinner", "users": ["MAC\\kid"]})

    assert shown == ["Dinner"]


def test_macos_helper_ignores_other_user(monkeypatch):
    shown = []
    monkeypatch.setattr(macos_helper.getpass, "getuser", lambda: "parent")
    monkeypatch.setattr(macos_helper, "show_message", lambda text: shown.append(text))

    macos_helper.handle_message({"type": "message", "text": "Dinner", "users": ["kid"]})

    assert shown == []


def test_macos_helper_formats_warning():
    assert macos_helper.warning_text(1) == "Computer will lock in 1 minute."
    assert macos_helper.warning_text(5) == "Computer will lock in 5 minutes."
