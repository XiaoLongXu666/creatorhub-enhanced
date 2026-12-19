$ErrorActionPreference = 'Stop'
$destination = Join-Path $PSScriptRoot '..\build\windows\MicrosoftEdgeWebView2RuntimeInstallerX64.exe'
New-Item -ItemType Directory -Force (Split-Path $destination) | Out-Null
# Official Evergreen x64 standalone installer, never the network bootstrapper.
Invoke-WebRequest -Uri 'https://go.microsoft.com/fwlink/?linkid=2124701' -OutFile $destination
$signature = Get-AuthenticodeSignature -LiteralPath $destination
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation(?:,|$)') {
    Remove-Item -LiteralPath $destination
    throw 'WebView2 offline runtime must have a valid Microsoft signature'
}
if ((Get-Item $destination).Length -lt 50MB) { throw 'Expected the complete x64 offline runtime' }
@{
    file = (Split-Path $destination -Leaf)
    size_bytes = (Get-Item $destination).Length
    sha256 = (Get-FileHash $destination -Algorithm SHA256).Hash.ToLower()
    version = (Get-Item $destination).VersionInfo.ProductVersion
    signature = 'Valid Microsoft Corporation'
} | ConvertTo-Json | Set-Content (Join-Path (Split-Path $destination) 'webview2-runtime.json') -Encoding utf8
Write-Output "Verified WebView2 offline runtime: $destination"
