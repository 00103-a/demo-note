param([switch]$R1, [ValidateSet('', 'V0.1-BASELINE', 'V0.1-FINAL', 'V0.1-FINAL-R1')][string]$VersionStage = '')

$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $tool = (Resolve-Path 'poc/03-desktop-sidecar/.toolchain').Path
    $vc = "$tool/vc-tools/Contents/VC/Tools/MSVC/14.44.35207/bin/Hostx64/x64"
    $env:CARGO_HOME = $tool
    $env:Path = "$tool/cargo-1.100.1-x86_64-pc-windows-msvc/cargo/bin;$tool/rustc-1.100.1-x86_64-pc-windows-msvc/rustc/bin;$vc;$env:Path"
    $env:LIB = "$tool/msvc/crt/lib/x86_64;$tool/msvc/sdk/lib/um/x86_64;$tool/msvc/sdk/lib/ucrt/x86_64"
    $env:INCLUDE = "$tool/msvc/crt/include;$tool/msvc/sdk/include/um;$tool/msvc/sdk/include/shared;$tool/msvc/sdk/include/ucrt"
    $env:CARGO_NET_OFFLINE = 'true'
    $env:PYTHONUTF8 = '1'
    $stage = if ($VersionStage) { $VersionStage } elseif ($R1) { 'V01-07-R1' } else { 'V01-07' }
    $evidence = "artifacts/$($stage.ToLowerInvariant())"
    New-Item -ItemType Directory -Force $evidence | Out-Null
    & ./backend/build.ps1 *> "$evidence/pyinstaller.log"
    node node_modules/@tauri-apps/cli/tauri.js build --bundles nsis -- --locked *> "$evidence/build.log"
    if ($LASTEXITCODE -ne 0) { throw "Tauri build exited with $LASTEXITCODE" }
    Copy-Item -LiteralPath 'src-tauri/target/release/bundle/nsis/AI Notes_0.1.0_x64-setup.exe' -Destination "$evidence/AI Notes $stage x64-setup.exe"
} finally {
    Pop-Location
}
