# Push a locally built API image (and its drift job image, when built) to the k3d registry.
#   .\scripts\publish_image.ps1 -Tag v7      (fireguard-api:v7 -> localhost:5005/fireguard-api:v7,
#                                            fireguard-drift:v7 -> localhost:5005/fireguard-drift:v7)
#   .\scripts\publish_image.ps1 -Tag dev
# vN tags are immutable: an existing vN in the registry is never overwritten. `dev` may be
# re-pushed, but nodes keep a cached `dev` (imagePullPolicy IfNotPresent): release vN instead.
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^(v\d+|dev)$')][string]$Tag,
    [string]$Registry = "localhost:5005"
)
$ErrorActionPreference = "Stop"

function Get-RegistryTags([string]$repository) {
    # 404 = the repository has never been pushed: no tags.
    $out = & curl.exe -s -w "`n%{http_code}" "http://$Registry/v2/$repository/tags/list"
    if ($LASTEXITCODE) { throw "registry $Registry unreachable (is the cluster up? scripts\cluster.ps1 up)" }
    $status = [int]($out | Select-Object -Last 1)
    if ($status -eq 404) { return @() }
    if ($status -ne 200) { throw "registry $Registry answered $status for tags/list" }
    $tags = (($out | Select-Object -SkipLast 1) -join "`n" | ConvertFrom-Json).tags
    if ($null -eq $tags) { return @() }
    return @($tags)
}

function Publish-Image([string]$repository) {
    $local = "${repository}:$Tag"
    if ((Get-RegistryTags $repository) -contains $Tag) {
        if ($Tag -ne "dev") { throw "$Registry/${repository}:$Tag already exists; image tags are immutable" }
        Write-Host "warning: overwriting $Registry/${repository}:dev (nodes that cached dev keep the old one)"
    }

    $remote = "$Registry/${repository}:$Tag"
    docker tag $local $remote
    if ($LASTEXITCODE) { throw "docker tag failed" }
    docker push $remote
    if ($LASTEXITCODE) { throw "docker push failed" }
    docker rmi $remote | Out-Null  # drop the extra local tag; the image stays as $local

    if ((Get-RegistryTags $repository) -notcontains $Tag) { throw "$Tag missing from the registry after push" }
    $accept = "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, " +
        "application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json"
    $digest = (& curl.exe -sI -H "Accept: $accept" "http://$Registry/v2/$repository/manifests/$Tag" |
        Select-String -Pattern '^Docker-Content-Digest:\s*(\S+)').Matches.Groups[1].Value
    Write-Host "Published $remote (in cluster: fireguard-registry:5005/${repository}:$Tag) $digest"
}

try {
    if (-not (docker images -q "fireguard-api:$Tag")) { throw "fireguard-api:$Tag not found locally: build it with scripts\build_image.ps1" }
    Publish-Image "fireguard-api"
    # Built only when the export had a drift reference (see build_image.ps1).
    if (docker images -q "fireguard-drift:$Tag") { Publish-Image "fireguard-drift" }
    else { Write-Host "warning: fireguard-drift:$Tag not built: keep drift.enabled false for this tag" }
}
catch {
    Write-Host "publish_image FAILED: $_"
    exit 1
}
