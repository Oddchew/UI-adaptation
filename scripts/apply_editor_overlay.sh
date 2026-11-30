#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(realpath "$SCRIPT_DIR/..")"
EDITOR_REPOSITORY="${1:-$REPO_ROOT/../ostis-ui-editor}"
FORCE="${FORCE:-0}"

if [[ "${2:-}" == "--force" || "${1:-}" == "--force" ]]; then
    FORCE=1
fi

EDITOR_ROOT="$(realpath "$EDITOR_REPOSITORY")"
EDITOR_SRC="$EDITOR_ROOT/client/src"
OVERLAY_ROOT="$REPO_ROOT/integration/editor/overrides"

for required in \
    "$EDITOR_SRC/App.tsx" \
    "$EDITOR_SRC/editor/EditorShell.tsx" \
    "$EDITOR_SRC/editor/WorkArea.tsx" \
    "$EDITOR_SRC/model/useEditorSession.ts"
do
    [[ -f "$required" ]] || {
        echo "Unexpected editor layout; missing: $required" >&2
        exit 1
    }
done

[[ -d "$OVERLAY_ROOT" ]] || {
    echo "Overlay directory not found: $OVERLAY_ROOT" >&2
    exit 1
}

mapfile -d '' OVERLAY_FILES < <(find "$OVERLAY_ROOT" -type f -print0 | sort -z)

((${#OVERLAY_FILES[@]} > 0)) || {
    echo "No editor overlay files found." >&2
    exit 1
}

TARGET_PATHS=()
DIFFERING=()

for file in "${OVERLAY_FILES[@]}"; do
    relative="${file#"$OVERLAY_ROOT"/}"
    TARGET_PATHS+=("client/src/$relative")
    destination="$EDITOR_SRC/$relative"

    if [[ ! -f "$destination" ]] || ! cmp -s "$file" "$destination"; then
        DIFFERING+=("client/src/$relative")
    fi
done

mapfile -t DIRTY < <(git -C "$EDITOR_ROOT" status --porcelain -- "${TARGET_PATHS[@]}")

if ((${#DIRTY[@]} > 0 && ${#DIFFERING[@]} > 0)) && [[ "$FORCE" != "1" ]]; then
    echo "Overlay target files have local edits. Review them first." >&2
    echo "If you intentionally want to replace them, rerun with --force." >&2
    printf '%s\n' "${DIRTY[@]}" >&2
    exit 1
fi

for file in "${OVERLAY_FILES[@]}"; do
    relative="${file#"$OVERLAY_ROOT"/}"
    destination="$EDITOR_SRC/$relative"

    mkdir -p "$(dirname "$destination")"

    if [[ -f "$destination" ]] && cmp -s "$file" "$destination"; then
        continue
    fi

    cp -f -- "$file" "$destination"
    echo "Updated client/src/$relative"
done

echo "Editor integration overlay installed in $EDITOR_ROOT"
