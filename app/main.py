"""Room Availability Board API and web client."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware import Middleware
from fastapi.responses import HTMLResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError
from starlette.middleware.sessions import SessionMiddleware

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "room_board")
SESSION_SECRET = os.getenv("SESSION_SECRET", "local-room-board-secret-change-before-deploy")
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
ROOM_SEED = [
    {"name": "Cedar", "capacity": 4, "features": ["Display", "Whiteboard"]},
    {"name": "Maple", "capacity": 8, "features": ["Video conferencing", "Display"]},
    {"name": "Oak", "capacity": 12, "features": ["Video conferencing", "Whiteboard", "Display"]},
    {"name": "Birch", "capacity": 2, "features": ["Display"]},
    {"name": "Willow", "capacity": 6, "features": ["Whiteboard", "Video conferencing"]},
    {"name": "Pine", "capacity": 10, "features": ["Display", "Whiteboard"]},
    {"name": "Aspen", "capacity": 16, "features": ["Video conferencing", "Display", "Whiteboard"]},
    {"name": "Juniper", "capacity": 20, "features": ["Video conferencing", "Display", "Conference phone"]},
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
        await application.state.db.bookings.create_index([("room_id", 1), ("start", 1), ("end", 1)])
        await application.state.db.notifications.create_index([("recipient_id", 1), ("created_at", -1)])
        yield
    finally:
        client.close()


app = FastAPI(
    title="Room Availability Board",
    version="1.1.0",
    lifespan=lifespan,
    middleware=[Middleware(SessionMiddleware, secret_key=SESSION_SECRET, same_site="lax", https_only=SESSION_COOKIE_SECURE)],
)


class Credentials(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_. -]+$")
    password: str = Field(min_length=8, max_length=128)


class BookingCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    room_id: str = Field(min_length=1)
    title: str = Field(min_length=2, max_length=100)
    start: datetime
    end: datetime

    @field_validator("start", "end")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Use a timezone-aware date and time")
        return value.astimezone(timezone.utc)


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


def booking_to_json(booking: dict) -> dict:
    return {
        "id": str(booking["_id"]),
        "room_id": booking["room_id"],
        "title": booking["title"],
        "booked_by": booking["booked_by"],
        "start": booking["start"].isoformat(),
        "end": booking["end"].isoformat(),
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
    username_key = payload.username.casefold()
    user = {"username": payload.username, "username_key": username_key, "password_hash": password_hash(payload.password), "created_at": datetime.now(timezone.utc)}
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
async def list_rooms(request: Request, _user: dict = Depends(require_user)):
    db = request.app.state.db
    rooms = [room_to_json(item) async for item in db.rooms.find().sort("name", 1)]
    now = datetime.now(timezone.utc)
    bookings = [booking_to_json(item) async for item in db.bookings.find({"end": {"$gt": now}}).sort("start", 1)]
    for room in rooms:
        room["bookings"] = [item for item in bookings if item["room_id"] == room["id"]]
    return rooms


@app.post("/api/bookings", status_code=201)
async def create_booking(payload: BookingCreate, request: Request, user: dict = Depends(require_user)):
    if payload.end <= payload.start:
        raise HTTPException(status_code=422, detail="End time must be after start time")
    db = request.app.state.db
    if not ObjectId.is_valid(payload.room_id):
        raise HTTPException(status_code=404, detail="Room not found")
    room = await db.rooms.find_one({"_id": ObjectId(payload.room_id)})
    if room is None:
        raise HTTPException(status_code=404, detail="Room not found")
    overlap = await db.bookings.find_one({"room_id": payload.room_id, "start": {"$lt": payload.end}, "end": {"$gt": payload.start}})
    if overlap:
        raise HTTPException(status_code=409, detail="This room is already booked for that time")
    booking = {**payload.model_dump(), "booked_by": user["username"], "booked_by_id": str(user["_id"])}
    result = await db.bookings.insert_one(booking)
    booking["_id"] = result.inserted_id
    await notify_users(db, str(user["_id"]), f"{user['username']} booked {room['name']}: {payload.title}", str(result.inserted_id))
    return booking_to_json(booking)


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
    await notify_users(db, str(user["_id"]), f"{user['username']} cancelled {room_name}: {booking['title']}", booking_id)


@app.get("/api/notifications")
async def list_notifications(request: Request, user: dict = Depends(require_user)):
    cursor = request.app.state.db.notifications.find({"recipient_id": str(user["_id"])}).sort("created_at", -1).limit(20)
    return [
        {"id": str(item["_id"]), "message": item["message"], "created_at": item["created_at"].isoformat()}
        async for item in cursor
    ]


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home():
    return HTMLResponse(CLIENT_PAGE)


CLIENT_PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Room Board</title><style>
:root{color-scheme:light;--ink:#192b3a;--muted:#667786;--line:#e1e8ed;--green:#147d64;--bg:#f5f8fa;--card:#fff;--soft:#eaf1f4;--input:#fff;--shadow:#19364b0a}
:root[data-theme="dark"]{color-scheme:dark;--ink:#e4edf2;--muted:#a6b6c0;--line:#344651;--green:#70d2b1;--bg:#101b22;--card:#182830;--soft:#263b46;--input:#14232b;--shadow:#0005}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;transition:background .2s,color .2s}
header{padding:26px max(24px,calc((100% - 1060px)/2));background:#163c4c;color:#fff}header small{color:#9ed7c8;letter-spacing:.12em;text-transform:uppercase;font-weight:700}h1{margin:4px 0;font-size:clamp(26px,4vw,38px)}header p{margin:0;color:#d3e2e7}.headrow{display:flex;align-items:start;justify-content:space-between;gap:16px}.headbuttons{display:flex;gap:8px;align-items:center}.wrap{max-width:1060px;margin:26px auto;padding:0 20px;display:grid;grid-template-columns:1.5fr 1fr;gap:20px}
.panel,.room{background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 5px 18px var(--shadow)}.panel{padding:22px}.panel h2{margin:0 0 14px;font-size:19px}.room{padding:18px;margin-bottom:12px}.room-top{display:flex;justify-content:space-between;gap:10px;align-items:start}.room h3{margin:0;font-size:18px}.tag{font-size:12px;color:var(--green);background:color-mix(in srgb,var(--green) 15%,transparent);border-radius:99px;padding:4px 9px}.meta,.features{color:var(--muted);font-size:13px}.features{margin-top:4px}.booking{padding:12px 0;border-top:1px solid var(--line);margin-top:12px}.booking b{display:block}.booking small{color:var(--muted)}button{border:0;border-radius:8px;padding:8px 11px;background:var(--soft);color:var(--ink);font-weight:650;cursor:pointer}button:hover{filter:brightness(1.08)}.cancel{float:right;color:#dc887d;background:color-mix(in srgb,#d84f46 13%,transparent);padding:5px 8px}form{display:grid;gap:11px}label{font-size:13px;font-weight:650}input,select{display:block;width:100%;padding:10px 11px;margin-top:4px;border:1px solid var(--line);border-radius:8px;font:inherit;color:var(--ink);background:var(--input)}form button.primary{background:var(--green);color:#082d25;padding:11px}#notice{min-height:24px;color:#d87569;font-size:13px}.empty{color:var(--muted);font-size:14px}.toolbar{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px}.toolbar h2{margin:0}.notify{position:relative}.badge{display:inline-flex;align-items:center;justify-content:center;min-width:19px;height:19px;border-radius:99px;margin-left:5px;background:#dc655c;color:white;font-size:11px}.notifications{display:none;position:absolute;right:0;top:42px;z-index:2;width:min(340px,85vw);max-height:350px;overflow:auto;background:var(--card);border:1px solid var(--line);box-shadow:0 10px 30px #0002;border-radius:12px;padding:8px}.notifications.open{display:block}.notification{padding:10px;border-bottom:1px solid var(--line);font-size:13px}.notification:last-child{border:0}.notice-time{display:block;color:var(--muted);font-size:11px}.auth{max-width:420px;margin:48px auto;padding:0 18px}.auth .panel{padding:26px}.auth h2{margin-top:0}.auth-switch{color:var(--green);cursor:pointer;text-decoration:underline}.hidden{display:none!important}
@media(max-width:700px){.wrap{grid-template-columns:1fr;margin-top:16px}.headrow{align-items:center}.headbuttons{flex-wrap:wrap;justify-content:end}}
</style></head><body>
<header><div class="headrow"><div><small>Shared spaces</small><h1>Room Availability Board</h1><p>Find a room, see what’s coming up, and book a time.</p></div><div class="headbuttons"><button id="theme" type="button" aria-label="Toggle color theme">🌙 Dark</button><button id="logout" class="hidden" type="button">Sign out</button></div></div></header>
<section id="auth" class="auth"><div class="panel"><h2 id="auth-title">Welcome back</h2><p id="auth-copy" class="meta">Sign in to view rooms and manage bookings.</p><form id="auth-form"><label>Username<input id="username" minlength="3" maxlength="40" autocomplete="username" required></label><label>Password<input id="password" type="password" minlength="8" maxlength="128" autocomplete="current-password" required></label><button id="auth-submit" class="primary" type="submit">Sign in</button><div id="auth-error" role="status"></div></form><p><span id="auth-toggle" class="auth-switch">Create an account</span></p></div></section>
<main id="board" class="wrap hidden"><section class="panel"><div class="toolbar"><h2>Rooms</h2><div class="notify"><button id="notify-button" type="button">Notifications <span id="badge" class="badge hidden">0</span></button><div id="notification-list" class="notifications"></div></div></div><div id="rooms" class="empty">Loading rooms…</div></section>
<section class="panel"><h2>Make a booking</h2><p class="meta">Booking as <strong id="booker"></strong></p><form id="form"><label>Room<select id="room" required></select></label><label>Meeting title<input id="title" maxlength="100" required placeholder="e.g. Design review"></label><label>Starts<input id="start" type="datetime-local" required></label><label>Ends<input id="end" type="datetime-local" required></label><button class="primary">Book this room</button><div id="notice" role="status"></div></form></section></main>
<script>
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const when=s=>new Date(s).toLocaleString([], {weekday:'short',month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
const auth=document.querySelector('#auth'),board=document.querySelector('#board'),authForm=document.querySelector('#auth-form');let registerMode=false,lastNotificationIds=new Set();
function setTheme(theme){document.documentElement.dataset.theme=theme;localStorage.setItem('room-board-theme',theme);document.querySelector('#theme').textContent=theme==='dark'?'☀️ Light':'🌙 Dark';}
setTheme(localStorage.getItem('room-board-theme')||'light');document.querySelector('#theme').addEventListener('click',()=>setTheme(document.documentElement.dataset.theme==='dark'?'light':'dark'));
function setAuthMode(register){registerMode=register;document.querySelector('#auth-title').textContent=register?'Create your account':'Welcome back';document.querySelector('#auth-copy').textContent=register?'Create an account to book rooms and receive updates.':'Sign in to view rooms and manage bookings.';document.querySelector('#auth-submit').textContent=register?'Create account':'Sign in';document.querySelector('#auth-toggle').textContent=register?'I already have an account':'Create an account';document.querySelector('#password').autocomplete=register?'new-password':'current-password';}
document.querySelector('#auth-toggle').addEventListener('click',()=>setAuthMode(!registerMode));
async function enterBoard(){const r=await fetch('/api/auth/me');if(!r.ok){auth.classList.remove('hidden');board.classList.add('hidden');document.querySelector('#logout').classList.add('hidden');return;}const user=await r.json();document.querySelector('#booker').textContent=user.username;auth.classList.add('hidden');board.classList.remove('hidden');document.querySelector('#logout').classList.remove('hidden');await refresh();await pollNotifications();}
authForm.addEventListener('submit',async e=>{e.preventDefault();const error=document.querySelector('#auth-error');error.textContent='';const r=await fetch(registerMode?'/api/auth/register':'/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:document.querySelector('#username').value,password:document.querySelector('#password').value})});if(!r.ok){const body=await r.json();error.textContent=body.detail||'Could not sign in';return;}authForm.reset();await enterBoard();});
document.querySelector('#logout').addEventListener('click',async()=>{await fetch('/api/auth/logout',{method:'POST'});await enterBoard();});
async function refresh(){const response=await fetch('/api/rooms');if(!response.ok)throw Error('Could not load rooms');const rooms=await response.json();document.querySelector('#room').innerHTML=rooms.map(r=>`<option value="${r.id}">${esc(r.name)} · up to ${r.capacity}</option>`).join('');document.querySelector('#rooms').innerHTML=rooms.map(r=>`<article class="room"><div class="room-top"><div><h3>${esc(r.name)}</h3><div class="meta">Seats ${r.capacity}</div><div class="features">${r.features.map(esc).join(' · ')}</div></div><span class="tag">${r.bookings.length?'Upcoming bookings':'Available'}</span></div>${r.bookings.length?r.bookings.map(b=>`<div class="booking"><button class="cancel" data-cancel="${b.id}" aria-label="Cancel ${esc(b.title)}">Cancel</button><b>${esc(b.title)}</b><small>${esc(b.booked_by)} · ${when(b.start)} – ${when(b.end)}</small></div>`).join(''):'<p class="empty">No upcoming bookings</p>'}</article>`).join('')||'<p class="empty">No rooms configured.</p>';}
async function pollNotifications(){const r=await fetch('/api/notifications');if(!r.ok)return;const items=await r.json();const fresh=items.filter(x=>!lastNotificationIds.has(x.id));for(const item of items)lastNotificationIds.add(item.id);const badge=document.querySelector('#badge');badge.textContent=items.length;badge.classList.toggle('hidden',items.length===0);document.querySelector('#notification-list').innerHTML=items.length?items.map(x=>`<div class="notification">${esc(x.message)}<span class="notice-time">${when(x.created_at)}</span></div>`).join(''):'<div class="notification empty">No updates yet.</div>';if(fresh.length&&lastNotificationIds.size>fresh.length){const message=fresh[0].message;const region=document.querySelector('#notice');region.textContent='New update: '+message;setTimeout(()=>{if(region.textContent==='New update: '+message)region.textContent='';},5000);}}
document.querySelector('#notify-button').addEventListener('click',()=>document.querySelector('#notification-list').classList.toggle('open'));
document.querySelector('#form').addEventListener('submit',async e=>{e.preventDefault();const n=document.querySelector('#notice');n.textContent='';const payload={room_id:document.querySelector('#room').value,title:document.querySelector('#title').value,start:new Date(document.querySelector('#start').value).toISOString(),end:new Date(document.querySelector('#end').value).toISOString()};const r=await fetch('/api/bookings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});if(!r.ok){const body=await r.json();n.textContent=body.detail||'Booking failed';return;}e.target.reset();n.textContent='Room booked successfully.';await refresh();await pollNotifications();});
document.querySelector('#rooms').addEventListener('click',async e=>{const id=e.target.dataset.cancel;if(!id)return;const r=await fetch('/api/bookings/'+id,{method:'DELETE'});if(!r.ok){const body=await r.json();document.querySelector('#notice').textContent=body.detail||'Could not cancel booking';return;}document.querySelector('#notice').textContent='Booking cancelled.';await refresh();await pollNotifications();});
enterBoard().catch(()=>{document.querySelector('#auth-error').textContent='Room board is unavailable. Please try again shortly.';});setInterval(()=>{if(!board.classList.contains('hidden')){refresh().catch(()=>{});pollNotifications().catch(()=>{});}},15000);
</script></body></html>'''
