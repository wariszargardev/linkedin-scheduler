$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "linkedin_scheduler.py"
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    $fallback = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path $fallback) { $uv = $fallback }
}
if (-not $uv) {
    throw "uv.exe not found. Install uv or run with Python + playwright directly."
}
$env:PYTHONUNBUFFERED = "1"
& $uv run --with playwright python $script @args
