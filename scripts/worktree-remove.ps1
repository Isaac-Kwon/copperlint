# Removes the worktree <repo-parent>/copperlint-wt/<name>, and its branch wt/<name> if merged into main.
# Refuses the main worktree. Refuses if the worktree contains any reparse point (junction, symlink).
# Never uses --force. Never deletes files by hand.
# Usage: powershell -File scripts/worktree-remove.ps1 <name>

param(
    [Parameter(Mandatory = $true)]
    [string]$Name
)

$ErrorActionPreference = 'Stop'

# Resolve the main worktree (first entry of the porcelain list), so this works from any worktree.
$repoRoot = ((git -C (Join-Path $PSScriptRoot '..') worktree list --porcelain | Select-Object -First 1) -replace '^worktree ', '').Trim()
$wtParent = Join-Path (Split-Path -Parent $repoRoot) 'copperlint-wt'
$target = Join-Path $wtParent $Name
$branch = "wt/$Name"

if ($Name -eq 'main' -or $Name -eq 'master') {
    Write-Host "Refusing to remove the main worktree." -ForegroundColor Red
    exit 1
}

if (-not (Test-Path -LiteralPath $target)) {
    Write-Host "No worktree at $target" -ForegroundColor Red
    exit 1
}

$resolvedTarget = (Resolve-Path -LiteralPath $target).Path
if ($resolvedTarget -eq (Resolve-Path -LiteralPath $repoRoot).Path) {
    Write-Host "Refusing to remove the main worktree." -ForegroundColor Red
    exit 1
}

$reparse = @(Get-ChildItem -LiteralPath $resolvedTarget -Recurse -Force -Attributes ReparsePoint -ErrorAction SilentlyContinue)
if ($reparse.Count -gt 0) {
    Write-Host "Reparse points found in $resolvedTarget. Remove them first (no automatic removal):" -ForegroundColor Red
    $reparse | ForEach-Object { Write-Host "  $($_.FullName)" }
    exit 1
}

git -C $repoRoot worktree remove $resolvedTarget
if ($LASTEXITCODE -ne 0) {
    Write-Host 'git worktree remove failed (not forced). Resolve the reported problem and retry.' -ForegroundColor Red
    exit $LASTEXITCODE
}

git -C $repoRoot merge-base --is-ancestor $branch main
$merged = ($LASTEXITCODE -eq 0)
if ($merged) {
    git -C $repoRoot branch -D $branch
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Host "Removed worktree and merged branch $branch." -ForegroundColor Green
} else {
    Write-Host "Removed worktree. Branch $branch is NOT merged into main and was kept." -ForegroundColor Yellow
}
exit 0
