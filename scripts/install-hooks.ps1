# Points git at the repo's tracked hooks directory (.githooks).
# Usage: powershell -File scripts/install-hooks.ps1

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path

git -C $repoRoot config core.hooksPath .githooks
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host 'core.hooksPath set to .githooks' -ForegroundColor Green
exit 0
