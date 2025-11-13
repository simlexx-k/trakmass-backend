import base64
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx
from fastapi import (
    Body,
    Depends,
    FastAPI,
    HTTPException,
    Path,
    Query,
    Security,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import Column, JSON, func
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import Field, SQLModel, select

AUTH0_DOMAIN = os.environ.get("AUTH0_DOMAIN")
AUTH0_AUDIENCE = os.environ.get("AUTH0_AUDIENCE")
AUTH0_CLIENT_ID = os.environ.get("AUTH0_CLIENT_ID")
AUTH0_REDIRECT_URI = os.environ.get("AUTH0_REDIRECT_URI", "http://localhost:8009/auth/callback")
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+asyncpg://trak:trakpass@localhost:5432/trakmass"
)
JWKS_URL = (
    f"https://{AUTH0_DOMAIN}/.well-known/jwks.json" if AUTH0_DOMAIN else None
)
AUTH0_CLIENT_SECRET = os.environ.get("AUTH0_CLIENT_SECRET")
BACKEND_SESSION_SECRET = os.environ.get("BACKEND_SESSION_SECRET", "trakmass-dev-session")
BACKEND_SESSION_TTL = int(os.environ.get("BACKEND_SESSION_TTL", "3600"))
BASE_LOGIN_REDIRECT = os.environ.get("BACKEND_LOGIN_REDIRECT", "trakmass://auth")

pkce_store: Dict[str, Dict[str, Any]] = {}
session_store: Dict[str, Dict[str, Any]] = {}

security = HTTPBearer(auto_error=False)

app = FastAPI(
    title="TrakMass Sync API",
    description="FastAPI service for syncing tracked mass entries with remote storage.",
    version="0.2.0",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/auth/login")
async def auth_login(redirect: Optional[str] = Query(None)):
    client_redirect = redirect or BASE_LOGIN_REDIRECT
    if not (AUTH0_DOMAIN and AUTH0_CLIENT_ID and AUTH0_AUDIENCE):
        session_token = create_session_token(
            "local-user",
            {"name": "Local demo user", "email": "local@example.com"},
            "",
            client_redirect,
        )
        delimiter = "&" if "?" in client_redirect else "?"
        return RedirectResponse(f"{client_redirect}{delimiter}session_token={session_token}")
    state = secrets.token_urlsafe(16)
    verifier = generate_code_verifier()
    challenge = generate_code_challenge(verifier)
    pkce_store[state] = {
        "code_verifier": verifier,
        "client_redirect": client_redirect,
        "created": datetime.utcnow(),
    }
    url = encode_auth_url(state, challenge)
    return RedirectResponse(url)


@app.get("/auth/callback")
async def auth_callback(code: Optional[str] = Query(None), state: Optional[str] = Query(None)):
    if not code or not state:
        return RedirectResponse(BASE_LOGIN_REDIRECT)
    pkce_data = pkce_store.pop(state, None)
    if not pkce_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid state")
    payload = {
        "grant_type": "authorization_code",
        "client_id": AUTH0_CLIENT_ID,
        "code": code,
        "redirect_uri": AUTH0_REDIRECT_URI,
        "code_verifier": pkce_data["code_verifier"],
    }
    if AUTH0_CLIENT_SECRET:
        payload["client_secret"] = AUTH0_CLIENT_SECRET
    async with httpx.AsyncClient(timeout=10) as client:
        token_resp = await client.post(
            f"https://{AUTH0_DOMAIN}/oauth/token",
            json=payload,
            headers={"Content-Type": "application/json"},
        )
    if token_resp.status_code != 200:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token exchange failed")
    token_data = token_resp.json()
    id_token = token_data.get("id_token")
    access_token = token_data.get("access_token")
    if not id_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing id_token")
    jwks = await get_jwks()
    header = jwt.get_unverified_header(id_token)
    key = next((k for k in jwks.get("keys", []) if k.get("kid") == header.get("kid")), None)
    if not key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token header")
    claims = jwt.decode(
        id_token,
        key,
        algorithms=["RS256"],
        audience=AUTH0_CLIENT_ID or AUTH0_AUDIENCE,
        issuer=f"https://{AUTH0_DOMAIN}/",
    )
    sub = claims.get("sub")
    if not sub:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing sub claim")
    session_token = create_session_token(sub, claims, access_token, pkce_data["client_redirect"])
    redirect_url = pkce_data["client_redirect"]
    delimiter = "&" if "?" in redirect_url else "?"
    target = f"{redirect_url}{delimiter}session_token={session_token}"
    return RedirectResponse(target)


@app.get("/auth/me")
async def auth_me(credentials: HTTPAuthorizationCredentials = Depends(security)):
    session = get_session_from_token(credentials.credentials if credentials else None)
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="No active session")
    return {
        "sub": session["sub"],
        "name": session.get("name"),
        "email": session.get("email"),
        "expires": session["expires"].isoformat(),
    }
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

