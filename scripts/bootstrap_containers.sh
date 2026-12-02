#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(realpath "$SCRIPT_DIR/..")"
WORKSPACE_ROOT="$(dirname "$REPO_ROOT")"
UPSTREAM_ROOT="$REPO_ROOT/upstream"

mkdir -p "$UPSTREAM_ROOT"

copy_tree_contents() {
    local source="$1"
    local destination="$2"

    [[ -d "$source" ]] || {
        echo "Required source directory is missing: $source" >&2
        exit 1
    }

    mkdir -p "$destination"
    cp -a "$source/." "$destination/"
}

repositories=(
    "ostis-example-app|https://github.com/ostis-apps/ostis-example-app.git|48218b5b5dba2288b030368f77bd82c3c05d08b5"
    "ostis-ui-editor|https://github.com/vodo4kin/ostis-ui-editor.git|6fbb2e642d18872cc5b3c2dea706d43d813408a6"
    "ostis-ui|https://github.com/Glentas/ostis-ui.git|cff70b12aeed6db6ecf46e50f34adfa61a942518"
)

for entry in "${repositories[@]}"; do
    IFS='|' read -r name url commit <<< "$entry"
    path="$UPSTREAM_ROOT/$name"

    if [[ ! -e "$path/.git" ]]; then
        if [[ -e "$path" ]]; then
            echo "Refusing to use a non-git directory: $path" >&2
            exit 1
        fi

        git clone --filter=blob:none --no-checkout "$url" "$path"
        git -C "$path" fetch --depth=1 origin "$commit"
        git -C "$path" checkout --detach "$commit"
    fi

    head="$(git -C "$path" rev-parse HEAD)"
    if [[ "$head" != "$commit" ]]; then
        echo "$name is at $head, expected $commit; refusing to overwrite it." >&2
        exit 1
    fi
done

APP_PATH="$UPSTREAM_ROOT/ostis-example-app"
git -C "$APP_PATH" submodule update --init --recursive

# SC-Web's language endpoint must return numeric SC addresses. The pinned
# server currently attempts to JSON-encode ScAddr objects directly, which
# raises a 500 once the demo KB includes its language set.
SC_WEB_API="$APP_PATH/interface/sc-web/server/handlers/api.py"
python3 - "$SC_WEB_API" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
source = path.read_text(encoding="utf-8")
original = "self.finish(json.dumps(langs))"
legacy = "self.finish(json.dumps([lang.value for lang in langs]))"
patched = "self.finish(json.dumps(list(dict.fromkeys(lang.value for lang in langs))))"

if original in source:
    source = source.replace(original, patched)
elif legacy in source:
    source = source.replace(legacy, patched)
elif patched not in source:
    raise SystemExit(f"Could not apply SC-Web language serialization fix to {path}")

path.write_text(source, encoding="utf-8")
PY

OSTIS_UI_PATH="$UPSTREAM_ROOT/ostis-ui"
copy_tree_contents \
    "$REPO_ROOT/integration/translator/ostis-ui" \
    "$OSTIS_UI_PATH"

TRANSLATOR_BUILD_CONTEXT="$UPSTREAM_ROOT/ostis-ui-build-context"
mkdir -p "$TRANSLATOR_BUILD_CONTEXT"
tar --exclude=.git --exclude=build --exclude=.venv \
    -cf - -C "$OSTIS_UI_PATH" . | tar -xf - -C "$TRANSLATOR_BUILD_CONTEXT"
cat > "$TRANSLATOR_BUILD_CONTEXT/.dockerignore" <<'EOF'
.git
build
.venv
cmake-build-*
EOF

WORKSPACE_ENV="$WORKSPACE_ROOT/.env"
if [[ ! -f "$WORKSPACE_ENV" ]]; then
    cp "$REPO_ROOT/.env.example" "$WORKSPACE_ENV"
    echo "Created $WORKSPACE_ENV from .env.example"
fi

KNOWLEDGE_BASE="$APP_PATH/knowledge-base"
DEMO_SOURCES="$KNOWLEDGE_BASE/demo_sources"

