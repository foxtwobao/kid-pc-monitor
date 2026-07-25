function Get-KidPCMonitorShortUserName {
    param([string]$UserName)
    if (-not $UserName) {
        return ""
    }
    return ($UserName -split "\\")[-1].Trim()
}

function Invoke-KidPCMonitorNativeCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FailureMessage,

        [Parameter(Mandatory = $true)]
        [scriptblock]$Command
    )

    $global:LASTEXITCODE = 0
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$FailureMessage Exit code: $LASTEXITCODE"
    }
}

function Test-KidPCMonitorPython {
    param([string]$PythonPath)
    if (-not $PythonPath) {
        return $false
    }
    try {
        & $PythonPath -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" *> $null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

function Install-KidPCMonitorPython {
    param(
        [string]$InstallerUrl = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
    )

    $installerPath = Join-Path $env:TEMP "kid-pc-monitor-python-installer.exe"
    Write-Host "Python 3.10+ was not found. Installing Python 3.12..."
    Invoke-WebRequest -UseBasicParsing -Uri $InstallerUrl -OutFile $installerPath
    if (-not (Test-Path $installerPath)) {
        throw "Python installer was not downloaded to $installerPath."
    }
    $installer = Start-Process `
        -FilePath $installerPath `
        -ArgumentList "/quiet", "InstallAllUsers=1", "PrependPath=1", "Include_pip=1", "Include_test=0" `
        -Wait `
        -PassThru
    if ($installer.ExitCode -ne 0) {
        throw "Python installer failed. Exit code: $($installer.ExitCode)"
    }
}

function Get-KidPCMonitorPython {
    $candidates = @()
    $command = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($command) {
        $candidates += $command.Source
    }
    $candidates += @(
        "$env:ProgramFiles\Python312\python.exe",
        "$env:ProgramFiles\Python311\python.exe",
        "$env:ProgramFiles\Python310\python.exe",
        "${env:LocalAppData}\Programs\Python\Python312\python.exe",
        "${env:LocalAppData}\Programs\Python\Python311\python.exe",
        "${env:LocalAppData}\Programs\Python\Python310\python.exe"
    )

    foreach ($candidate in ($candidates | Where-Object { $_ } | Select-Object -Unique)) {
        if (Test-KidPCMonitorPython $candidate) {
            return $candidate
        }
    }

    Install-KidPCMonitorPython

    foreach ($candidate in ($candidates | Where-Object { $_ } | Select-Object -Unique)) {
        if (Test-KidPCMonitorPython $candidate) {
            return $candidate
        }
    }

    $refreshed = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($refreshed -and (Test-KidPCMonitorPython $refreshed.Source)) {
        return $refreshed.Source
    }

    throw "Python 3.10+ was installed, but python.exe could not be found. Open a new Administrator PowerShell and rerun the one-line command."
}

function Get-KidPCMonitorPythonw {
    param([string]$PythonPath)
    $pythonw = Join-Path (Split-Path -Parent $PythonPath) "pythonw.exe"
    if (Test-Path $pythonw) {
        return $pythonw
    }
    return $PythonPath
}

function Test-KidPCMonitorLocalAdmin {
    param([string]$UserName)
    $shortName = Get-KidPCMonitorShortUserName $UserName
    if (-not $shortName) {
        return $false
    }
    try {
        $adminGroup = Get-LocalGroup -ErrorAction Stop |
            Where-Object { $_.SID -eq "S-1-5-32-544" } |
            Select-Object -First 1
        if (-not $adminGroup) {
            return $false
        }
        $adminNames = Get-LocalGroupMember -Group $adminGroup.Name -ErrorAction Stop |
            ForEach-Object { Get-KidPCMonitorShortUserName $_.Name }
        return $adminNames -contains $shortName
    } catch {
        return $false
    }
}

function Get-KidPCMonitorSelectableUsers {
    $systemUsers = @("Administrator", "DefaultAccount", "Guest", "WDAGUtilityAccount")
    try {
        return @(Get-LocalUser |
            Where-Object { $_.Enabled -and $_.Name -notin $systemUsers } |
            Sort-Object -Property Name |
            ForEach-Object {
                [PSCustomObject]@{
                    Name = $_.Name
                    IsAdmin = Test-KidPCMonitorLocalAdmin $_.Name
                    LastLogon = $_.LastLogon
                }
            })
    } catch {
        return @()
    }
}

function Set-KidPCMonitorInitialPolicy {
    param([array]$Users)

    $policyPath = "C:\ProgramData\KidPCMonitor\policy.json"
    $adminUsers = @($Users | Where-Object { $_.IsAdmin } | ForEach-Object { $_.Name })
    if (Test-Path $policyPath) {
        $policy = Get-Content -Raw -Path $policyPath | ConvertFrom-Json
        if (-not ($policy.PSObject.Properties.Name -contains "policy_version")) {
            $policy | Add-Member -NotePropertyName "policy_version" -NotePropertyValue 0
        }
        if (-not ($policy.PSObject.Properties.Name -contains "updated_at")) {
            $policy | Add-Member -NotePropertyName "updated_at" -NotePropertyValue ""
        }
        if (-not ($policy.PSObject.Properties.Name -contains "monitored_users")) {
            $policy | Add-Member -NotePropertyName "monitored_users" -NotePropertyValue @()
        }
        if (-not ($policy.PSObject.Properties.Name -contains "monitor_all_users")) {
            $policy | Add-Member -NotePropertyName "monitor_all_users" -NotePropertyValue $false
        }
        if (-not ($policy.PSObject.Properties.Name -contains "warning_minutes")) {
            $policy | Add-Member -NotePropertyName "warning_minutes" -NotePropertyValue @(10)
        }
        $existingExemptUsers = @()
        if ($policy.PSObject.Properties.Name -contains "exempt_users") {
            $existingExemptUsers = @($policy.exempt_users)
            $policy.PSObject.Properties.Remove("exempt_users")
        }
        $exemptUsers = @(
            $existingExemptUsers + $adminUsers |
                Where-Object { $_ } |
                Select-Object -Unique
        )
        $exemptShortNames = @($exemptUsers | ForEach-Object { Get-KidPCMonitorShortUserName $_ })
        $monitoredUsers = @(
            $policy.monitored_users |
                Where-Object { $exemptShortNames -notcontains (Get-KidPCMonitorShortUserName $_) }
        )
        $policy.PSObject.Properties.Remove("monitored_users")
        $policy | Add-Member -NotePropertyName "monitored_users" -NotePropertyValue $monitoredUsers
        $policy | Add-Member -NotePropertyName "exempt_users" -NotePropertyValue $exemptUsers
        $policy.policy_version = [int]$policy.policy_version + 1
        $policy.updated_at = [DateTimeOffset]::Now.ToString("o")
    } else {
        $policy = [ordered]@{
            device_id = $env:COMPUTERNAME
            policy_version = 1
            daily_limit_minutes = $null
            bedtime_windows = @()
            monitored_users = @()
            monitor_all_users = $false
            exempt_users = @($adminUsers)
            warning_minutes = @(10)
            temporary_extensions = @{}
            parent_panel_allowed_ips = @()
            updated_at = [DateTimeOffset]::Now.ToString("o")
        }
    }
    $json = $policy | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText($policyPath, $json, [System.Text.UTF8Encoding]::new($false))
}

function Test-KidPCMonitorChildConnectivity {
    $service = Get-Service -Name "KidPCMonitorService" -ErrorAction SilentlyContinue
    if (-not $service) {
        throw "KidPCMonitorService was not installed."
    }
    if ($service.Status -ne "Running") {
        Start-Service -Name "KidPCMonitorService" -ErrorAction SilentlyContinue
        $service.WaitForStatus("Running", [TimeSpan]::FromSeconds(30))
        $service = Get-Service -Name "KidPCMonitorService"
    }
    if ($service.Status -ne "Running") {
        throw "KidPCMonitorService is not running after installation."
    }

    Write-Host "Child service is running and will poll the parent server for commands."
}

function Install-KidPCMonitorChild {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ParentUrl,

        [Parameter(Mandatory = $true)]
        [string]$PairingToken,

        [string]$RepoZipUrl = "https://github.com/foxtwobao/kid-pc-monitor/archive/refs/heads/main.zip"
    )

    $ErrorActionPreference = "Stop"

    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Please run this command from an Administrator PowerShell."
    }

    if ($ParentUrl -notmatch "^https?://") {
        $ParentUrl = "http://$ParentUrl"
    }
    $ParentUrl = $ParentUrl.TrimEnd("/")

    $python = Get-KidPCMonitorPython
    $pythonw = Get-KidPCMonitorPythonw $python

    $workDir = Join-Path $env:TEMP ("kid-pc-monitor-" + [Guid]::NewGuid().ToString("N"))
    $zipPath = Join-Path $workDir "kid-pc-monitor.zip"
    New-Item -ItemType Directory -Force -Path $workDir | Out-Null

    Write-Host "Downloading Kid PC Monitor..."
    Invoke-WebRequest -UseBasicParsing -Uri $RepoZipUrl -OutFile $zipPath
    Expand-Archive -Path $zipPath -DestinationPath $workDir -Force
    $repoDir = Get-ChildItem -Path $workDir -Directory | Select-Object -First 1
    if (-not $repoDir) {
        throw "Could not find extracted repository directory."
    }

    Write-Host "Installing Python dependencies..."
    Invoke-KidPCMonitorNativeCommand -FailureMessage "Python dependency installation failed." -Command {
        & $python -m pip install -r (Join-Path $repoDir.FullName "requirements.txt")
    }

    Write-Host "Installing child-side Windows service..."
    Invoke-KidPCMonitorNativeCommand -FailureMessage "Child service installer failed." -Command {
        & $python (Join-Path $repoDir.FullName "scripts\install_service.py") --parent-url $ParentUrl --uninstall-token $PairingToken --pythonw $pythonw
    }
    Test-KidPCMonitorChildConnectivity

    $localUsers = @(Get-KidPCMonitorSelectableUsers)
    $availableUsers = @($localUsers | Where-Object { -not $_.IsAdmin } | ForEach-Object { $_.Name })
    Set-KidPCMonitorInitialPolicy -Users $localUsers

    $secretPath = "C:\ProgramData\KidPCMonitor\agent.secret"
    $deviceIdPath = "C:\ProgramData\KidPCMonitor\device.id"
    $secret = (Get-Content $secretPath -Raw).Trim()
    $deviceId = (Get-Content $deviceIdPath -Raw).Trim()
    $childIp = $null
    $ipConfig = Get-NetIPConfiguration |
        Where-Object { $_.IPv4DefaultGateway -and $_.IPv4Address } |
        Select-Object -First 1
    if ($ipConfig) {
        $childIp = $ipConfig.IPv4Address.IPAddress
    }

    $body = @{
        token = $PairingToken
        device_id = $deviceId
        hostname = $env:COMPUTERNAME
        secret = $secret
        monitored_users = @()
        available_users = @($availableUsers)
        platform = "windows"
    }
    if ($childIp) {
        $body.ip = $childIp
    }

    Write-Host "Pairing with parent panel..."
    Invoke-RestMethod `
        -Method Post `
        -Uri ($ParentUrl + "/api/pair") `
        -ContentType "application/json" `
        -Body ($body | ConvertTo-Json -Depth 5) | Out-Null

    Write-Host ""
    Write-Host "Kid PC Monitor child service installed and paired."
    Write-Host "Service: KidPCMonitorService"
    Write-Host "Parent:  $ParentUrl"
    Write-Host "Monitoring users can now be configured from the parent panel."
}
