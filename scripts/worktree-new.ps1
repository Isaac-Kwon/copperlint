# Creates a sibling worktree <repo-parent>/copperlint-wt/<name> on branch wt/<name> from main,
# then runs uv sync inside it.
# Usage: powershell -File scripts/worktree-new.ps1 <name>

param(
    [Parameter(Mandatory = $true)]
    [string]$Name
)

$ErrorActionPreference = 'Stop'

if ($Name -notmatch '^[a-z0-9][a-z0-9-]*$') {
    Write-Host "Invalid worktree name '$Name' (use lowercase letters, digits and dashes)." -ForegroundColor Red
    exit 1
}

# Resolve the main worktree (first entry of the porcelain list), so this works from any worktree.
$repoRoot = ((git -C (Split-Path -Parent $PSScriptRoot) worktree list --porcelain | Select-Object -First 1) -replace '^worktree ', '').Trim()
$wtParent = Join-Path (Split-Path -Parent $repoRoot) 'copperlint-wt'
$target = Join-Path $wtParent $Name
$branch = "wt/$Name"

if (Test-Path -LiteralPath $target) {
    Write-Host "Target already exists: $target" -ForegroundColor Red
    exit 1
}

New-Item -ItemType Directory -Force -Path $wtParent | Out-Null

git -C $repoRoot worktree add $target -b $branch main
if ($LASTEXITCODE -ne 0) { Write-Host 'git worktree add failed.' -ForegroundColor Red; exit $LASTEXITCODE }

if (Get-Command uv -ErrorAction SilentlyContinue) {
    $uvExe = 'uv'
    $uvPrefix = @()
} else {
    $uvExe = 'py'
    $uvPrefix = @('-m', 'uv')
}

Push-Location -LiteralPath $target
try {
    & $uvExe @uvPrefix sync
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
if ($code -ne 0) { Write-Host 'uv sync failed.' -ForegroundColor Red; exit $code }

Write-Host "Worktree ready: $target (branch $branch)" -ForegroundColor Green
exit 0
