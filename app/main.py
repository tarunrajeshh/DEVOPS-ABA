"""Room Availability Board API."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated

from bson import ObjectId
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, ConfigDict, Field, field_validator

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "room_board")
ROOM_SEED = [
    {"name": "Cedar", "capacity": 4, "features": ["Display", "Whiteboard"]},
    {"name": "Maple", "capacity": 8, "features": ["Video conferencing", "Display"]},
    {"name": "Oak", "capacity": 12, "features": ["Video conferencing", "Whiteboard", "Display"]},
]


@asynccontextmanager
async def lifespan(application: FastAPI):
    client = AsyncIOMotorClient(MONGODB_URI, serverSelectionTimeoutMS=3000)
    application.state.mongo_client = client
    application.state.db = client[MONGODB_DATABASE]
    try:
        await client.admin.command("ping")
        if await application.state.db.rooms.count_documents({}) == 0:
            await application.state.db.rooms.insert_many(ROOM_SEED)
        await application.state.db.bookings.create_index([("room_id", 1), ("start", 1), ("end", 1)])
        yield
    finally:
        client.close()


app = FastAPI(title="Room Availability Board", version="1.0.0", lifespan=lifespan)


class BookingCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    room_id: str = Field(min_length=1)
    title: str = Field(min_length=2, max_length=100)
    booked_by: str = Field(min_length=2, max_length=80)
    start: datetime
    end: datetime

    @field_validator("start", "end")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Use a timezone-aware date and time")
        return value.astimezone(timezone.utc)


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


@app.get("/health", include_in_schema=False)
async def health():
    try:
        await app.state.db.command("ping")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok", "database": "connected"}


@app.get("/api/rooms")
async def list_rooms():
    db = app.state.db
    rooms = [room_to_json(item) async for item in db.rooms.find().sort("name", 1)]
    now = datetime.now(timezone.utc)
    bookings = [booking_to_json(item) async for item in db.bookings.find({"end": {"$gt": now}}).sort("start", 1)]
    for room in rooms:
        room["bookings"] = [item for item in bookings if item["room_id"] == room["id"]]
    return rooms


@app.post("/api/bookings", status_code=201)
async def create_booking(payload: BookingCreate):
    if payload.end <= payload.start:
        raise HTTPException(status_code=422, detail="End time must be after start time")
    db = app.state.db
    if not ObjectId.is_valid(payload.room_id):
        raise HTTPException(status_code=404, detail="Room not found")
    room = await db.rooms.find_one({"_id": ObjectId(payload.room_id)})
    if room is None:
        raise HTTPException(status_code=404, detail="Room not found")
    overlap = await db.bookings.find_one({
        "room_id": payload.room_id,
        "start": {"$lt": payload.end},
        "end": {"$gt": payload.start},
    })
    if overlap:
        raise HTTPException(status_code=409, detail="This room is already booked for that time")
    booking = payload.model_dump()
    result = await db.bookings.insert_one(booking)
    booking["_id"] = result.inserted_id
    return booking_to_json(booking)


@app.delete("/api/bookings/{booking_id}", status_code=204)
async def cancel_booking(booking_id: str):
    if not ObjectId.is_valid(booking_id):
        raise HTTPException(status_code=404, detail="Booking not found")
    result = await app.state.db.bookings.delete_one({"_id": ObjectId(booking_id)})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Booking not found")


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home():
    return HTMLResponse(CLIENT_PAGE)


CLIENT_PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Room Board</title><style>
:root{color-scheme:light;--ink:#192b3a;--muted:#667786;--line:#e1e8ed;--green:#147d64;--bg:#f5f8fa}*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
header{padding:30px max(24px,calc((100% - 1040px)/2));background:#163c4c;color:#fff}header small{color:#9ed7c8;letter-spacing:.12em;text-transform:uppercase;font-weight:700}h1{margin:4px 0;font-size:clamp(26px,4vw,38px)}header p{margin:0;color:#d3e2e7}.wrap{max-width:1040px;margin:26px auto;padding:0 20px;display:grid;grid-template-columns:1.5fr 1fr;gap:20px}
.panel,.room{background:#fff;border:1px solid var(--line);border-radius:14px;box-shadow:0 5px 18px #19364b0a}.panel{padding:22px}.panel h2{margin:0 0 14px;font-size:19px}.room{padding:18px;margin-bottom:12px}.room-top{display:flex;justify-content:space-between;gap:10px;align-items:start}.room h3{margin:0;font-size:18px}.tag{font-size:12px;color:var(--green);background:#e6f5ef;border-radius:99px;padding:4px 9px}.meta,.features{color:var(--muted);font-size:13px}.features{margin-top:4px}.booking{padding:12px 0;border-top:1px solid var(--line);margin-top:12px}.booking b{display:block}.booking small{color:var(--muted)}button{border:0;border-radius:8px;padding:8px 11px;background:#eaf1f4;color:#294552;font-weight:650;cursor:pointer}button:hover{background:#dce9ee}.cancel{float:right;color:#9c4039;background:#fff0ed;padding:5px 8px}form{display:grid;gap:11px}label{font-size:13px;font-weight:650}input,select{display:block;width:100%;padding:10px 11px;margin-top:4px;border:1px solid #ccd7de;border-radius:8px;font:inherit;color:var(--ink);background:white}form button{background:var(--green);color:white;padding:11px}#notice{min-height:24px;color:#9c4039;font-size:13px}.empty{color:var(--muted);font-size:14px}@media(max-width:700px){.wrap{grid-template-columns:1fr;margin-top:16px}}
</style></head><body><header><small>Shared spaces</small><h1>Room Availability Board</h1><p>Find a room, see what’s coming up, and book a time.</p></header>
<main class="wrap"><section class="panel"><h2>Rooms</h2><div id="rooms" class="empty">Loading rooms…</div></section>
<section class="panel"><h2>Make a booking</h2><form id="form"><label>Room<select id="room" required></select></label><label>Meeting title<input id="title" maxlength="100" required placeholder="e.g. Design review"></label><label>Your name<input id="who" maxlength="80" required placeholder="e.g. Alex"></label><label>Starts<input id="start" type="datetime-local" required></label><label>Ends<input id="end" type="datetime-local" required></label><button>Book this room</button><div id="notice" role="status"></div></form></section></main>
<script>
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const when=s=>new Date(s).toLocaleString([], {weekday:'short',month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
async function refresh(){const response=await fetch('/api/rooms');if(!response.ok)throw Error('Could not load rooms');const rooms=await response.json();document.querySelector('#room').innerHTML=rooms.map(r=>`<option value="${r.id}">${esc(r.name)} · up to ${r.capacity}</option>`).join('');document.querySelector('#rooms').innerHTML=rooms.map(r=>`<article class="room"><div class="room-top"><div><h3>${esc(r.name)}</h3><div class="meta">Seats ${r.capacity}</div><div class="features">${r.features.map(esc).join(' · ')}</div></div><span class="tag">${r.bookings.length?'Upcoming bookings':'Available'}</span></div>${r.bookings.length?r.bookings.map(b=>`<div class="booking"><button class="cancel" data-cancel="${b.id}" aria-label="Cancel ${esc(b.title)}">Cancel</button><b>${esc(b.title)}</b><small>${esc(b.booked_by)} · ${when(b.start)} – ${when(b.end)}</small></div>`).join(''):'<p class="empty">No upcoming bookings</p>'}</article>`).join('')||'<p class="empty">No rooms configured.</p>';}
document.querySelector('#form').addEventListener('submit',async e=>{e.preventDefault();const n=document.querySelector('#notice');n.textContent='';const payload={room_id:document.querySelector('#room').value,title:document.querySelector('#title').value,booked_by:document.querySelector('#who').value,start:new Date(document.querySelector('#start').value).toISOString(),end:new Date(document.querySelector('#end').value).toISOString()};const r=await fetch('/api/bookings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});if(!r.ok){const body=await r.json();n.textContent=body.detail||'Booking failed';return;}e.target.reset();await refresh();});
document.querySelector('#rooms').addEventListener('click',async e=>{const id=e.target.dataset.cancel;if(!id)return;const r=await fetch('/api/bookings/'+id,{method:'DELETE'});if(!r.ok){document.querySelector('#notice').textContent='Could not cancel booking';return;}await refresh();});
refresh().catch(()=>{document.querySelector('#rooms').textContent='Room board is unavailable. Please try again shortly.';});
</script></body></html>'''
