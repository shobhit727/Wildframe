#!/usr/bin/env bash
# Bring a branch through lint after merging main:
#   git merge origin/main
#   bash scripts/ci/lint_after_merge.sh
# Resolve any conflict in other files between the two.
# Takes main's lists of old findings (never solve a conflict in them by hand),
# reports what your own change still has to fix, and records what you fixed.
# Leave the ceilings in tests/contract/test_lint_policy.py alone.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || exit 1
base="${1:-origin/main}"
git checkout "$base" -- scripts/ci/lint_baseline.json apps/web/eslint-suppressions.json || exit 1
rc=0
ruff check . || rc=1
black --check . || rc=1
python3 scripts/ci/lint_ratchet.py --update || rc=1
if ! git diff --quiet "$base" -- apps/web ':!apps/web/eslint-suppressions.json'; then
    (cd apps/web && npm run lint && npx eslint . --prune-suppressions) || rc=1
fi
if [ "$rc" -eq 0 ]; then
    echo "Lint passes. Commit the merge."
else
    echo "Fix what is listed above, then run this again."
fi
exit "$rc"
