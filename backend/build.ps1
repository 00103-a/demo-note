param([switch]$DatabaseProbe)
$ErrorActionPreference = 'Stop'
$previousCache = $env:UV_CACHE_DIR
Push-Location $PSScriptRoot
try {
    $env:UV_CACHE_DIR = Join-Path $PSScriptRoot '.uv-cache'
    $name = if ($DatabaseProbe) { 'ai-notes-database-probe' } else { 'ai-notes-sidecar' }
    $entry = if ($DatabaseProbe) { 'tests/frozen_probe.py' } else { 'sidecar.py' }
    uv run --locked --link-mode copy pyinstaller --noconfirm --onedir --console `
        --name $name --paths . --hidden-import uvicorn.loops.asyncio `
        --hidden-import uvicorn.protocols.http.h11_impl `
        --hidden-import uvicorn.lifespan.off --hidden-import sqlalchemy.dialects.sqlite.pysqlite `
        --hidden-import alembic.runtime.environment --add-data 'alembic.ini:.' `
        --add-data 'migrations:migrations' --add-data 'notes/editor-schema-v1.json:notes' $entry
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller exited with $LASTEXITCODE" }
    $bundle = Join-Path $PSScriptRoot "dist/$name/$name.exe"
    if (!(Test-Path -LiteralPath $bundle)) { throw 'Sidecar onedir executable is missing.' }
    Get-Item -LiteralPath $bundle
} finally {
    $env:UV_CACHE_DIR = $previousCache
    Pop-Location
}