if [[ -e "$DEMO_SOURCES" ]]; then
    resolved_kb="$(realpath "$KNOWLEDGE_BASE")"
    resolved_demo="$(realpath "$DEMO_SOURCES")"

    case "$resolved_demo" in
        "$resolved_kb"/*) ;;
        *)
            echo "Refusing to clear demo sources outside knowledge-base: $resolved_demo" >&2
            exit 1
            ;;
    esac

    rm -rf -- "$resolved_demo"
fi

mkdir -p "$DEMO_SOURCES"

IMS_SOURCE="$KNOWLEDGE_BASE/ims.ostis.kb"
IMS_TARGET="$DEMO_SOURCES/ims.ostis.kb"

mkdir -p "$IMS_TARGET"
cp -f "$IMS_SOURCE/specification.scs" "$IMS_TARGET/"
copy_tree_contents "$IMS_SOURCE/ui" "$IMS_TARGET/ui"

# Include the standard SC-Web semantic-neighborhood command in the KB sources,
# and point the initial SC-Web view at the persisted interaction-event class.
SC_WEB_SOURCES="$DEMO_SOURCES/sc_web"
copy_tree_contents \
    "$IMS_SOURCE/ims/ostis_tech/lib_ostis/sectn_lib_of_reusable_comp_ui/ui_menu/search/authorized_users/without_context/find_full_semantic_square" \
    "$SC_WEB_SOURCES/view_full_neighborhood"
copy_tree_contents \
    "$IMS_SOURCE/ims/ostis_tech/lib_ostis/sectn_lib_reusable_comp_kpm/reusable_sc_agents/lib_c_agents/search_of_full_semantic_neighborhood" \
    "$SC_WEB_SOURCES/search_full_neighborhood"
cp -f "$REPO_ROOT/integration/sc-web/ui_adaptation_start.scs" \
    "$SC_WEB_SOURCES/ui_adaptation_start.scs"

for relative in \
    non_subject_domain_concepts \
    subject_domain_of_fixed_search_strategy_templates \
    subject_domain_of_scp_language \
    ui_menu
do
    copy_tree_contents "$KNOWLEDGE_BASE/$relative" "$DEMO_SOURCES/$relative"
done

# ui_editor_model: upstream ostis-example-app may not ship this tree.
# Prefer overlay from this repo; fall back to upstream path when present.
EDITOR_MODEL_DIR="$DEMO_SOURCES/ui_editor_model"
mkdir -p "$EDITOR_MODEL_DIR"
if [[ -d "$KNOWLEDGE_BASE/ui_editor_model" ]]; then
    copy_tree_contents "$KNOWLEDGE_BASE/ui_editor_model" "$EDITOR_MODEL_DIR"
fi
if [[ -d "$REPO_ROOT/integration/kb/overlay/ui_editor_model" ]]; then
    copy_tree_contents \
        "$REPO_ROOT/integration/kb/overlay/ui_editor_model" \
        "$EDITOR_MODEL_DIR"
elif [[ -f "$UPSTREAM_ROOT/ostis-ui-editor/docs/abstract_ui_model.scs" ]]; then
    cp -f "$UPSTREAM_ROOT/ostis-ui-editor/docs/abstract_ui_model.scs" \
        "$EDITOR_MODEL_DIR/abstract_ui_model.scs"
else
    echo "Required UI model sources are missing under integration/kb/overlay/ui_editor_model" >&2
    exit 1
fi

copy_tree_contents "$REPO_ROOT/sc" "$DEMO_SOURCES/ui_adaptation"

copy_tree_contents \
    "$REPO_ROOT/integration/kb/examples/subject_domain_of_python_tutor" \
    "$DEMO_SOURCES/examples/subject_domain_of_python_tutor"

if [[ -f "$REPO_ROOT/integration/kb/examples/editor_login_interface.scs" ]]; then
    mkdir -p "$DEMO_SOURCES/examples"
    cp -f "$REPO_ROOT/integration/kb/examples/editor_login_interface.scs" \
        "$DEMO_SOURCES/examples/editor_login_interface.scs"
fi

EDITOR_PATH="$UPSTREAM_ROOT/ostis-ui-editor"
bash "$REPO_ROOT/scripts/apply_editor_overlay.sh" "$EDITOR_PATH"

cp -f "$REPO_ROOT/docker/Dockerfile.editor" \
    "$EDITOR_PATH/Dockerfile.ui-adaptation"
cp -f "$REPO_ROOT/docker/Dockerfile.knowledge-base" \
    "$APP_PATH/Dockerfile.ui-adaptation"

echo "Container sources are ready."
echo "Next: docker compose --profile observability build"
echo "Then: docker compose run --rm knowledge-base build"
echo "Then: docker compose --profile observability up -d"
