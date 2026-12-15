$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    & "$PSScriptRoot/backend/build.ps1"
    pnpm exec tauri build --bundles nsis
    if ($LASTEXITCODE -ne 0) { throw "Tauri build exited with $LASTEXITCODE" }
    Get-ChildItem -LiteralPath "$PSScriptRoot/src-tauri/target/release/bundle/nsis" -Filter '*-setup.exe'
} finally {
    Pop-Location
}
