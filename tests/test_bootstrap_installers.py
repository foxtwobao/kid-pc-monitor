from pathlib import Path


def test_parent_bootstrap_prints_child_one_liner():
    script = Path("scripts/install_parent.sh").read_text(encoding="utf-8")

    assert "raw.githubusercontent.com/foxtwobao/kidone" in script
    assert "Install-KidPCMonitorChild" in script
    assert "install_child_macos.sh" in script
    assert "MAC_CHILD_COMMAND" in script
    assert "PAIRING_TOKEN" in script
    assert "-m src.web_panel" in script
    assert 'export KID_PC_PANEL_PORT="$PANEL_PORT"' in script
    assert 'export KID_PC_PUBLIC_URL="$PUBLIC_URL"' in script
    assert 'PUBLIC_URL="${KID_PC_PUBLIC_URL:-http://${PARENT_IP}:${PANEL_PORT}}"' in script
    assert "KID_PC_AGENT_COMMANDS_FILE" in script
    assert "KID_PC_AGENT_STATUSES_FILE" in script
    assert "KID_PC_PANEL_PASSWORD" in script
    assert "panel.password" in script
    assert "stop_existing_parent_panel" in script
    assert "lsof -tiTCP" in script
    assert "Stopping existing Kid PC Monitor parent panel" in script
    assert "Port ${PANEL_PORT} is already in use" in script
    assert "install_systemd_user_service" in script
    assert "systemctl --user enable --now" in script
    assert "nohup" in script
    assert "web_panel.log" in script
    assert "Background service:" in script
    assert "Keep this terminal open" not in script
    assert script.rstrip().endswith("EOF")


def test_child_bootstrap_installs_service_and_pairs_with_parent():
    script = Path("scripts/install_child.ps1").read_text(encoding="utf-8")

    assert "function Install-KidPCMonitorChild" in script
    assert "function Invoke-KidPCMonitorNativeCommand" in script
    assert "$global:LASTEXITCODE = 0" in script
    assert "$LASTEXITCODE" in script
    assert "function Test-KidPCMonitorPython" in script
    assert "function Install-KidPCMonitorPython" in script
    assert "python-3.12.10-amd64.exe" in script
    assert "InstallAllUsers=1" in script
    assert "PrependPath=1" in script
    assert "Include_pip=1" in script
    assert "Start-Process" in script
    assert ".ExitCode" in script
    assert "Get-KidPCMonitorPython" in script
    assert "function Get-KidPCMonitorPythonw" in script
    assert "--pythonw" in script
    assert "Get-KidPCMonitorSelectableUsers" in script
    assert "available_users" in script
    assert "$exemptShortNames -notcontains" in script
    assert "Read-Host" not in script
    assert "Select the Windows user to monitor" not in script
    assert "scripts\\install_service.py" in script
    assert "Child service installer failed" in script
    assert "agent.secret" in script
    assert "policy.json" in script
    assert "monitored_users" in script
    assert "Monitoring users can now be configured from the parent panel" in script
    assert "device.id" in script
    assert "--parent-url" in script
    assert "function Test-KidPCMonitorChildConnectivity" in script
    assert "will poll the parent server for commands" in script
    assert "Get-NetFirewallRule" not in script
    assert "LocalPort 9999" not in script
    assert "/api/pair" in script
    assert "Invoke-RestMethod" in script


def test_macos_child_bootstrap_installs_and_pairs():
    script = Path("scripts/install_child_macos.sh").read_text(encoding="utf-8")

    assert "--parent-url" in script
    assert "--pairing-token" in script
    assert "install_macos_service.py" in script
    assert "python3" in script
    assert "/opt/homebrew/bin/python3" in script
    assert "sudo" in script
