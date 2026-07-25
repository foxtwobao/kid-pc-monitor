from pathlib import Path


def test_docker_image_runs_as_non_root_single_worker_server():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    gunicorn_config = Path("gunicorn.conf.py").read_text(encoding="utf-8")

    assert "USER kidpc" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert 'CMD ["gunicorn"' in dockerfile
    assert "workers = 1" in gunicorn_config
    assert 'accesslog = "-"' in gunicorn_config


def test_compose_persists_server_state_and_exposes_panel():
    compose = Path("compose.yaml").read_text(encoding="utf-8")

    assert "kid-pc-monitor-data:/data" in compose
    assert '${KID_PC_BIND_ADDRESS:-0.0.0.0}:${KID_PC_HOST_PORT:-5000}:5000' in compose
    assert "KID_PC_DATA_DIR: /data" in compose
    assert "restart: unless-stopped" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "- ALL" in compose


def test_container_entrypoint_generates_persistent_credentials():
    entrypoint = Path("docker-entrypoint.sh").read_text(encoding="utf-8")

    assert "pairing.token" in entrypoint
    assert "panel.password" in entrypoint
    assert "secrets.token_urlsafe" in entrypoint
    assert 'chmod 600 "$PAIRING_TOKEN_FILE" "$PANEL_PASSWORD_FILE"' in entrypoint
