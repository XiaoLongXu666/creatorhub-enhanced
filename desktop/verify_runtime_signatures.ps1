param(
    [Parameter(Mandatory=$true)][string]$InputFile,
    [Parameter(Mandatory=$true)][string]$OutputFile
)
$ErrorActionPreference = 'Stop'
$paths = @(Get-Content -LiteralPath $InputFile -Raw -Encoding UTF8 | ConvertFrom-Json)
$results = @(
    foreach ($path in $paths) {
        $signature = Get-AuthenticodeSignature -LiteralPath $path
        @{
            source = $path
            status = [string]$signature.Status
            subject = if ($signature.SignerCertificate) { $signature.SignerCertificate.Subject } else { '' }
            thumbprint = if ($signature.SignerCertificate) { $signature.SignerCertificate.Thumbprint } else { '' }
            sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
)
# Keep a JSON array even when only one DLL needs verification.
ConvertTo-Json -InputObject $results -Depth 4 | Set-Content -LiteralPath $OutputFile -Encoding UTF8
