# TrakMass Sync API

This lightweight FastAPI service implements the `/v1/mass` sync endpoint that the Expo app hits when it uploads local mutations.

## Endpoints
- `POST /v1/mass` – create a mass entry. Returns `202 Accepted`.
- `PATCH /v1/mass/{entry_id}` – update an existing entry (any subset of fields can be provided).
- `DELETE /v1/mass/{entry_id}` – remove an entry from the store.

Every response returns a small `{ status, id?, message? }` object. The in-memory store persists for the container’s lifetime, so you can inspect state by curling `/` for metadata during development.

## Running locally

```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Then point `EXPO_PUBLIC_SYNC_ENDPOINT` at `http://localhost:8000/v1/mass`.

## Docker

```bash
docker compose up --build
```

The FastAPI service listens on port `8000`. `docker compose logs -f sync-api` shows request activity.