engine: AsyncEngine = create_async_engine(DATABASE_URL, echo=False, future=True)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class MassEntry(SQLModel, table=True):
    id: str = Field(primary_key=True)
    user_id: str = Field(index=True)
    profile_id: str = Field(index=True)
    mass: float
    unit: str
    note: Optional[str] = Field(default=None)
    tags: Optional[List[str]] = Field(default=None, sa_column=Column(JSON))
    logged_at: datetime
    status: str
    created_at: datetime
    updated_at: datetime


class MassEntryPayload(SQLModel):
    id: str
    profileId: str
    mass: float
    unit: str
    note: Optional[str] = None
    tags: Optional[List[str]] = None
    loggedAt: str
    status: str
    createdAt: str
    updatedAt: str
    userId: Optional[str] = None

    class Config:
        orm_mode = True


class MassEntryUpdate(SQLModel):
    mass: Optional[float] = None
    unit: Optional[str] = None
    note: Optional[str] = None
    tags: Optional[List[str]] = None
    loggedAt: Optional[str] = None
    status: Optional[str] = None
    updatedAt: Optional[str] = None


class SyncResponse(SQLModel):
    status: str
    id: Optional[str] = None
    message: Optional[str] = None


jwks_cache: Dict[str, Dict[str, Any]] = {}


def iso_to_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def generate_code_verifier(length: int = 64) -> str:
    return secrets.token_urlsafe(length)


def generate_code_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode("ascii")


def create_session_token(sub: str, claims: Dict[str, Any], access_token: str, redirect: str) -> str:
    token = secrets.token_urlsafe(32)
    expires = datetime.utcnow() + timedelta(seconds=BACKEND_SESSION_TTL)
    session_store[token] = {
        "sub": sub,
        "name": claims.get("name"),
        "email": claims.get("email"),
        "expires": expires,
        "access_token": access_token,
        "redirect": redirect,
    }
    return token


def get_session_from_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    session = session_store.get(token)
    if not session:
        return None
    if session["expires"] < datetime.utcnow():
        session_store.pop(token, None)
        return None
    return session


def encode_auth_url(state: str, code_challenge: str) -> str:
    auth_url = f"https://{AUTH0_DOMAIN}/authorize"
    params = {
        "client_id": AUTH0_CLIENT_ID,
        "response_type": "code",
        "scope": "openid profile email",
        "redirect_uri": AUTH0_REDIRECT_URI,
        "state": state,
        "audience": AUTH0_AUDIENCE,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{auth_url}?{urlencode(params)}"

async def get_jwks() -> Dict[str, Any]:
    if not JWKS_URL:
        return {}
    if "jwks" in jwks_cache:
        return jwks_cache["jwks"]
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(JWKS_URL)
        resp.raise_for_status()
        jwks = resp.json()
    jwks_cache["jwks"] = jwks
    return jwks


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> str:
    session = get_session_from_token(credentials.credentials if credentials else None)
    if session:
        return session["sub"]
    if not AUTH0_DOMAIN or not AUTH0_AUDIENCE:
        return "local-user"
    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authorization required")
    jwks = await get_jwks()
    token = credentials.credentials
    try:
        header = jwt.get_unverified_header(token)
    except JWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    key = next((k for k in jwks.get("keys", []) if k.get("kid") == header.get("kid")), None)
    if not key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token header")
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=AUTH0_AUDIENCE,
            issuer=f"https://{AUTH0_DOMAIN}/",
        )
    except JWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    return claims.get("sub", "unknown-user")


