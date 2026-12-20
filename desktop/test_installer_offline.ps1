# Run ONLY on a disposable GitHub-hosted Windows runner. No mall login or writes.
param([switch]$RestoreNetwork)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_OS -ne 'Windows' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'This firewall-based test is restricted to disposable GitHub-hosted Windows runners'
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$logs = Join-Path $repo 'artifacts\windows-acceptance'
New-Item -ItemType Directory -Force $logs | Out-Null
$networkState = Join-Path $logs 'network-state.json'
function Restore-CINetwork {
    if (!(Test-Path $networkState)) { return }
    $saved = Get-Content $networkState -Raw | ConvertFrom-Json
    # Restore defaults first so diagnostics can still upload if a rule fails.
    foreach ($profile in $saved.profiles) {
        Set-NetFirewallProfile -Name $profile.name -DefaultOutboundAction $profile.outbound
    }
    foreach ($name in $saved.allowed_rules) {
        Enable-NetFirewallRule -Name $name | Out-Null
    }
    Get-NetFirewallRule -Group $saved.group -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Write-Host 'Restored original runner network policy'
}
if ($RestoreNetwork) { Restore-CINetwork; exit 0 }

$manifest = Get-Content (Join-Path $repo 'dist\installer\installer-manifest.json') | ConvertFrom-Json
$installer = Join-Path $repo ('dist\installer\' + $manifest.file_name)
if ((Get-Item $installer).Length -ne $manifest.size_bytes -or $manifest.size_bytes -gt 536870912) { throw 'Installer size mismatch' }
if ((Get-FileHash $installer -Algorithm SHA256).Hash.ToLower() -ne $manifest.sha256) { throw 'Installer hash mismatch' }
$python = (Get-Command python).Source
$installDir = Join-Path $env:RUNNER_TEMP ('CreatorHub-' + [Guid]::NewGuid().ToString('N'))
$userHome = Join-Path $env:LOCALAPPDATA 'CreatorHub\user-data'
New-Item -ItemType Directory -Force $userHome | Out-Null
$sentinel = Join-Path $userHome 'offline-acceptance-sentinel.txt'
$sentinelValue = [Guid]::NewGuid().ToString('N')
Set-Content $sentinel $sentinelValue -Encoding ascii
$wvKey = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
$hadWebView = (Test-Path "HKCU:\$wvKey") -or (Test-Path 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}')
$group = 'CreatorHub-offline-' + [Guid]::NewGuid().ToString('N')
$result = @{ passed = $false; webview2_preinstalled = $hadWebView; bundled_webview2_verified = $false; clean_windows_without_developer_tools = $false; real_mall_login = $false; real_device_activation = $false; real_purchase = $false; installer_sha256 = $manifest.sha256; source_commit = $manifest.source_commit; test_harness_commit = $env:GITHUB_SHA }
function Write-Stage([string]$Stage) {
    $result.stage = $Stage
    $line = "$(Get-Date -Format o) $Stage"
    Write-Host $line
    Add-Content (Join-Path $logs 'stages.log') $line
    $result | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $logs 'acceptance.json') -Encoding utf8
}
function Test-ExternalTCP {
    $probe = [System.Net.Sockets.TcpClient]::new()
    try {
        $task = $probe.ConnectAsync('1.1.1.1', 443)
        try { $null = $task.Wait(5000) } catch {}
        return $probe.Connected
    } finally { $probe.Dispose() }
}
function Assert-OfflinePolicy {
    if (@(Get-NetFirewallProfile | Where-Object { !$_.Enabled -or $_.DefaultOutboundAction -ne 'Block' }).Count) {
        throw 'Default outbound blocking is not active on every firewall profile'
    }
    if (@(Get-NetFirewallRule -Direction Outbound -Action Allow -Enabled True | Where-Object Group -ne $group).Count) {
        throw 'An unexpected outbound allow rule would invalidate offline acceptance'
    }
    if (Test-ExternalTCP) { throw 'Outbound isolation did not take effect' }
}
function Run-Setup([string]$Exe, [string[]]$Arguments) {
    $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -PassThru
    if (-not $p.WaitForExit(600000)) { Stop-Process -Id $p.Id -Force; throw 'Installer timeout after 10 minutes' }
    if ($p.ExitCode -ne 0) { throw "Installer returned $($p.ExitCode)" }
}
try {
    Write-Stage 'Preparing application network isolation'
    if (!(Test-ExternalTCP)) { throw 'External TCP baseline failed before network isolation' }
    $profiles = @(Get-NetFirewallProfile)
    if (@($profiles | Where-Object { !$_.Enabled }).Count) { throw 'Windows Firewall must be enabled' }
    $allowed = @(Get-NetFirewallRule -Direction Outbound -Action Allow -Enabled True)
    $control = @(Get-Process -Name 'Runner.Listener','Runner.Worker' -ErrorAction Stop | Select-Object -ExpandProperty Path -Unique)
    if ($control.Count -ne 2) { throw 'Expected the two GitHub runner control processes' }
    @{ group = $group; profiles = @($profiles | ForEach-Object { @{ name = $_.Name; outbound = $_.DefaultOutboundAction.ToString() } }); allowed_rules = @($allowed.Name) } |
        ConvertTo-Json -Depth 5 | Set-Content $networkState -Encoding utf8
    # Default-deny applies to every child executable, including Inno's temp
    # process. Only the CI control executables and system DNS retain external
    # connectivity. A global explicit block also kills runner heartbeats/logs.
    foreach ($path in $control) {
        New-NetFirewallRule -DisplayName "$group-control" -Group $group -Direction Outbound -Action Allow -Profile Any -Program $path -Protocol TCP -RemotePort 443 | Out-Null
    }
    foreach ($protocol in 'TCP','UDP') {
        New-NetFirewallRule -DisplayName "$group-dns-$protocol" -Group $group -Direction Outbound -Action Allow -Profile Any -Program "$env:SystemRoot\System32\svchost.exe" -Service Dnscache -Protocol $protocol -RemotePort 53 | Out-Null
    }
    # NetSecurity rejects an explicit IPv6 loopback address. The installed
    # service and smoke harness use IPv4 loopback; external IPv6 stays denied.
    New-NetFirewallRule -DisplayName "$group-loopback" -Group $group -Direction Outbound -Action Allow -Profile Any -RemoteAddress '127.0.0.0/8' | Out-Null
    $allowed | Disable-NetFirewallRule | Out-Null
    Set-NetFirewallProfile -Name Domain,Private,Public -DefaultOutboundAction Block
    Assert-OfflinePolicy
    $result.outbound_blocked = $true
    $result.isolation_scope = 'installer_and_application_with_ci_control_and_system_dns_exemptions'
    $env:CREATORHUB_INSTALLED_ACCEPTANCE = '1'
    foreach ($attempt in 1,2) {
        Write-Stage "Install attempt $attempt"
        Run-Setup $installer @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-',"/DIR=`"$installDir`"", "/LOG=`"$logs\install-$attempt.log`"")
        Assert-OfflinePolicy
        Write-Stage "Installed native smoke attempt $attempt"
        & $python (Join-Path $PSScriptRoot 'smoke_windows.py') (Join-Path $installDir 'CreatorHub.exe') *> (Join-Path $logs "smoke-$attempt.log")
        if ($LASTEXITCODE -ne 0) { throw "Installed smoke test $attempt failed" }
        if ((Get-Content $sentinel).Trim() -ne $sentinelValue) { throw 'User data changed on install/reinstall' }
        Assert-OfflinePolicy
    }
    $result.install_launch_reinstall = $true
    # Each smoke checks the actual bundled WebView2 browser process path.
    $result.bundled_webview2_verified = $true
    Write-Stage 'Uninstall and preserve user data'
    Run-Setup (Join-Path $installDir 'unins000.exe') @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$logs\uninstall.log`"")
    if (Test-Path (Join-Path $installDir 'CreatorHub.exe')) { throw 'Uninstall left executable' }
    if ((Get-Content $sentinel).Trim() -ne $sentinelValue) { throw 'Uninstall removed user data' }
    $result.uninstall_preserves_data = $true
    $result.passed = $true
    Write-Stage 'Passed'
} catch {
    $result.error = $_.Exception.Message
    Write-Stage 'Failed'
    throw
} finally {
    try { Restore-CINetwork } finally {
        Remove-Item Env:CREATORHUB_INSTALLED_ACCEPTANCE -ErrorAction SilentlyContinue
        $result | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $logs 'acceptance.json') -Encoding utf8
        Copy-Item (Join-Path $logs 'acceptance.json') (Join-Path $repo 'dist\installer\acceptance.json')
        Remove-Item $sentinel -ErrorAction SilentlyContinue
    }
}
