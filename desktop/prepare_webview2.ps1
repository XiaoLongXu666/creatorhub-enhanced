$ErrorActionPreference = 'Stop'
$spec = Get-Content (Join-Path $PSScriptRoot 'webview2-fixed.public.json') -Raw | ConvertFrom-Json
$staging = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\build\windows'))
New-Item -ItemType Directory -Force $staging | Out-Null
$archive = Join-Path $staging 'WebView2-FixedRuntime-x64.cab'
$expanded = Join-Path $staging 'webview2-expanded'
$runtime = Join-Path $staging 'webview2'

# The complete, version-pinned package comes from Microsoft's download page.
# Its exact archive hash covers resources and third-party components as well
# as DLLs. Core Microsoft executables must additionally pass Windows WinTrust.
if ($spec.architecture -ne 'x64' -or $spec.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
    $spec.url -notmatch '^https://msedge\.sf\.dl\.delivery\.mp\.microsoft\.com/filestreamingservice/files/[0-9a-f-]+/Microsoft\.WebView2\.FixedVersionRuntime\.[0-9.]+\.x64\.cab$') {
    throw 'Invalid pinned WebView2 x64 distribution'
}
Invoke-WebRequest -Uri $spec.url -OutFile $archive
if ((Get-Item $archive).Length -ne $spec.size_bytes -or
    (Get-FileHash $archive -Algorithm SHA256).Hash.ToLower() -ne $spec.sha256) {
    throw 'WebView2 archive does not match the pinned official package'
}
# These paths contain only generated build output, never installed/user data.
foreach ($path in @($expanded, $runtime)) {
    if (Test-Path $path) { Remove-Item -LiteralPath $path -Recurse -Force }
}
New-Item -ItemType Directory -Force $expanded | Out-Null
& (Join-Path $env:SystemRoot 'System32\expand.exe') $archive '-F:*' $expanded
if ($LASTEXITCODE -ne 0) { throw "WebView2 extraction failed: $LASTEXITCODE" }
$source = Join-Path $expanded ("Microsoft.WebView2.FixedVersionRuntime.$($spec.version).x64")
if (!(Test-Path (Join-Path $source 'msedgewebview2.exe'))) { throw 'Complete WebView2 runtime missing' }
Move-Item -LiteralPath $source -Destination $runtime
$signatures = @()
foreach ($name in @('msedgewebview2.exe', 'msedge.dll', 'msedge_renderer.dll', 'EBWebView\x64\EmbeddedBrowserWebView.dll')) {
    $file = Join-Path $runtime $name
    $signature = Get-AuthenticodeSignature -LiteralPath $file
    $signatures += @{ file = $name; status = [string]$signature.Status; subject = $signature.SignerCertificate.Subject }
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation(?:,|$)') {
        throw "WebView2 core must have a valid Microsoft signature: $name ($($signature.Status))"
    }
}
@{
    distribution = 'fixed'
    version = $spec.version
    architecture = 'x64'
    source_page = $spec.source_page
    source_url = $spec.url
    size_bytes = $spec.size_bytes
    sha256 = $spec.sha256
    signatures = $signatures
    files = @(Get-ChildItem -LiteralPath $runtime -File -Recurse | ForEach-Object {
        @{ path = $_.FullName.Substring($runtime.Length + 1).Replace('\', '/');
           size_bytes = $_.Length; sha256 = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower() }
    })
} | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $staging 'webview2-runtime.json') -Encoding utf8
Write-Output "Verified complete offline WebView2 $($spec.version) x64: $runtime"
