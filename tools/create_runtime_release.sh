#!/usr/bin/env bash
# Build an immutable, non-editable runtime from a committed repository revision.
# The resulting directory is safe to use as a formal cron target.
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "usage: $0 VERSION [GIT_REF]" >&2
    exit 2
fi

VERSION="$1"
REF="${2:-HEAD}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
RELEASE_ROOT="${SAA_RELEASE_ROOT:-$HOME/.short-alpha-admission/releases}"
TARGET="$RELEASE_ROOT/$VERSION"
BOOTSTRAP_PYTHON="${SAA_BOOTSTRAP_PYTHON:-$PROJECT/.venv/bin/python}"

if [ ! -x "$BOOTSTRAP_PYTHON" ]; then
    echo "bootstrap Python is not executable: $BOOTSTRAP_PYTHON" >&2
    echo "set SAA_BOOTSTRAP_PYTHON explicitly or create $PROJECT/.venv" >&2
    exit 2
fi
"$BOOTSTRAP_PYTHON" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("runtime release requires Python 3.10 or newer")
PY

SHA="$(git -C "$PROJECT" rev-parse --verify "$REF^{commit}")"
DECLARED_VERSION="$(git -C "$PROJECT" show "$SHA:pyproject.toml" | sed -n 's/^version = "\([^"]*\)"$/\1/p' | head -1)"
if [ "$DECLARED_VERSION" != "$VERSION" ]; then
    echo "ref $SHA declares version '$DECLARED_VERSION', expected '$VERSION'" >&2
    exit 2
fi
if [ -e "$TARGET" ]; then
    echo "release directory already exists: $TARGET" >&2
    exit 2
fi

mkdir -p "$RELEASE_ROOT"
STAGING="$(mktemp -d "$RELEASE_ROOT/.${VERSION}.staging.XXXXXX")"
cleanup() { rm -rf "$STAGING"; }
trap cleanup EXIT

mkdir -p "$STAGING/source"
git -C "$PROJECT" archive "$SHA" | tar -x -C "$STAGING/source"
"$BOOTSTRAP_PYTHON" -m venv "$STAGING/venv"
"$STAGING/venv/bin/python" -m pip install --disable-pip-version-check --no-input --no-cache-dir \
    "$STAGING/source" "$STAGING/source/extensions[ops]"

SOURCE_HASH="$(shasum -a 256 "$STAGING/source/ops/bin/daily_paper_pipeline.sh" | awk '{print $1}')"
cat > "$STAGING/release-manifest.json" <<EOF
{
  "release_version": "$VERSION",
  "git_commit": "$SHA",
  "pipeline_sha256": "$SOURCE_HASH",
  "install_mode": "non-editable",
  "created_at_utc": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
EOF

"$STAGING/venv/bin/python" - <<PY
import importlib.metadata as metadata
import short_alpha_admission
assert metadata.version("short-alpha-admission") == "$VERSION"
assert short_alpha_admission.__version__ == "$VERSION"
assert "/source/src/" not in short_alpha_admission.__file__
PY

mv "$STAGING" "$TARGET"
trap - EXIT

# The venv was created under a staging path.  Moving a venv leaves generated
# console-script shebangs pointing at that old path, so reinstall the local
# package from the final immutable source directory after the move.  Runtime
# jobs call venv/bin/python directly, but the public CLI must work too.
"$TARGET/venv/bin/python" -m pip install --disable-pip-version-check --no-input --no-cache-dir --no-deps --force-reinstall \
    "$TARGET/source" "$TARGET/source/extensions"

"$TARGET/venv/bin/python" - <<PY
import importlib.metadata as metadata
import short_alpha_admission
assert metadata.version("short-alpha-admission") == "$VERSION"
assert metadata.version("short-alpha-admission-extensions")
assert short_alpha_admission.__version__ == "$VERSION"
assert "/source/src/" not in short_alpha_admission.__file__
PY
CLI_VERSION="$("$TARGET/venv/bin/short-alpha-admission" --version)"
if [ "$CLI_VERSION" != "short-alpha-admission $VERSION" ]; then
    echo "runtime CLI reports '$CLI_VERSION', expected 'short-alpha-admission $VERSION'" >&2
    exit 2
fi
"$TARGET/venv/bin/short-alpha-admission" --project-root "$TARGET/source" data-refresh --help >/dev/null
echo "$TARGET"
