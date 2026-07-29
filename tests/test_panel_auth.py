from src.web_panel import app, public_base_url


def test_panel_password_protects_human_pages(monkeypatch):
    monkeypatch.setenv("KID_PC_PANEL_PASSWORD", "panel-secret")

    unauthorized = app.test_client().get("/")
    authorized = app.test_client().get("/", headers={
        "Authorization": "Basic YWRtaW46cGFuZWwtc2VjcmV0",
    })

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200


def test_agent_routes_do_not_require_panel_basic_auth(monkeypatch):
    monkeypatch.setenv("KID_PC_PANEL_PASSWORD", "panel-secret")

    response = app.test_client().post("/api/agent/poll", json={})

    assert response.status_code == 403


def test_panel_password_can_be_loaded_from_file(tmp_path, monkeypatch):
    password_file = tmp_path / "panel.password"
    password_file.write_text("file-secret\n", encoding="utf-8")
    monkeypatch.delenv("KID_PC_PANEL_PASSWORD", raising=False)
    monkeypatch.setenv("KID_PC_PANEL_PASSWORD_FILE", str(password_file))

    unauthorized = app.test_client().get("/")
    authorized = app.test_client().get("/", headers={
        "Authorization": "Basic YWRtaW46ZmlsZS1zZWNyZXQ=",
    })

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200


def test_healthcheck_does_not_require_panel_auth(monkeypatch):
    monkeypatch.setenv("KID_PC_PANEL_PASSWORD", "panel-secret")
    monkeypatch.setenv("KID_PC_TIMEZONE", "Asia/Shanghai")

    response = app.test_client().get("/healthz")

    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"
    assert response.get_json()["timezone"] == "Asia/Shanghai"


def test_public_base_url_uses_configured_external_url(monkeypatch):
    monkeypatch.setenv("KID_PC_PUBLIC_URL", "https://parent.example.com/")

    assert public_base_url("http://internal:5000/") == "https://parent.example.com"
