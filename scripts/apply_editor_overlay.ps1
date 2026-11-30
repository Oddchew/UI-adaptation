param(
    [string]$EditorRepository,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $EditorRepository) {
    $EditorRepository = Join-Path $repoRoot '..\ostis-ui-editor'
}
$editorRoot = (Resolve-Path $EditorRepository).Path
$editorSrc = Join-Path $editorRoot 'client\src'
$overlayRoot = (Resolve-Path (Join-Path $repoRoot 'integration\editor\overrides')).Path

foreach ($requiredPath in @(
    (Join-Path $editorSrc 'App.tsx'),
    (Join-Path $editorSrc 'editor\EditorShell.tsx'),
    (Join-Path $editorSrc 'editor\WorkArea.tsx'),
    (Join-Path $editorSrc 'model\useEditorSession.ts')
)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Editor repository has an unexpected layout; missing $requiredPath"
    }
}

$overlayFiles = @(Get-ChildItem -LiteralPath $overlayRoot -File -Recurse)
if ($overlayFiles.Count -eq 0) {
    throw "No editor overlay files found in $overlayRoot"
}

$targetRelativePaths = @($overlayFiles | ForEach-Object {
    $relativePath = $_.FullName.Substring($overlayRoot.Length).TrimStart([char]92)
    "client/src/$relativePath"
})
$dirty = @(& git -C $editorRoot status --porcelain -- $targetRelativePaths)
if ($LASTEXITCODE -ne 0) {
    throw "Could not inspect Git status in $editorRoot"
}

$overlayDiffers = @()
foreach ($file in $overlayFiles) {
    $relativePath = $file.FullName.Substring($overlayRoot.Length).TrimStart([char]92)
    $destination = Join-Path $editorSrc $relativePath
    if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) {
        $overlayDiffers += "client/src/$relativePath"
        continue
    }
    $sourceHash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
    $destinationHash = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash
    if ($sourceHash -ne $destinationHash) {
        $overlayDiffers += "client/src/$relativePath"
    }
}

if ($dirty.Count -gt 0 -and $overlayDiffers.Count -gt 0 -and -not $Force) {
    throw "Overlay target files have local edits. Review them first, or rerun with -Force to replace them."
}

foreach ($file in $overlayFiles) {
    $relativePath = $file.FullName.Substring($overlayRoot.Length).TrimStart([char]92)
    $destination = Join-Path $editorSrc $relativePath
    $destinationDirectory = Split-Path -Parent $destination
    New-Item -ItemType Directory -Path $destinationDirectory -Force | Out-Null
    if ((Test-Path -LiteralPath $destination -PathType Leaf) -and
        (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash -eq
        (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash) {
        continue
    }
    Copy-Item -LiteralPath $file.FullName -Destination $destination -Force
    Write-Host "Updated client/src/$relativePath"
}

Write-Host "Editor integration overlay is installed in $editorRoot"
