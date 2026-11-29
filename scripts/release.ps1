# Prepare a GitOps release: set image.tag in deploy/helm/fireguard-api/values-<env>.yaml.
#   .\scripts\release.ps1 -Env staging -Tag v7
#   .\scripts\release.ps1 -Env prod -Tag v7     only if staging runs v7 and its smoke test passes
# It edits the file only (comments kept) and prints the git/PR commands; it never commits or
# pushes. Argo CD deploys once the change is merged into main; rollback = git revert of it.
param(
    [Parameter(Mandatory = $true)][ValidateSet("staging", "prod")][string]$Env,
    [Parameter(Mandatory = $true)][ValidatePattern('^(v\d+|dev)$')][string]$Tag,
    [string]$Registry = "localhost:5005"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$chartRel = "deploy/helm/fireguard-api"
$repository = "fireguard-api"
$utf8 = New-Object System.Text.UTF8Encoding($false)

# The "  tag: ..." line inside the top-level image: block (value in group 2).
$tagLine = '(?m)(^image:[ \t]*\r?\n(?:[ \t]+.*\r?\n)*?[ \t]+tag:[ \t]*)([^\s#]+)'

function Get-ValuesFile([string]$Name) { Join-Path $root "$chartRel\values-$Name.yaml" }

function Get-Tag([string]$File) {
    $m = [regex]::Match([IO.File]::ReadAllText($File), $tagLine)
    if (-not $m.Success) { throw "image.tag not found in $File" }
    return $m.Groups[2].Value
}

try {
    if ($Env -eq "prod" -and $Tag -notmatch '^v\d+$') { throw "prod only takes registry versions (vN), not $Tag" }

    $tags = (& curl.exe -sf "http://$Registry/v2/$repository/tags/list" | ConvertFrom-Json).tags
    if ($LASTEXITCODE) { throw "registry $Registry has no $repository repository or is unreachable" }
    if (@($tags) -notcontains $Tag) {
        throw "${repository}:$Tag is not in the registry $Registry (scripts\publish_image.ps1 -Tag $Tag)"
    }
    Write-Host "ok   ${repository}:$Tag is in the registry"

    if ($Env -eq "prod") {
        $staging = Get-Tag (Get-ValuesFile "staging")
        if ($staging -ne $Tag) { throw "values-staging.yaml has $staging, not ${Tag}: release to staging first" }
        & (Join-Path $PSScriptRoot "smoke_test_env.ps1") -Env staging -Tag $Tag -ReadyTimeoutSeconds 10
        if ($LASTEXITCODE) { throw "staging does not pass its smoke test with $Tag; not promoting" }
    }

    $file = Get-ValuesFile $Env
    $previous = Get-Tag $file
    if ($previous -eq $Tag) { Write-Host "values-$Env.yaml already has $Tag; nothing to release."; exit 0 }
    $text = [IO.File]::ReadAllText($file)
    $updated = [regex]::new($tagLine).Replace($text, { param($m) $m.Groups[1].Value + $Tag }, 1)
    [IO.File]::WriteAllText($file, $updated, $utf8)
    if ((Get-Tag $file) -ne $Tag) { throw "failed to update image.tag in $file" }
    Write-Host "ok   values-$Env.yaml: image.tag $previous -> $Tag"

    $branch = "release/$Env-$Tag"
    $message = "release($Env): $repository $Tag"
    Write-Host @"

Next steps (Argo CD syncs $Env ~1 min after the PR is merged into main):
  git switch -c $branch
  git add $chartRel/values-$Env.yaml
  git commit -m "$message"
  git push -u origin $branch
  gh pr create --base main --head $branch --title "$message" --body "Promote $repository $previous -> $Tag in $Env."

After the merge, verify:
  .\scripts\smoke_test_env.ps1 -Env $Env -Tag $Tag

Rollback (back to $previous) = revert this release commit on main, through a PR as well:
  git fetch origin
  git switch -c rollback/$Env-$Tag origin/main
  git revert --no-edit `$(git log origin/main -1 --format=%H --fixed-strings --grep "$message")
  git push -u origin rollback/$Env-$Tag
  gh pr create --base main --title "rollback($Env): $repository $Tag -> $previous" --body "Revert $message."
(With a merge commit instead of a squash merge, revert the merge with: git revert -m 1 <merge sha>.)
"@
}
catch {
    Write-Host "release FAILED: $_"
    exit 1
}