def entry_to_payload(entry: MassEntry) -> MassEntryPayload:
    return MassEntryPayload(
        id=entry.id,
        profileId=entry.profile_id,
        userId=entry.user_id,
        mass=entry.mass,
        unit=entry.unit,
        note=entry.note,
        tags=entry.tags,
        loggedAt=entry.logged_at.isoformat(),
        status=entry.status,
        createdAt=entry.created_at.isoformat(),
        updatedAt=entry.updated_at.isoformat(),
    )


async def get_session() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


@app.on_event("startup")
async def on_startup():
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    if JWKS_URL:
        await get_jwks()


@app.get("/", response_model=Dict[str, Any], include_in_schema=False)
async def index(session: AsyncSession = Depends(get_session)):
    result = await session.execute(select(func.count()).select_from(MassEntry))
    total = result.scalar_one()
    return {"status": "ready", "entries": total}


@app.get("/v1/mass", response_model=List[MassEntryPayload])
async def list_entries(
    since: Optional[str] = None,
    current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    stmt = select(MassEntry).where(MassEntry.user_id == current_user)
    if since:
        since_dt = iso_to_datetime(since)
        stmt = stmt.where(MassEntry.updated_at >= since_dt)
    stmt = stmt.order_by(MassEntry.updated_at.desc()).limit(500)
    result = await session.execute(stmt)
    entries = result.scalars().all()
    return [entry_to_payload(entry) for entry in entries]


@app.post("/v1/mass", response_model=SyncResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_entry(
    payload: MassEntryPayload,
    current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    existing = await session.get(MassEntry, payload.id)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Entry {payload.id} already exists",
        )
    entry = MassEntry(
        id=payload.id,
        user_id=current_user,
        profile_id=payload.profileId,
        mass=payload.mass,
        unit=payload.unit,
        note=payload.note,
        tags=payload.tags,
        logged_at=iso_to_datetime(payload.loggedAt),
        status=payload.status,
        created_at=iso_to_datetime(payload.createdAt),
        updated_at=iso_to_datetime(payload.updatedAt),
    )
    session.add(entry)
    await session.commit()
    return SyncResponse(status="queued", id=entry.id)


@app.patch("/v1/mass/{entry_id}", response_model=SyncResponse)
async def update_entry(
    entry_id: str = Path(..., description="ID of the mass entry to update"),
    payload: MassEntryUpdate = Body(...),
    current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    entry = await session.get(MassEntry, entry_id)
    if not entry or entry.user_id != current_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")
    update_data = payload.dict(exclude_unset=True)
    if "loggedAt" in update_data:
        update_data["logged_at"] = iso_to_datetime(update_data.pop("loggedAt"))
    if "updatedAt" in update_data:
        update_data["updated_at"] = iso_to_datetime(update_data.pop("updatedAt"))
    for field, value in update_data.items():
        setattr(entry, field if field != "profileId" else "profile_id", value)
    entry.updated_at = datetime.utcnow()
    session.add(entry)
    await session.commit()
    await session.refresh(entry)
    return SyncResponse(status="updated", id=entry.id)


@app.delete("/v1/mass/{entry_id}", response_model=SyncResponse)
async def delete_entry(
    entry_id: str = Path(..., description="ID of the mass entry to delete"),
    current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    entry = await session.get(MassEntry, entry_id)
    if not entry or entry.user_id != current_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")
    await session.delete(entry)
    await session.commit()
    return SyncResponse(status="deleted", id=entry_id)
