# Run ONLY on a disposable GitHub-hosted Windows runner. No mall login or writes.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'This firewall-based test is restricted to disposable Windows Actions runners'
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$logs = Join-Path $repo 'artifacts\windows-acceptance'
New-Item -ItemType Directory -Force $logs | Out-Null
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
$rule = 'CreatorHub-offline-' + [Guid]::NewGuid().ToString('N')
$result = @{ passed = $false; webview2_preinstalled = $hadWebView; bundled_webview2_verified = $false; clean_windows_without_developer_tools = $false; real_mall_login = $false; real_device_activation = $false; real_purchase = $false; installer_sha256 = $manifest.sha256 }
function Run-Setup([string]$Exe, [string[]]$Arguments) {
    $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -PassThru
    if (-not $p.WaitForExit(600000)) { Stop-Process -Id $p.Id -Force; throw 'Installer timeout' }
    if ($p.ExitCode -ne 0) { throw "Installer returned $($p.ExitCode)" }
}
try {
    # Block every external address for the test interval; keep loopback alive.
    New-NetFirewallRule -DisplayName $rule -Direction Outbound -Action Block -Profile Any -RemoteAddress @('0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255','::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff') | Out-Null
    $probe = [System.Net.Sockets.TcpClient]::new()
    try {
        $task = $probe.ConnectAsync('1.1.1.1', 443)
        try { $null = $task.Wait(3000) } catch {}
        if ($probe.Connected) { throw 'Outbound isolation did not take effect' }
    } finally { $probe.Dispose() }
    $result.outbound_blocked = $true
    $env:CREATORHUB_INSTALLED_ACCEPTANCE = '1'
    foreach ($attempt in 1,2) {
        Run-Setup $installer @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-',"/DIR=`"$installDir`"", "/LOG=`"$logs\install-$attempt.log`"")
        & $python (Join-Path $PSScriptRoot 'smoke_windows.py') (Join-Path $installDir 'CreatorHub.exe') *> (Join-Path $logs "smoke-$attempt.log")
        if ($LASTEXITCODE -ne 0) { throw "Installed smoke test $attempt failed" }
        if ((Get-Content $sentinel).Trim() -ne $sentinelValue) { throw 'User data changed on install/reinstall' }
    }
    $result.install_launch_reinstall = $true
    # Each smoke test checks the actual WebView2 browser process executable,
    # so a preinstalled system runtime cannot mask missing packaged files.
    $result.bundled_webview2_verified = $true
    Run-Setup (Join-Path $installDir 'unins000.exe') @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$logs\uninstall.log`"")
    if (Test-Path (Join-Path $installDir 'CreatorHub.exe')) { throw 'Uninstall left executable' }
    if ((Get-Content $sentinel).Trim() -ne $sentinelValue) { throw 'Uninstall removed user data' }
    $result.uninstall_preserves_data = $true
    $result.passed = $true
} finally {
    Remove-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue
    Remove-Item Env:CREATORHUB_INSTALLED_ACCEPTANCE -ErrorAction SilentlyContinue
    $result | ConvertTo-Json | Set-Content (Join-Path $logs 'acceptance.json') -Encoding utf8
    Copy-Item (Join-Path $logs 'acceptance.json') (Join-Path $repo 'dist\installer\acceptance.json')
    Remove-Item $sentinel -ErrorAction SilentlyContinue
}
