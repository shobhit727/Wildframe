# Production readiness matrix

`scripts/readiness/matrix.py` introspects the repo and writes
`docs/PRODUCTION_READINESS.md` (with the coverage marker grammar) and
`docs/production_readiness.json`.

## Where to read it

- Locally: `python scripts/readiness/matrix.py` (needs full git history).
- CI: the `production-readiness` artifact of the route contract job.

## Why it is not committed

Every merge changed the generated files, so every other open PR conflicted and
had to be regenerated. They are now ignored by git.

## The ratchet

`tests/contract/test_production_readiness.py` generates the matrix for your tree
and for the merge base with `origin/main` (the previous commit on main), and fails
if any column has more empty cells. Both sides use the fix commits of the base, so
your own `fix:` commit is not counted against your PR; it appears in the matrix
after merge. Exemptions: `docs/readiness_exempt.yaml`.
