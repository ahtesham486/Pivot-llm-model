# Validation performed

Workspace validation on 2026-10-26:

| Check | Result |
| --- | --- |
| `pytest -q` | **18 passed, 1 skipped** |
| `ruff check .` | Passed |
| `mypy app` | Passed, 32 source files |
| `python -m scripts.export_openapi` | Generated checked-in contract |
| `alembic upgrade head --sql` | Passed; frozen schema SQL in `migration-preview.sql` |
| `docker compose config --quiet` | Passed |
| Real PostgreSQL/pgvector + Redis/ARQ test | Skipped locally: Docker engine unavailable |
| Real Instagram OAuth / token refresh | Not exercised; HTTP calls mocked |
| Paid Apify actors | Not executed; SDK fake tested, real public input schema fetched |
| Live OpenRouter model | Not called; mocked structured generation/repair tested |

Local interpreter: Python 3.13.7 on Windows. Docker and CI target Python 3.12. Windows asyncio could not create its local socket pair inside the sandbox; tests passed outside the sandbox with local loopback access. The tests make no live provider calls.

Coverage includes deterministic metrics and missing counts, normalized transcript/CDN filtering, Apify cache hits and cost parameters, private profile rejection, Instagram token exchange/professional account validation, signed callback verification and derived-data deletion, one-time OAuth state, JWT refresh rotation, input redaction, tenant isolation, account cascade deletion, rate limiting, queue recovery, cancellation, user memory edits/summary rebuild, OpenRouter reasoning continuity/authentication during repair, and the full seven-step audit with questionnaire pause/resume and partial influencer failure.

CI is configured to apply and check migrations, run real pgvector retrieval and a real Redis/ARQ job, then verify the exported OpenAPI has no drift. That CI workflow has not been run from this workspace; it requires pushing the repository to a GitHub remote.

One SDK deprecation warning is emitted by Apify Client 2.x's `apify-shared` dependency. See `DECISIONS.md` before migrating to Client 3.x.
