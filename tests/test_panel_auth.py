from src.web_panel import app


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
