# Template for authorized Task 022 execution, never invoked by Task 021.
# Populate the five DSNs, canonical origin and proxy secret privately in this
# process environment before invoking. Never pass a secret in argv.
$ErrorActionPreference = "Stop"
$required = @("OWNIO_DATABASE_URL", "OWNIO_AUTH_DATABASE_URL", "OWNIO_WORKER_DATABASE_URL",
    "OWNIO_REGISTRY_DATABASE_URL", "OWNIO_CLEANUP_DATABASE_URL", "OWNIO_PUBLIC_ORIGIN", "OWNIO_PROXY_SECRET")
foreach ($name in $required) {
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, "Process"))) {
        throw "Required private Central environment is incomplete."
    }
}
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv-central\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Verified Central virtual environment is missing."
}
Push-Location $root
try {
    & $python -m central --cloud
    if ($LASTEXITCODE -ne 0) { throw "Central stopped with a failure; review private configuration and recovery." }
} finally {
    Pop-Location
}
