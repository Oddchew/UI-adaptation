param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$workspaceRoot = Split-Path -Parent $repoRoot
$upstreamRoot = Join-Path $repoRoot 'upstream'
New-Item -ItemType Directory -Path $upstreamRoot -Force | Out-Null

function Copy-TreeContents([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
        throw "Required source directory is missing: $Source"
    }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    $sourceRoot = (Resolve-Path -LiteralPath $Source).Path.TrimEnd('\')
    foreach ($item in Get-ChildItem -LiteralPath $sourceRoot -Force -Recurse) {
        $relative = $item.FullName.Substring($sourceRoot.Length).TrimStart([char]92)
        $target = Join-Path $Destination $relative
        if ($item.PSIsContainer) {
            New-Item -ItemType Directory -Path $target -Force | Out-Null
        } else {
            $targetDirectory = Split-Path -Parent $target
            New-Item -ItemType Directory -Path $targetDirectory -Force | Out-Null
            Copy-Item -LiteralPath $item.FullName -Destination $target -Force
        }
    }
}

function Copy-TranslatorBuildContext([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
        throw "Translator source directory is missing: $Source"
    }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    $sourceRoot = (Resolve-Path -LiteralPath $Source).Path.TrimEnd('\')
    $pending = [System.Collections.Generic.Stack[System.IO.DirectoryInfo]]::new()
    $pending.Push((Get-Item -LiteralPath $sourceRoot))

    while ($pending.Count -gt 0) {
        $directory = $pending.Pop()
        foreach ($item in Get-ChildItem -LiteralPath $directory.FullName -Force) {
            if ($item.PSIsContainer -and $item.Name -in @('.git', 'build', '.venv')) {
                continue
            }
            $relative = $item.FullName.Substring($sourceRoot.Length).TrimStart([char]92)
            $target = Join-Path $Destination $relative
            if ($item.PSIsContainer) {
                New-Item -ItemType Directory -Path $target -Force | Out-Null
                $pending.Push($item)
            } else {
                $targetDirectory = Split-Path -Parent $target
                New-Item -ItemType Directory -Path $targetDirectory -Force | Out-Null
                Copy-Item -LiteralPath $item.FullName -Destination $target -Force
            }
        }
    }
}

$repositories = @(
    @{ Name = 'ostis-example-app'; Url = 'https://github.com/ostis-apps/ostis-example-app.git'; Commit = '48218b5b5dba2288b030368f77bd82c3c05d08b5' },
    @{ Name = 'ostis-ui-editor'; Url = 'https://github.com/vodo4kin/ostis-ui-editor.git'; Commit = '6fbb2e642d18872cc5b3c2dea706d43d813408a6' },
    @{ Name = 'ostis-ui'; Url = 'https://github.com/Glentas/ostis-ui.git'; Commit = 'cff70b12aeed6db6ecf46e50f34adfa61a942518' }
)

foreach ($repo in $repositories) {
    $path = Join-Path $upstreamRoot $repo.Name
    if (-not (Test-Path -LiteralPath (Join-Path $path '.git'))) {
        if (Test-Path -LiteralPath $path) {
            throw "Refusing to use a non-git directory at $path"
        }
        & git clone --filter=blob:none --no-checkout $repo.Url $path
        if ($LASTEXITCODE -ne 0) { throw "git clone failed for $($repo.Name)" }
        & git -C $path fetch --depth=1 origin $repo.Commit
        if ($LASTEXITCODE -ne 0) { throw "git fetch failed for $($repo.Name)" }
        & git -C $path checkout --detach $repo.Commit
        if ($LASTEXITCODE -ne 0) { throw "git checkout failed for $($repo.Name)" }
    }

    $head = (& git -C $path rev-parse HEAD).Trim()
    if ($head -ne $repo.Commit) {
        throw "$($repo.Name) is at $head, expected $($repo.Commit); refusing to overwrite it"
    }
}

# The IMS submodule contains paths longer than the default Windows Git limit.
$appPath = Join-Path $upstreamRoot 'ostis-example-app'
& git -c core.longpaths=true -C $appPath submodule update --init --recursive
if ($LASTEXITCODE -ne 0) { throw 'ostis-example-app submodule checkout failed' }

# SC-Web's language endpoint must return numeric SC addresses. The pinned
# server currently attempts to JSON-encode ScAddr objects directly, which
# raises a 500 once the demo KB includes its language set.
$scWebApi = Join-Path $appPath 'interface\sc-web\server\handlers\api.py'
$scWebApiContent = [System.IO.File]::ReadAllText($scWebApi)
$scWebApiUnpatched = 'self.finish(json.dumps(langs))'
$scWebApiPatched = 'self.finish(json.dumps(list(dict.fromkeys(lang.value for lang in langs))))'
$scWebApiLegacyPatched = 'self.finish(json.dumps([lang.value for lang in langs]))'
if ($scWebApiContent.Contains($scWebApiUnpatched)) {
    $scWebApiContent = $scWebApiContent.Replace($scWebApiUnpatched, $scWebApiPatched)
    [System.IO.File]::WriteAllText($scWebApi, $scWebApiContent, [System.Text.UTF8Encoding]::new($false))
} elseif ($scWebApiContent.Contains($scWebApiLegacyPatched)) {
    $scWebApiContent = $scWebApiContent.Replace($scWebApiLegacyPatched, $scWebApiPatched)
    [System.IO.File]::WriteAllText($scWebApi, $scWebApiContent, [System.Text.UTF8Encoding]::new($false))
} elseif (-not $scWebApiContent.Contains($scWebApiPatched)) {
    throw "Could not apply the SC-Web language serialization fix to $scWebApi"
}

# Overlay the translator sources from the coursework archive and prepare a
# clean named Docker build context without the ostis-ui Git history/build tree.
$uiPath = Join-Path $upstreamRoot 'ostis-ui'
$translatorOverlay = Join-Path $repoRoot 'integration\translator\ostis-ui'
Copy-TreeContents $translatorOverlay $uiPath

$translatorBuildContext = Join-Path $upstreamRoot 'ostis-ui-build-context'
Copy-TranslatorBuildContext $uiPath $translatorBuildContext
@('.git', 'build', '.venv', 'cmake-build-*') | Set-Content -LiteralPath (Join-Path $translatorBuildContext '.dockerignore') -Encoding ascii

# Compose takes the shared secret/config file from the workspace parent.
$workspaceEnv = Join-Path $workspaceRoot '.env'
if (-not (Test-Path -LiteralPath $workspaceEnv)) {
    Copy-Item -LiteralPath (Join-Path $repoRoot '.env.example') -Destination $workspaceEnv
    Write-Host "Created $workspaceEnv from .env.example; add GROQ_API_KEY there if voice recognition is needed."
}

# Build a compact KB source tree with the official OSTIS UI schema, the A/C
# schemas in this repository, and the course interface used by the editor demo.
$knowledgeBase = Join-Path $appPath 'knowledge-base'
$demoSources = Join-Path $knowledgeBase 'demo_sources'
$resolvedKbPath = (Resolve-Path -LiteralPath $knowledgeBase).Path.TrimEnd('\')
if (Test-Path -LiteralPath $demoSources) {
    $resolvedDemoSources = (Resolve-Path -LiteralPath $demoSources).Path.TrimEnd('\')
    if (-not $resolvedDemoSources.StartsWith($resolvedKbPath + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to clear demo sources outside the knowledge-base directory: $resolvedDemoSources"
    }
    Remove-Item -LiteralPath $resolvedDemoSources -Recurse -Force
}
$null = New-Item -ItemType Directory -Path $demoSources -Force
$imsSource = Join-Path $knowledgeBase 'ims.ostis.kb'
$imsTarget = Join-Path $demoSources 'ims.ostis.kb'
New-Item -ItemType Directory -Path $imsTarget -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $imsSource 'specification.scs') -Destination $imsTarget -Force
Copy-TreeContents (Join-Path $imsSource 'ui') (Join-Path $imsTarget 'ui')

# Include the standard SC-Web semantic-neighborhood command in the KB sources,
# and point the initial SC-Web view at the persisted interaction-event class.
$scWebSources = Join-Path $demoSources 'sc_web'
$viewNeighborhood = Join-Path $imsSource 'ims\ostis_tech\lib_ostis\sectn_lib_of_reusable_comp_ui\ui_menu\search\authorized_users\without_context\find_full_semantic_square'
$searchNeighborhood = Join-Path $imsSource 'ims\ostis_tech\lib_ostis\sectn_lib_reusable_comp_kpm\reusable_sc_agents\lib_c_agents\search_of_full_semantic_neighborhood'
Copy-TreeContents $viewNeighborhood (Join-Path $scWebSources 'view_full_neighborhood')
Copy-TreeContents $searchNeighborhood (Join-Path $scWebSources 'search_full_neighborhood')
Copy-Item -LiteralPath (Join-Path $repoRoot 'integration\sc-web\ui_adaptation_start.scs') -Destination (Join-Path $scWebSources 'ui_adaptation_start.scs') -Force

foreach ($relativeSource in @(
    'non_subject_domain_concepts',
    'subject_domain_of_fixed_search_strategy_templates',
    'subject_domain_of_scp_language',
    'ui_menu'
)) {
    Copy-TreeContents (Join-Path $knowledgeBase $relativeSource) (Join-Path $demoSources $relativeSource)
}
$editorModelTarget = Join-Path $demoSources 'ui_editor_model'
$editorModelUpstream = Join-Path $knowledgeBase 'ui_editor_model'
$editorModelOverlay = Join-Path $repoRoot 'integration\kb\overlay\ui_editor_model'
New-Item -ItemType Directory -Path $editorModelTarget -Force | Out-Null
if (Test-Path -LiteralPath $editorModelUpstream -PathType Container) {
    Copy-TreeContents $editorModelUpstream $editorModelTarget
}
if (Test-Path -LiteralPath $editorModelOverlay -PathType Container) {
    Copy-TreeContents $editorModelOverlay $editorModelTarget
} else {
    $editorModelFallback = Join-Path $upstreamRoot 'ostis-ui-editor\docs\abstract_ui_model.scs'
    if (-not (Test-Path -LiteralPath $editorModelFallback -PathType Leaf)) {
        throw "Required UI model sources are missing under $editorModelOverlay"
    }
    Copy-Item -LiteralPath $editorModelFallback -Destination (Join-Path $editorModelTarget 'abstract_ui_model.scs') -Force
}
Copy-TreeContents (Join-Path $repoRoot 'sc') (Join-Path $demoSources 'ui_adaptation')
Copy-TreeContents (Join-Path $repoRoot 'integration\kb\examples\subject_domain_of_python_tutor') (Join-Path $demoSources 'examples\subject_domain_of_python_tutor')
$loginExample = Join-Path $repoRoot 'integration\kb\examples\editor_login_interface.scs'
if (Test-Path -LiteralPath $loginExample -PathType Leaf) {
    Copy-Item -LiteralPath $loginExample -Destination (Join-Path $demoSources 'examples\editor_login_interface.scs') -Force
}

$editorPath = Join-Path $upstreamRoot 'ostis-ui-editor'
& (Join-Path $repoRoot 'scripts\apply_editor_overlay.ps1') -EditorRepository $editorPath
if ($LASTEXITCODE -ne 0) { throw 'Could not install the UI-adaptation editor overlay' }
Copy-Item -LiteralPath (Join-Path $repoRoot 'docker\Dockerfile.editor') -Destination (Join-Path $editorPath 'Dockerfile.ui-adaptation') -Force
Copy-Item -LiteralPath (Join-Path $repoRoot 'docker\Dockerfile.knowledge-base') -Destination (Join-Path $appPath 'Dockerfile.ui-adaptation') -Force

Write-Host 'Container sources are ready.'
Write-Host 'Next: docker compose --profile observability build; docker compose run --rm knowledge-base build; docker compose --profile observability up -d'
