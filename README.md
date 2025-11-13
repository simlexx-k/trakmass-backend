# TrakMass Sync API

This lightweight FastAPI service implements the `/v1/mass` sync endpoint that the Expo app hits when it uploads local mutations.

## Endpoints
- `POST /v1/mass` – create a mass entry. Returns `202 Accepted`.
- `PATCH /v1/mass/{entry_id}` – update an existing entry (any subset of fields can be provided).
- `DELETE /v1/mass/{entry_id}` – remove an entry from the store.

Every response returns a small `{ status, id?, message? }` object. The in-memory store persists for the container’s lifetime, so you can inspect state by curling `/` for metadata during development.

## Running locally

```bash
cd trakmass-backend
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8009
```

Then point `EXPO_PUBLIC_SYNC_ENDPOINT` at `http://localhost:8009/v1/mass`.

## Docker

```bash
docker compose up --build
```

The compose file now launches Postgres + pgAdmin alongside the sync API:

* **Postgres** – credentials `trak`/`trakpass`, database `trakmass`. The FastAPI container reads `DATABASE_URL=postgres://trak:trakpass@postgres:5432/trakmass`.
* **pgAdmin** – exposed on http://localhost:5050 (admin@trakmass.local / admin123).
* **sync-api** – rebuilds the FastAPI image and waits for Postgres before serving on port `8009`. `docker compose logs -f sync-api` logs incoming sync payloads.

## Auth0 flow

1. Set up Auth0 with an API whose identifier is `https://trakmass-sync`.
2. Configure your Auth0 Application with Allowed Callback URLs that include `http://localhost:8009/auth/callback` plus the URI you plan to use from Expo (look for the console log `Auth redirect URI`).
3. Copy `trakmass-backend/.env.sample` to `.env` and fill in all Auth0 fields (`AUTH0_DOMAIN`, `AUTH0_CLIENT_ID`, `AUTH0_AUDIENCE`, `AUTH0_REDIRECT_URI`) plus `BACKEND_SESSION_SECRET`/`BACKEND_LOGIN_REDIRECT` and `DATABASE_URL`.
4. Rebuild the Docker stack so the new env values and the `/auth/login`, `/auth/callback`, `/auth/me` routes are active. The backend issues short-lived session tokens that Expo uses for every sync request.
