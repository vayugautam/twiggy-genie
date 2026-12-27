import os
import secrets
import time
from contextlib import asynccontextmanager
from typing import Literal
from uuid import uuid4

import jwt
from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from database import dishes, engine, initialize, restaurants, users

secret = os.getenv("JWT_SECRET_KEY") or secrets.token_urlsafe(48)
if len(secret) < 32:
    raise RuntimeError("Set a strong JWT_SECRET_KEY of at least 32 characters")
passwords = PasswordHash.recommended()


@asynccontextmanager
async def lifespan(app):
    initialize()
    try:
        async with genie.lifespan(app):
            yield
    finally:
        engine.dispose()


app = FastAPI(title="Twiggy Commerce", lifespan=lifespan)
City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
Diet = Literal["veg", "jain", "eggetarian", "nonveg"]


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: City = "Bengaluru"
    address: str | None = Field(None, max_length=500)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    diet: Diet = "veg"
    allergens: list[Literal["peanut", "tree_nut", "egg", "dairy", "gluten", "soy", "shellfish"]] = []
    budget: int = Field(500, gt=0)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize(cls, value):
        if isinstance(value, list):
            return [str(a).strip().lower().replace(" ", "_").removesuffix("s") for a in value]
        return value


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class Signup(Credentials):
    profile: Preferences = Field(default_factory=Preferences)


def token(uid, ttl=3600):
    encoded = jwt.encode({"sub": uid, "exp": int(time.time()) + ttl}, secret, algorithm="HS256")
    return {"token": encoded, "access_token": encoded, "token_type": "bearer", "expires_in": ttl}


def current(auth: HTTPAuthorizationCredentials = Depends(HTTPBearer())):
    try:
        uid = jwt.decode(auth.credentials, secret, algorithms=["HS256"],
                         options={"require": ["sub", "exp"]})["sub"]
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Invalid or expired token")
    with engine.connect() as db:
        row = db.execute(select(users.c.id, users.c.profile).where(users.c.id == uid)).first()
    if not row:
        raise HTTPException(401, "Unknown account")
    return row


@app.get("/health")
def health(response: Response):
    with engine.connect() as db:
        db.execute(select(1))
    if revision := os.getenv("RENDER_GIT_COMMIT"):
        response.headers["X-Twiggy-Revision"] = revision
    return {"status": "ok"}


@app.post("/api/auth/signup", status_code=201)
def signup(body: Signup):
    uid = str(uuid4())
    try:
        with engine.begin() as db:
            db.execute(users.insert().values(id=uid, email=body.email.lower(),
                       password_hash=passwords.hash(body.password), profile=body.profile.model_dump()))
    except IntegrityError:
        raise HTTPException(409, "Email already registered")
    return token(uid)


@app.post("/api/auth/login")
def login(body: Credentials):
    with engine.connect() as db:
        row = db.execute(select(users).where(users.c.email == body.email.lower())).first()
    if not row or not passwords.verify(body.password, row.password_hash):
        raise HTTPException(401, "Invalid credentials")
    return token(row.id)


@app.post("/api/eval/token")
def evaluator(body: Preferences):
    uid = str(uuid4())
    with engine.begin() as db:
        db.execute(users.insert().values(id=uid, profile=body.model_dump()))
    return {"token": token(uid, 1800)["token"]}


@app.get("/api/profile")
def profile(user=Depends(current)):
    return user.profile


@app.patch("/api/profile")
def update(body: Preferences, user=Depends(current)):
    with engine.begin() as db:
        old = db.scalar(select(users.c.profile).where(users.c.id == user.id).with_for_update())
        merged = old | body.model_dump(exclude_unset=True)
        if old["city"] != merged["city"]:
            carts = commerce.carts
            state = db.scalar(select(carts.c.state).where(carts.c.uid == user.id))
            if state:
                # Keep a separate bag per city, never carry over a checkout approval.
                saved = state.get("saved_by_city", {})
                saved[old["city"]] = {k: state[k] for k in ("lines", "constraints")}
                active = saved.pop(merged["city"], {"lines": {}, "constraints": {}})
                active.update(saved_by_city=saved, version=state["version"] + 1)
                db.execute(carts.update().where(carts.c.uid == user.id).values(state=active))
        db.execute(users.update().where(users.c.id == user.id).values(profile=merged))
    return merged


def public(row):
    return {k: v for k, v in row.items() if k != "description"}


@app.get("/api/restaurants")
def search(q: str = "", city: City | None = None, cuisine: str | None = None,
           min_rating: float | None = Query(None, ge=0, le=5),
           open_only: bool = True, user=Depends(current)):
    with engine.connect() as db:
        rows = db.scalars(select(restaurants.c.data).where(
            restaurants.c.city == (city or user.profile["city"])).order_by(restaurants.c.id))
        return [public(r) for r in rows if (r["is_open"] or not open_only)
                and (min_rating is None or r["rating"] >= min_rating)
                and (not cuisine or cuisine.casefold() in r["cuisine"].casefold())
                and q.casefold() in (r["name"] + " " + r["cuisine"]).casefold()]


def lookup(rid):
    with engine.connect() as db:
        row = db.scalar(select(restaurants.c.data).where(restaurants.c.id == rid))
    if not row:
        raise HTTPException(404, "Unknown restaurant")
    return public(row)


@app.get("/api/restaurants/{rid}")
def detail(rid: str, user=Depends(current)):
    return lookup(rid)


@app.get("/api/restaurants/{rid}/menu")
def menu(rid: str, q: str = "", max_price: int | None = None, user=Depends(current)):
    lookup(rid)
    p = user.profile
    allowed = {"jain": ["veg"], "veg": ["veg"], "eggetarian": ["veg", "egg"],
               "nonveg": ["veg", "egg", "nonveg"]}[p["diet"]]
    with engine.connect() as db:
        rows = db.scalars(select(dishes.c.data).where(
            dishes.c.restaurant_id == rid).order_by(dishes.c.id))
        return [d for d in rows if d["veg_type"] in allowed
                and (p["diet"] != "jain" or d["jain_friendly"])
                and not set(p["allergens"]).intersection(d["allergens"])
                and (max_price is None or d["price"] <= max_price)
                and q.casefold() in d["name"].casefold()]


# Route modules use the authentication dependency defined above.
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import commerce
import genie
import pipeline

app.include_router(commerce.router)
app.include_router(pipeline.router)
app.add_route("/mcp", genie.endpoint, methods=["POST", "GET", "DELETE"])
app.mount("/static", StaticFiles(directory="static", check_dir=False))


@app.get("/", include_in_schema=False)
def home():
    return FileResponse("static/index.html")
