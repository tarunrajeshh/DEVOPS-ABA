"""Room Availability Board API and web client."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from pathlib import Path

from bson import ObjectId
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware import Middleware
from fastapi.responses import HTMLResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError
from starlette.middleware.sessions import SessionMiddleware

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "room_board")
SESSION_SECRET = os.getenv("SESSION_SECRET", "local-room-board-secret-change-before-deploy")
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
ROOM_SEED = [
    {"name": "Aspen", "capacity": 16, "features": ["Video conferencing", "Display", "Whiteboard"]},
    {"name": "Birch", "capacity": 2, "features": ["Display"]},
    {"name": "Cedar", "capacity": 4, "features": ["Display", "Whiteboard"]},
    {"name": "Cypress", "capacity": 5, "features": ["Whiteboard", "Display"]},
    {"name": "Elm", "capacity": 6, "features": ["Video conferencing"]},
    {"name": "Juniper", "capacity": 20, "features": ["Video conferencing", "Display", "Conference phone"]},
    {"name": "Maple", "capacity": 8, "features": ["Video conferencing", "Display"]},
    {"name": "Oak", "capacity": 12, "features": ["Video conferencing", "Whiteboard", "Display"]},
    {"name": "Pine", "capacity": 10, "features": ["Display", "Whiteboard"]},
    {"name": "Willow", "capacity": 6, "features": ["Whiteboard", "Video conferencing"]},
]


@asynccontextmanager
async def lifespan(application: FastAPI):
    client = AsyncIOMotorClient(MONGODB_URI, serverSelectionTimeoutMS=3000, tz_aware=True)
    application.state.mongo_client = client
    application.state.db = client[MONGODB_DATABASE]
    try:
        await client.admin.command("ping")
        for room in ROOM_SEED:
            await application.state.db.rooms.update_one({"name": room["name"]}, {"$setOnInsert": room}, upsert=True)
        await application.state.db.users.create_index("username_key", unique=True)
        await application.state.db.bookings.create_index([("room_id", 1), ("booking_date", 1)])
        await application.state.db.bookings.create_index([("room_id", 1), ("start", 1), ("end", 1)])
        await application.state.db.notifications.create_index([("recipient_id", 1), ("created_at", -1)])
        yield
    finally:
        client.close()


app = FastAPI(
    title="Room Availability Board",
    version="1.2.0",
    lifespan=lifespan,
    middleware=[Middleware(SessionMiddleware, secret_key=SESSION_SECRET, same_site="lax", https_only=SESSION_COOKIE_SECURE)],
)


class Credentials(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_. -]+$")
    password: str = Field(min_length=8, max_length=128)


class BookingCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    room_id: str = Field(min_length=1)
    title: str = Field(min_length=2, max_length=100)
    booking_date: date


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def password_matches(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split(":", 1)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


async def require_user(request: Request) -> dict:
    user_id = request.session.get("user_id")
    if not user_id or not ObjectId.is_valid(user_id):
        raise HTTPException(status_code=401, detail="Please sign in")
    user = await request.app.state.db.users.find_one({"_id": ObjectId(user_id)})
    if user is None:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Please sign in")
    return user


def room_to_json(room: dict) -> dict:
    return {"id": str(room["_id"]), "name": room["name"], "capacity": room["capacity"], "features": room["features"]}


def booking_to_json(booking: dict, can_cancel: bool = False) -> dict:
    booked_date = booking.get("booking_date")
    if isinstance(booked_date, datetime):
        booked_date = booked_date.date()
    if booked_date is None and isinstance(booking.get("start"), datetime):
        booked_date = booking["start"].date()
    return {
        "id": str(booking["_id"]),
        "room_id": booking["room_id"],
        "title": booking["title"],
        "booked_by": booking["booked_by"],
        "booking_date": booked_date.isoformat() if booked_date else None,
        "can_cancel": can_cancel,
    }


async def notify_users(db, actor_id: str, message: str, event_key: str) -> None:
    now = datetime.now(timezone.utc)
    recipients = [str(user["_id"]) async for user in db.users.find({"_id": {"$ne": ObjectId(actor_id)}}, {"_id": 1})]
    if recipients:
        await db.notifications.insert_many([
            {"recipient_id": recipient, "message": message, "event_key": event_key, "created_at": now}
            for recipient in recipients
        ])


@app.get("/health", include_in_schema=False)
async def health():
    try:
        await app.state.db.command("ping")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok", "database": "connected"}


@app.post("/api/auth/register", status_code=201)
async def register(payload: Credentials, request: Request):
    user = {
        "username": payload.username,
        "username_key": payload.username.casefold(),
        "password_hash": password_hash(payload.password),
        "created_at": datetime.now(timezone.utc),
    }
    try:
        result = await request.app.state.db.users.insert_one(user)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail="That username is already registered") from exc
    request.session.clear()
    request.session.update({"user_id": str(result.inserted_id), "username": payload.username})
    return {"username": payload.username}


@app.post("/api/auth/login")
async def login(payload: Credentials, request: Request):
    user = await request.app.state.db.users.find_one({"username_key": payload.username.casefold()})
    if user is None or not password_matches(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Username or password is incorrect")
    request.session.clear()
    request.session.update({"user_id": str(user["_id"]), "username": user["username"]})
    return {"username": user["username"]}


@app.post("/api/auth/logout", status_code=204)
async def logout(request: Request, _user: dict = Depends(require_user)):
    request.session.clear()


@app.get("/api/auth/me")
async def who_am_i(user: dict = Depends(require_user)):
    return {"username": user["username"]}


@app.get("/api/rooms")
async def list_rooms(request: Request, user: dict = Depends(require_user)):
    db = request.app.state.db
    rooms = [room_to_json(item) async for item in db.rooms.find().sort("name", 1)]
    today = datetime.now(timezone.utc).date().isoformat()
    now = datetime.now(timezone.utc)
    bookings = [item async for item in db.bookings.find({"$or": [
        {"booking_date": {"$gte": today}},
        {"booking_date": {"$exists": False}, "end": {"$gt": now}},
    ]}).sort("booking_date", 1)]
    for room in rooms:
        room["bookings"] = [
            booking_to_json(item, can_cancel=not item.get("booked_by_id") or item.get("booked_by_id") == str(user["_id"]))
            for item in bookings if item["room_id"] == room["id"]
        ]
    return rooms


@app.post("/api/bookings", status_code=201)
async def create_booking(payload: BookingCreate, request: Request, user: dict = Depends(require_user)):
    if payload.booking_date < datetime.now(timezone.utc).date():
        raise HTTPException(status_code=422, detail="Choose today or a future date")
    db = request.app.state.db
    if not ObjectId.is_valid(payload.room_id):
        raise HTTPException(status_code=404, detail="Room not found")
    room = await db.rooms.find_one({"_id": ObjectId(payload.room_id)})
    if room is None:
        raise HTTPException(status_code=404, detail="Room not found")
    day_start = datetime.combine(payload.booking_date, datetime_time.min, tzinfo=timezone.utc)
    day_end = day_start + timedelta(days=1)
    overlap = await db.bookings.find_one({"room_id": payload.room_id, "$or": [
        {"booking_date": payload.booking_date.isoformat()},
        {"booking_date": {"$exists": False}, "start": {"$lt": day_end}, "end": {"$gt": day_start}},
    ]})
    if overlap:
        raise HTTPException(status_code=409, detail="This room is already booked for that date")
    booking = {
        "room_id": payload.room_id,
        "title": payload.title,
        "booking_date": payload.booking_date.isoformat(),
        "booked_by": user["username"],
        "booked_by_id": str(user["_id"]),
    }
    result = await db.bookings.insert_one(booking)
    booking["_id"] = result.inserted_id
    await notify_users(db, str(user["_id"]), f"{user['username']} booked {room['name']} for {payload.booking_date.isoformat()}: {payload.title}", str(result.inserted_id))
    return booking_to_json(booking, can_cancel=True)


@app.delete("/api/bookings/{booking_id}", status_code=204)
async def cancel_booking(booking_id: str, request: Request, user: dict = Depends(require_user)):
    if not ObjectId.is_valid(booking_id):
        raise HTTPException(status_code=404, detail="Booking not found")
    db = request.app.state.db
    booking = await db.bookings.find_one({"_id": ObjectId(booking_id)})
    if booking is None:
        raise HTTPException(status_code=404, detail="Booking not found")
    if booking.get("booked_by_id") and booking["booked_by_id"] != str(user["_id"]):
        raise HTTPException(status_code=403, detail="Only the person who booked this room can cancel it")
    await db.bookings.delete_one({"_id": booking["_id"]})
    room = await db.rooms.find_one({"_id": ObjectId(booking["room_id"])})
    room_name = room["name"] if room else "a room"
    booked_date = booking.get("booking_date") or (
        booking.get("start").date().isoformat() if isinstance(booking.get("start"), datetime) else "a scheduled date"
    )
    await notify_users(db, str(user["_id"]), f"{user['username']} cancelled {room_name} on {booked_date}: {booking['title']}", booking_id)


@app.get("/api/notifications")
async def list_notifications(request: Request, user: dict = Depends(require_user)):
    cursor = request.app.state.db.notifications.find({"recipient_id": str(user["_id"])}).sort("created_at", -1).limit(20)
    return [
        {"id": str(item["_id"]), "message": item["message"], "created_at": item["created_at"].isoformat()}
        async for item in cursor
    ]


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home():
    page = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return HTMLResponse(page)
