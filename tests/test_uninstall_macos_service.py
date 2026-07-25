import hashlib

from scripts import uninstall_macos_service


def test_macos_uninstall_token_matches_hash(tmp_path, monkeypatch):
    token_file = tmp_path / "uninstall.sha256"
    token_file.write_text(hashlib.sha256(b"pair-me").hexdigest(), encoding="utf-8")
    monkeypatch.setattr(uninstall_macos_service, "UNINSTALL_HASH_PATH", token_file)

    assert uninstall_macos_service.token_matches("pair-me") is True
    assert uninstall_macos_service.token_matches("wrong") is False
