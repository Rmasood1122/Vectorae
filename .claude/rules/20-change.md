# Change-control rules (loaded every session)

Mirrored line-for-line in `/.clauderules`.

- R-C1 MUST solve only the stated requirement. Problems found on the way are reported in the evidence package ("out-of-scope discoveries"), not fixed in passing.
- R-C2 MUST keep a PR under 800 changed lines, excluding lockfiles, generated files (`docs/api/ROUTES.generated.md`, the generated section of `API_CONTRACTS.md`) and fixtures; over 400 lines needs a "Why one PR" paragraph. Split otherwise.
- R-C3 MUST NOT add, remove or bump a dependency without the user's approval in this session. When approved: Python bounds identical in `requirements.txt` and `pyproject.toml` (`tests/test_dependency_pins.py`), `requirements.lock` or `frontend/package-lock.json` updated, license stated in the PR.
- R-C4 MUST filter every query on a tenant-owned table by the owner, and answer another tenant's id with 404. No ad-hoc `db.get(Model, id)` on tenant data without an ownership check.
- R-C5 MUST change the schema only through a new Alembic migration with a working `downgrade()`; MUST keep exactly one head; MUST NOT edit a migration that is already on `master`.
- R-C6 MUST ship a feature's spec (`docs/features/*.md`) and its code in the same PR (DECISIONS FEATURE-SPECS).
- R-C7 MUST run `python3 scripts/agent/api_inventory.py` after adding, removing or re-securing a route, and add any new error code to `ERRORS.md` in the same PR.
- R-C8 MUST use only the name "Vectorae" in user-visible text. Enforced: `scripts/gate/brand_lint.py`.
- R-C9 MUST inspect the repository before modifying it: open the file, the model and the test you are about to change. Never assume a path, schema, enum value or function signature.
