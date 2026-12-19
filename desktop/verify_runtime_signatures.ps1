param(
    [Parameter(Mandatory=$true)][string]$InputFile,
    [Parameter(Mandatory=$true)][string]$OutputFile,
    [Parameter(Mandatory=$true)][string]$DiagnosticsFile
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$logFile = [IO.Path]::ChangeExtension($DiagnosticsFile, '.log')
$moduleRoot = [IO.Path]::Combine($PSHOME, 'Modules')
$diagnostics = [ordered]@{
    version = $PSVersionTable.PSVersion.ToString()
    edition = $PSVersionTable.PSEdition
    is_64bit = [Environment]::Is64BitProcess
    ps_home = $PSHOME
    startup_module_path = $env:PSModulePath
    effective_module_path = $moduleRoot
    modules = @()
    command = $null
    signatures = @()
    error = $null
}
# Use .NET I/O before importing modules so a failed Utility/Security import is
# still diagnosable. Do not rely on autoloading even to write the error report.
[IO.File]::WriteAllText($logFile, "PowerShell=$($diagnostics.version) Edition=$($diagnostics.edition) x64=$($diagnostics.is_64bit)`nPSHOME=$PSHOME`nStartup PSModulePath=$env:PSModulePath`nEffective PSModulePath=$moduleRoot`n")
$env:PSModulePath = $moduleRoot
$jsonAvailable = $false
try {
    if ($PSVersionTable.PSEdition -ne 'Desktop' -or -not [Environment]::Is64BitProcess) {
        throw 'The verifier must run in native x64 Windows PowerShell'
    }
    foreach ($name in @('Microsoft.PowerShell.Utility', 'Microsoft.PowerShell.Management', 'Microsoft.PowerShell.Security')) {
        $manifest = [IO.Path]::Combine($moduleRoot, $name, "$name.psd1")
        [IO.File]::AppendAllText($logFile, "Importing $manifest`n")
        $module = Import-Module -Name $manifest -PassThru -ErrorAction Stop
        if ($name -eq 'Microsoft.PowerShell.Utility') { $jsonAvailable = $true }
        $diagnostics.modules += @{ name = $module.Name; version = $module.Version.ToString(); manifest = $manifest; path = $module.Path }
    }
    $command = Get-Command Microsoft.PowerShell.Security\Get-AuthenticodeSignature -CommandType Cmdlet -ErrorAction Stop
    $diagnostics.command = @{ name = $command.Name; module = $command.ModuleName; module_path = $command.Module.Path }
    # Windows PowerShell 5.1 emits a JSON array as one pipeline object. Wrapping
    # that in @() nests the array and verifies all files as one record. Assign
    # directly to string[] so each input produces exactly one signature record.
    [string[]]$paths = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($InputFile))
    $results = @(
        foreach ($path in $paths) {
            $signature = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $path -ErrorAction Stop
            [IO.File]::AppendAllText($logFile, "Signature $path : $($signature.Status) : $($signature.StatusMessage)`n")
            @{
                source = $path
                status = [string]$signature.Status
                status_message = $signature.StatusMessage
                subject = if ($signature.SignerCertificate) { $signature.SignerCertificate.Subject } else { '' }
                thumbprint = if ($signature.SignerCertificate) { $signature.SignerCertificate.Thumbprint } else { '' }
                sha256 = (Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        }
    )
    $diagnostics.signatures = $results
    # Keep a JSON array even when only one DLL needs verification.
    [IO.File]::WriteAllText($OutputFile, (ConvertTo-Json -InputObject $results -Depth 4), [Text.UTF8Encoding]::new($false))
} catch {
    $diagnostics.error = @{ type = $_.Exception.GetType().FullName; message = $_.Exception.ToString(); id = $_.FullyQualifiedErrorId; stack = $_.ScriptStackTrace }
    [IO.File]::AppendAllText($logFile, "ERROR $($_.FullyQualifiedErrorId)`n$($_.Exception.ToString())`n$($_.ScriptStackTrace)`n")
    throw
} finally {
    if ($jsonAvailable) {
        [IO.File]::WriteAllText($DiagnosticsFile, (ConvertTo-Json -InputObject $diagnostics -Depth 6), [Text.UTF8Encoding]::new($false))
    }
    [Console]::WriteLine([IO.File]::ReadAllText($logFile))
}
