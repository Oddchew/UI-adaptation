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

previous_overlay_matches() {
    local relative="$1"
    local destination="$2"
    local revision
    while IFS= read -r revision; do
        if git -C "$REPO_ROOT" show "$revision:integration/editor/overrides/$relative" 2>/dev/null |
            cmp -s - "$destination"; then
            return 0
        fi
    done < <(git -C "$REPO_ROOT" rev-list HEAD -- "integration/editor/overrides/$relative")
    return 1
}

for file in "${OVERLAY_FILES[@]}"; do
    relative="${file#"$OVERLAY_ROOT"/}"
    destination="$EDITOR_SRC/$relative"
    [[ -f "$destination" ]] && cmp -s "$file" "$destination" && continue
    [[ "$FORCE" == "1" ]] && continue
    if [[ -n "$(git -C "$EDITOR_ROOT" status --porcelain -- "client/src/$relative")" ]] &&
        ! previous_overlay_matches "$relative" "$destination"; then
        echo "Overlay target has local edits outside committed overlay versions: client/src/$relative" >&2
        echo "Review it first, or rerun with --force to replace it." >&2
        exit 1
    fi
done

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
