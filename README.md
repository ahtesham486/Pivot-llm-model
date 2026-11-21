> Engine expansion in progress: [current API mapping](docs/ENGINE-API.md), [all 144 roadmap contracts and remaining work](docs/FEATURE-TRACEABILITY.md), and [Postman templates](postman/Pivot-Engine.postman_collection.json). This repository is not yet certified as a complete 144-feature production engine.

# Instagram Creator Audit backend

Async FastAPI REST API for Instagram Login, public creator/influencer analysis, a seven-step audit, three structured ready-to-shoot ideas, and per-user memory. Redis handles ARQ jobs, rate limits, OAuth nonces and distributed locks; PostgreSQL holds durable state and normalized scrape caches. The local Flutter frontend is in the separate `frontend/` checkout; see [local web setup](docs/FRONTEND-LOCAL-SETUP.md) for the Stage 0–3 and Daily 3 integration.

## Quick start

Requires Docker Desktop with its engine running. For development without containers, use Python 3.12+ plus PostgreSQL 16 with pgvector and Redis 7. The Docker image and CI use Python 3.12.

```sh
python -m venv .venv
# Windows PowerShell:
.venv/Scripts/Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m scripts.init_env
# Edit .env with the service credentials listed below.
docker compose up --build -d
```

The `migrate` service applies Alembic before API/worker startup. Open [Swagger UI](http://localhost:8000/docs), [ReDoc](http://localhost:8000/redoc), [health](http://localhost:8000/health) and [readiness](http://localhost:8000/ready). Set `FRONTEND_URL` to the frontend origin(s) without a trailing slash. Comma-separate multiple (e.g. `http://localhost:5000,https://your-app.web.app`) so local and live frontends both work; OAuth returns to the Origin that started Connect. The initial image download can take longer than ten minutes on a slow connection.

For a host development server, start only infrastructure, then migrate and run two terminals:

```sh
docker compose up -d postgres redis
alembic upgrade head
uvicorn app.main:app --reload --no-access-log
# second terminal:
arq app.workers.jobs.WorkerSettings
```

Do not enable access logging of OAuth callback query strings in your reverse proxy: they contain authorization codes and state. Run the API behind HTTPS in production; the supplied Compose file is a local-development configuration.

## Credentials to fill

The local initializer generates `APP_SECRET_KEY` and `FERNET_KEY` without printing them. Keep the Fernet key stable or existing Instagram tokens become unreadable. `.env` is ignored by Git and excluded from Docker build context.

| Variable | Value you supply |
| --- | --- |
| `META_APP_ID` | Instagram app ID from Meta's Instagram Login setup |
| `META_APP_SECRET` | Its corresponding app secret |
| `META_REDIRECT_URI` | Exact HTTPS callback registered with Meta |
| `APIFY_TOKEN` | Apify API token with actor execution access |
| `OPENROUTER_API_KEY` | Your replacement OpenRouter key |
| `FRONTEND_URL` | OAuth return origin(s), comma-separated, e.g. `http://localhost:5000,https://app.web.app` |
| `CORS_ORIGINS` | Browser CORS allowlist; `*` allows all origins (recommended while integrating). Empty = same as `FRONTEND_URL` |
| `PUBLIC_API_URL` | Public backend origin used for deletion status links |
| `DATABASE_URL` | Host PostgreSQL async URL; Compose overrides it internally |
| `REDIS_URL` | Host Redis URL; Compose overrides it internally |
| `APP_SECRET_KEY`, `FERNET_KEY` | Generated locally; use your secret manager for deployment |
| `POSTGRES_PASSWORD` | Local default is `audit`; replace for deployment |

The key pasted into chat was not copied into source, commits or `.env`; rotate it and put the replacement in `OPENROUTER_API_KEY`. Any app secret exposed in a screenshot should also be rotated before production.

`MODEL_ANALYSIS`, `MODEL_AUDIT`, and `MODEL_MEMORY` default to your requested `nvidia/nemotron-3-ultra-550b-a55b:free`. Availability and provider JSON-mode behavior are not guaranteed; change these variables if a provider rejects the model. `MODEL_EMBEDDING` is separate; embeddings are off by default. All tuning variables appear in [.env.example](.env.example).

## Instagram OAuth locally

1. Run an HTTPS tunnel, for example `ngrok http 8000` or `cloudflared tunnel --url http://localhost:8000`.
2. Set `PUBLIC_API_URL=https://your-tunnel-host` and `META_REDIRECT_URI=https://your-tunnel-host/api/v1/instagram/callback`. Register that exact redirect in the Instagram business login settings and restart the API.
3. Register/login through this API. Call authenticated `GET /api/v1/instagram/connect` and navigate the browser to `authorization_url`.
4. In Meta development mode, use an accepted Instagram Tester account. Only Business/Creator accounts can connect. No Facebook Page or messaging scope is requested.
5. Register Meta callbacks at `/api/v1/instagram/deauthorize` and `/api/v1/instagram/data-deletion`. They accept a form `signed_request`. Webhooks are intentionally not implemented in v1.

After OAuth, the browser redirects to your frontend's `/connect/success` or `/connect/error?reason=CODE`. No API access token or Instagram token is placed in that redirect.

## Frontend and API

See [docs/API.md](docs/API.md) for the integration sequence, examples, error codes, SSE and exports. [openapi.json](openapi.json) is the checked-in contract. Regenerate it with `python -m scripts.export_openapi` after changing routes or schemas.

## Validation

```sh
pytest -q
ruff check .
mypy app
alembic upgrade head
alembic check
```

Tests use SQLite with foreign keys enabled, fakeredis, a fake Apify SDK and mocked Instagram/OpenRouter. The end-to-end audit test runs every worker step, verifies persisted output and replays a completed step. CI additionally starts PostgreSQL/pgvector and Redis, migrates, checks schema drift, runs a real ARQ job, and tests vector retrieval. To run the infrastructure test locally, set `TEST_DATABASE_URL` to a **dedicated test database** that has been migrated and point `REDIS_URL` to a test Redis instance.

See [docs/VALIDATION.md](docs/VALIDATION.md) for the actual checks run in this workspace, and [docs/DECISIONS.md](docs/DECISIONS.md) for tradeoffs and operational limits. No real Instagram authorization, paid Apify execution, or OpenRouter generation was performed during implementation.
