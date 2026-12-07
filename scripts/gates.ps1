# Runs the four quality gates in order and stops at the first failure.
# Usage: powershell -File scripts/gates.ps1   (run from anywhere)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repoRoot

# Prefer a uv on PATH; otherwise fall back to "py -m uv" (uv installed with pip --user).
if (Get-Command uv -ErrorAction SilentlyContinue) {
    $uvExe = 'uv'
    $uvPrefix = @()
} else {
    $uvExe = 'py'
    $uvPrefix = @('-m', 'uv')
}

$gates = @(
    @{ Name = 'ruff check';        Args = @('run', 'ruff', 'check', '.') },
    @{ Name = 'ruff format check'; Args = @('run', 'ruff', 'format', '--check', '.') },
    @{ Name = 'pyright';           Args = @('run', 'pyright') },
    @{ Name = 'pytest';            Args = @('run', 'pytest', '-m', 'not kicad and not bench and not live', '-q', '-n', 'auto') }
)

foreach ($gate in $gates) {
    Write-Host "==> $($gate.Name)" -ForegroundColor Cyan
    & $uvExe @uvPrefix @($gate.Args)
    $code = $LASTEXITCODE
    if ($code -ne 0) {
        Write-Host "FAILED: $($gate.Name) (exit $code)" -ForegroundColor Red
        exit $code
    }
}

Write-Host 'All gates passed.' -ForegroundColor Green
exit 0
