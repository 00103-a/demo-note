param(
    [Parameter(Mandatory)][string]$Installer,
    [ValidateSet('v01-05','v01-06','v01-06-r1','v01-07','v01-07-r1','v0.1-baseline','v0.1-final','v0.1-final-r1')][string]$EvidenceStage = 'v01-05',
    [ValidateSet('install-release','install-release-final','install-release-rehearsal')][string]$Slot = 'install-release',
    [switch]$RehearseUninstall,
    [string]$RehearseProfile,
    [string]$RehearsalRoot
)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$evidence = Join-Path $project "artifacts/$EvidenceStage"
$targetRoot = $evidence
if ($RehearsalRoot) {
    if ($Slot -ne 'install-release-rehearsal' -or !$RehearseUninstall) { throw 'An explicit run root is only for uninstall rehearsal.' }
    $targetRoot = (Resolve-Path -LiteralPath $RehearsalRoot).Path
}
$target = Join-Path $targetRoot $Slot
if (Test-Path -LiteralPath $target) { throw "Installation target already exists: $target" }

# Keep the test install isolated on disk and restore the product's per-user registration.
$keys = @(
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\AI Notes',
    'Software\ainotes\AI Notes'
)
$previous = @{}
foreach ($key in $keys) {
    $item = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($key)
    if ($null -eq $item) { continue }
    $values = @{}
    foreach ($name in $item.GetValueNames()) {
        $values[$name] = @($item.GetValue($name, $null, 'DoNotExpandEnvironmentNames'), $item.GetValueKind($name))
    }
    $item.Close()
    $previous[$key] = $values
}
$installerPath = (Resolve-Path -LiteralPath $Installer).Path
$sha = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash
$exitCode = $null
$rehearsalCompleted = $false
$profileName = if ($Slot -eq 'install-release-final') { 'lifecycle-profile-final' } else { 'lifecycle-profile' }
$profileDatabase = if ($RehearseProfile) {
    (Resolve-Path -LiteralPath $RehearseProfile).Path
} else {
    Join-Path $evidence "$profileName/data/notes.sqlite3"
}
if ($RehearseUninstall) {
    $dataHash = (Get-FileHash -LiteralPath $profileDatabase -Algorithm SHA256).Hash
    $rehearsal = Join-Path $targetRoot "rehearse-$Slot"
    if (Test-Path -LiteralPath $rehearsal) { throw "Rehearsal target already exists" }
}
try {
    $process = Start-Process -FilePath $installerPath -ArgumentList "/S /NS /D=$target" -WindowStyle Hidden -Wait -PassThru
    $exitCode = $process.ExitCode
    if ($exitCode -ne 0) { throw "NSIS returned $exitCode" }
    if (!(Test-Path -LiteralPath "$target\ai-notes.exe")) { throw "Installed application is missing" }
    if ($RehearseUninstall) {
        foreach ($pass in 1..2) {
            $install = Start-Process -FilePath $installerPath -ArgumentList "/S /NS /D=$rehearsal" -WindowStyle Hidden -Wait -PassThru
            if ($install.ExitCode -ne 0 -or !(Test-Path -LiteralPath "$rehearsal\ai-notes.exe")) {
                throw "Isolated install rehearsal failed: $pass"
            }
            if ((Get-FileHash -LiteralPath $profileDatabase -Algorithm SHA256).Hash -ne $dataHash) {
                throw "The isolated data profile changed during installation"
            }
        }
        $uninstall = Start-Process -FilePath "$rehearsal\uninstall.exe" -ArgumentList "/S /NS _?=$rehearsal" -WindowStyle Hidden -Wait -PassThru
        if ($uninstall.ExitCode -ne 0 -or (Test-Path -LiteralPath "$rehearsal\ai-notes.exe")) {
            throw "Isolated uninstall rehearsal failed"
        }
        if ((Get-FileHash -LiteralPath $profileDatabase -Algorithm SHA256).Hash -ne $dataHash) {
            throw "The isolated data profile changed during uninstall"
        }
        $rehearsalCompleted = $true
    }
} finally {
    foreach ($key in $keys) {
        $item = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($key, $true)
        if ($null -eq $item) { continue }
        foreach ($name in $item.GetValueNames()) {
            if (!$previous.ContainsKey($key) -or !$previous[$key].ContainsKey($name)) { $item.DeleteValue($name) }
        }
        if ($previous.ContainsKey($key)) {
            foreach ($name in $previous[$key].Keys) {
                $saved = $previous[$key][$name]
                $item.SetValue($name, $saved[0], $saved[1])
            }
        }
        $empty = $item.ValueCount -eq 0 -and $item.SubKeyCount -eq 0
        $item.Close()
        if ($empty -and !$previous.ContainsKey($key)) {
            [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKey($key, $false)
        }
    }
    [ordered]@{
        exit_code = $exitCode
        installer_sha256 = $sha
        install_path = $target
        registration_restored = $true
        reinstall_and_uninstall_preserved_isolated_profile = $rehearsalCompleted
    } | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $evidence $(if ($Slot -eq 'install-release-rehearsal') { 'uninstall-evidence.json' } else { 'install-evidence.json' }))
}
