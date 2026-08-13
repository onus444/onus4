#!/bin/bash
# onus4 SessionStart hook.
#
# Two jobs, both learned the hard way:
#   1. Never let a session reason about a STALE tree. A cloud container clones
#      once at start and never updates itself; a checkout can sit dozens of
#      commits behind origin/main while looking perfectly healthy. That is how a
#      whole sport (WNBA, as niches/basketball) was once reported "not in this
#      repo" — it existed on main the entire time.
#   2. Make the test suite runnable before anyone tries to run it.
#
# Deliberately NOT `set -e`: a sync or install problem must WARN, never abort
# the session.
set -uo pipefail

cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0

echo "─── onus4 session start ──────────────────────────────────"

# ---------------------------------------------------------------- 1. freshness
if git rev-parse --git-dir >/dev/null 2>&1; then
  git fetch --quiet --prune origin 2>/dev/null \
    || echo "⚠️  git fetch failed (offline?) — the state below may be stale"

  BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
  if git rev-parse --verify --quiet origin/main >/dev/null 2>&1; then
    BEHIND="$(git rev-list --count HEAD..origin/main 2>/dev/null || echo 0)"
    AHEAD="$(git rev-list --count origin/main..HEAD 2>/dev/null || echo 0)"
    DIRTY="$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')"

    if [ "$BEHIND" -gt 0 ] && [ "$AHEAD" -eq 0 ] && [ "$DIRTY" -eq 0 ]; then
      # Pure fast-forward on a clean tree: just take the latest.
      git merge --ff-only --quiet origin/main 2>/dev/null \
        && echo "✅ synced '$BRANCH' to origin/main (was $BEHIND commit(s) behind)" \
        || echo "⚠️  could not fast-forward '$BRANCH' to origin/main"
    elif [ "$BEHIND" -gt 0 ]; then
      # Diverged or dirty — cannot auto-sync, so make it impossible to miss.
      echo ""
      echo "‼️  STALE CHECKOUT — do NOT trust this tree as current"
      echo "     branch ................. $BRANCH"
      echo "     behind origin/main ..... $BEHIND commit(s)"
      echo "     ahead of origin/main ... $AHEAD commit(s)"
      [ "$DIRTY" -gt 0 ] && echo "     uncommitted files ...... $DIRTY"
      echo ""
      echo "     origin/main is the deployed lineage. Code can EXIST there and"
      echo "     be absent here. Before concluding a file/feature/sport does not"
      echo "     exist, check origin/main:"
      echo "       git ls-tree -r --name-only origin/main | grep -i <thing>"
      echo "     Base new work on origin/main, not on this branch."
      echo ""
    else
      echo "✅ '$BRANCH' is current with origin/main"
    fi
  fi
fi

# ------------------------------------------------------------ 2. dependencies
# Cloud sessions start from a bare image; local devs have their own venv.
if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
  # Debian ships a cryptography pip cannot uninstall, which aborts the whole
  # requirements install. Put a satisfying version alongside it first.
  python -m pip install --quiet --ignore-installed "cryptography>=42.0" \
    >/dev/null 2>&1 || true
  if ! python -m pip install --quiet -r requirements.txt >/dev/null 2>&1; then
    echo "⚠️  full requirements install failed — installing the test deps directly"
    python -m pip install --quiet --ignore-installed \
      pytest fastapi starlette jinja2 httpx requests python-dotenv \
      >/dev/null 2>&1 || true
  fi

  if python -c "import pytest, fastapi, starlette, jinja2, httpx" 2>/dev/null; then
    echo "✅ test dependencies ready — run: python -m pytest -q"
  else
    echo "‼️  test dependencies INCOMPLETE — 'python -m pytest' will not run"
  fi

  # Tests and scripts import from the repo root.
  [ -n "${CLAUDE_ENV_FILE:-}" ] && echo 'export PYTHONPATH="."' >> "$CLAUDE_ENV_FILE"
fi

echo "──────────────────────────────────────────────────────────"
