def test_windows_service_imports_without_pywin32_on_linux():
    import src.windows_service as windows_service

    assert callable(windows_service.build_core)


def test_service_loop_continues_until_stop_event_is_set():
    import src.windows_service as windows_service

    class FakeEvent:
        def __init__(self, result):
            self.result = result

        def wait(self, _seconds):
            return self.result

    assert windows_service.should_continue(FakeEvent(False)) is True
    assert windows_service.should_continue(FakeEvent(True)) is False


def test_service_loop_sleeps_when_no_stop_event(monkeypatch):
    import src.windows_service as windows_service

    sleeps = []
    monkeypatch.setattr(windows_service.time, "sleep", sleeps.append)

    assert windows_service.should_continue(None, interval_seconds=2) is True
    assert sleeps == [2]


def test_build_core_uses_interactive_username_provider(monkeypatch, tmp_path):
    import src.windows_service as windows_service

    monkeypatch.setattr(windows_service, "POLICY_PATH", tmp_path / "policy.json")
    monkeypatch.setattr(windows_service, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(windows_service, "HELPER_COMMAND_PATH", tmp_path / "helper_commands.jsonl")
    monkeypatch.setattr(windows_service, "current_interactive_username", lambda: "kid")

    core = windows_service.build_core()

    assert core.username_provider() == "kid"
    assert core.require_trusted_time is True
    assert core.monotonic_provider is windows_service.continuous_uptime


def test_build_core_can_use_session_activity_tracker(monkeypatch, tmp_path):
    import src.windows_service as windows_service

    class FakeTracker:
        def current_username(self):
            return "DESKTOP\\Phil"

    monkeypatch.setattr(windows_service, "POLICY_PATH", tmp_path / "policy.json")
    monkeypatch.setattr(windows_service, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(windows_service, "HELPER_COMMAND_PATH", tmp_path / "helper_commands.jsonl")

    core = windows_service.build_core(session_tracker=FakeTracker())

    assert core.username_provider() == "DESKTOP\\Phil"


def test_extract_session_change_session_id_accepts_pywin32_tuple():
    import src.windows_service as windows_service

    assert windows_service.extract_session_change_session_id((3,)) == 3
    assert windows_service.extract_session_change_session_id(4) == 4
    assert windows_service.extract_session_change_session_id(None) is None


def test_service_startup_refreshes_recovery_configuration(monkeypatch):
    import src.windows_service as windows_service

    calls = []
    monkeypatch.setattr(windows_service, "configure_service_recovery", lambda: calls.append("configured"))

    assert windows_service.ensure_service_configuration() is True
    assert calls == ["configured"]


def test_service_configuration_failure_is_logged_without_stopping_agent(monkeypatch):
    import src.windows_service as windows_service

    events = []
    monkeypatch.setattr(
        windows_service,
        "configure_service_recovery",
        lambda: (_ for _ in ()).throw(RuntimeError("denied")),
    )
    monkeypatch.setattr(
        windows_service,
        "append_event",
        lambda path, event_type, data: events.append((path, event_type, data)),
    )

    assert windows_service.ensure_service_configuration() is False
    assert events[0][1:] == ("service.configure_failed", {"error": "denied"})
