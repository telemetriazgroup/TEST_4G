"""
Backend REST + WebSocket para el monitor serial TCP (puerto 9918).

Persistencia:
- sessions  → sesión por IP (activa / histórica)
- messages  → cada trama RX/TX ligada a ip + session_id
- devices   → estado vivo por addr (ip:port)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from motor.motor_asyncio import AsyncIOMotorClient
from bson import ObjectId

import client_api as capi
import comandos as cmdb
import connect_tx
import control as ctrl
import decode_rs
import decode_tk
import homologate as homo
import madurador_cmd as mcmd
import reglas as regl

MONGO_URL = os.getenv("MONGO_URL", "mongodb://mongo:27017")
MONGO_DB = os.getenv("MONGO_DB", "test_4g_9917")
BRIDGE_URL = os.getenv("BRIDGE_URL", "http://tcp_bridge:19802").rstrip("/")

app = FastAPI(title="TEST_4G Backend", version="1.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

client: AsyncIOMotorClient | None = None
db = None
_ws_clients: set[WebSocket] = set()
log = logging.getLogger("test_4g")
_queue_lock = asyncio.Lock()
_queue: deque[dict[str, Any]] = deque()
_queue_wake = asyncio.Event()
_decode_q: deque[dict[str, Any]] = deque()
_decode_wake = asyncio.Event()
_cmd_win: dict[str, dict[str, Any]] = {}
_cmd_lock = asyncio.Lock()
_queue_state: dict[str, Any] = {
    "running": False,
    "paused": False,
    "sending": None,
    "last_sent_at": None,
    "sent": 0,
    "errors": 0,
    "enqueued": 0,
}


class SendBody(BaseModel):
    message: str
    encoding: str = Field(default="hex", description="string | hex | int")
    addr: str | None = None
    ip: str | None = None


class ConnectTxBody(BaseModel):
    ip: str
    message: str
    encoding: str = "hex"
    crlf: bool = False


class TelemetryBody(BaseModel):
    addr: str
    ip: str
    direction: str = "rx"
    text: str = ""
    hex: str = ""
    decimal: str | None = None
    value_type: str = "hex"
    int_value: int | None = None
    frame_len: int | None = None
    tcp_header: dict[str, Any] | None = None
    encoding: str | None = None
    session_id: str | None = None
    ts: str | None = None
    imei: str | None = None


class ConnectBody(BaseModel):
    addr: str
    ip: str
    imei: str | None = None
    tcp_header: dict[str, Any] | None = None
    session_id: str | None = None


class RelayLabelsBody(BaseModel):
    ident: str
    names: dict[str, str] = Field(default_factory=dict)


class ComandoBody(BaseModel):
    ident: str = "POLLO_BEBE"
    addr: str | None = None
    ip: str | None = None
    session_id: str | None = None
    kind: str = "mp5000_write"
    idx: int | None = None
    value: Any = None
    fp: int | None = None
    bits: str | None = None
    pot: int | None = None
    hex: str | None = None
    reglas: list[dict[str, Any]] | None = None
    modo: str = "DEC"
    label: str | None = None
    window: str = "any"


class ClientLoginBody(BaseModel):
    username: str
    password: str


class ClientSetpointsBody(BaseModel):
    ident: str = "POLLO_BEBE"
    temperature_c: float | None = None
    humidity_pct: float | None = None
    co2_pct: float | None = None


CLIENT_USERS = {
    "superadmin": {"password": "superadmin", "role": "superadmin", "name": "Superadmin"},
    "admin": {"password": "admin", "role": "admin", "name": "Administrador"},
    "monitor": {"password": "monitor", "role": "monitor", "name": "Monitoreo"},
    "demo": {"password": "demo", "role": "admin", "name": "Demo"},
}


class HomologateEnqueueBody(BaseModel):
    hour: str | None = None
    date: str | None = None
    addr: str | None = None
    ip: str | None = None
    ids: list[str] | None = None


class ControlTargetBody(BaseModel):
    imei: str
    enabled: bool | None = None
    setpoint: float | None = None
    band_pct: float | None = None
    gap_s: float | None = None


class RuntimeSettingsBody(BaseModel):
    url: str | None = None
    enabled: bool | None = None
    unit: str | None = None
    control_enabled: bool | None = None
    setpoint: float | None = None
    band_pct: float | None = None
    gap_s: float | None = None
    orders_tx_enabled: bool | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

BSON_INT_MIN = -(2**63)
BSON_INT_MAX = 2**63 - 1


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bson_safe_int(value: Any) -> int | None:
    """MongoDB BSON solo admite int64 con signo (8 bytes)."""
    if value is None or isinstance(value, bool):
        return None if value is None else value
    if not isinstance(value, int):
        return None
    if BSON_INT_MIN <= value <= BSON_INT_MAX:
        return value
    return None


def _sanitize_for_mongo(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return _bson_safe_int(value)
    if isinstance(value, dict):
        return {k: _sanitize_for_mongo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_for_mongo(v) for v in value]
    return value


def _day_bounds(day: str) -> tuple[str, str]:
    """Día YYYY-MM-DD en la zona de operación, en ISO UTC."""
    try:
        start = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo(str(homo.env_tz())))
    except ValueError as exc:
        raise HTTPException(400, "la fecha debe ser YYYY-MM-DD") from exc
    end = start + timedelta(days=1)
    return (
        start.astimezone(timezone.utc).isoformat(),
        end.astimezone(timezone.utc).isoformat(),
    )


def _history_query(
    *,
    session_id: str | None = None,
    addr: str | None = None,
    ip: str | None = None,
    imei: str | None = None,
    date: str | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {}
    if session_id:
        q["session_id"] = session_id
    elif addr:
        q["addr"] = addr
    elif ip:
        q["ip"] = ip
    if imei:
        q["imei"] = imei.strip()
    if date:
        try:
            start = datetime.fromisoformat(f"{date}T00:00:00+00:00")
        except ValueError as e:
            raise HTTPException(400, "date debe ser YYYY-MM-DD") from e
        end = start + timedelta(days=1)
        q["ts"] = {"$gte": start.isoformat(), "$lt": end.isoformat()}
    return q


def _jsonable(doc: dict[str, Any]) -> dict[str, Any]:
    """Quita ObjectId y deja el doc serializable para WS/JSON."""
    out = {}
    for k, v in doc.items():
        if k == "_id":
            continue
        if isinstance(v, ObjectId):
            continue
        out[k] = v
    return out


async def broadcast(event: dict[str, Any]) -> None:
    dead: list[WebSocket] = []
    for ws in list(_ws_clients):
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _ws_clients.discard(ws)


async def ensure_session(ip: str, addr: str, tcp_header: dict | None = None, session_id: str | None = None) -> str:
    """
    Obtiene o crea sesión activa por IP.
    Si la IP reconecta con otro puerto, cierra la sesión previa y abre una nueva.
    """
    now = _now()
    active = await db.sessions.find_one({"ip": ip, "is_active": True})
    if active:
        sid = active["session_id"]
        # Misma IP: actualizar addr actual (puede cambiar el puerto)
        await db.sessions.update_one(
            {"session_id": sid},
            {
                "$set": {
                    "addr": addr,
                    "last_seen": now,
                    "tcp_header": tcp_header or active.get("tcp_header"),
                },
                "$addToSet": {"addrs": addr},
            },
        )
        return sid

    sid = session_id or str(uuid.uuid4())
    doc = {
        "session_id": sid,
        "ip": ip,
        "addr": addr,
        "addrs": [addr],
        "is_active": True,
        "started_at": now,
        "last_seen": now,
        "ended_at": None,
        "rx_count": 0,
        "tx_count": 0,
        "tcp_header": tcp_header,
        "imei": None,
    }
    await db.sessions.insert_one(doc)
    return sid


async def close_session_by_addr(addr: str) -> None:
    now = _now()
    await db.sessions.update_many(
        {"addr": addr, "is_active": True},
        {"$set": {"is_active": False, "ended_at": now, "last_seen": now}},
    )
    # También por addrs[] por si el addr cambió
    await db.sessions.update_many(
        {"addrs": addr, "is_active": True},
        {"$set": {"is_active": False, "ended_at": now, "last_seen": now}},
    )


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

@app.on_event("startup")
async def startup() -> None:
    global client, db
    client = AsyncIOMotorClient(MONGO_URL)
    db = client[MONGO_DB]
    await db.messages.create_index([("ts", -1)])
    await db.messages.create_index([("ip", 1), ("ts", -1)])
    await db.messages.create_index([("addr", 1), ("ts", -1)])
    await db.messages.create_index([("session_id", 1), ("ts", -1)])
    await db.messages.create_index([("direction", 1), ("ts", -1)])
    await db.devices.create_index("addr", unique=True)
    await db.devices.create_index("ip")
    await db.sessions.create_index([("ip", 1), ("started_at", -1)])
    await db.sessions.create_index([("session_id", 1)], unique=True)
    await db.sessions.create_index([("is_active", 1), ("ip", 1)])
    await db.homologate_log.create_index([("ts", -1)])
    await db.homologate_log.create_index([("payload_hash", 1), ("ts", -1)])
    await db.homologate_log.create_index([("status", 1), ("ts", -1)])
    await db.messages.create_index([("homologate_status", 1), ("ts", -1)])
    await db.homologate_queue.create_index([("status", 1), ("enqueued_at", 1)])
    await db.seguimiento.create_index([("date", 1), ("ts", -1)])
    await db.seguimiento.create_index([("hour", 1), ("ts", -1)])
    await db.seguimiento.create_index([("kind", 1), ("date", 1), ("ts", -1)])
    await db.seguimiento.create_index([("i", 1), ("date", 1), ("ts", -1)])
    await db.seguimiento.create_index([("ip", 1), ("date", 1), ("ts", -1)])
    try:
        await db.seguimiento.drop_index("message_id_1")
    except Exception:
        pass
    await db.seguimiento.create_index([("message_id", 1), ("kind", 1)], unique=True, sparse=True)
    await db.relay_labels.create_index("ident", unique=True)
    await db.comandos.create_index([("status", 1), ("enqueued_at", 1)])
    await db.comandos.create_index([("addr", 1), ("status", 1)])
    await db.comandos.create_index([("ip", 1), ("enqueued_at", -1)])
    await db.comandos.create_index([("enqueued_at", -1)])
    await db.madurador_cmds.create_index([("status", 1), ("enqueued_at", 1)])
    await db.madurador_cmds.create_index([("imei", 1), ("enqueued_at", -1)])
    await db.madurador_cmds.create_index([("dir", 1), ("status", 1)])
    await db.madurador_cmds.create_index("queue_id")
    await db.madurador_cmds.create_index([("enqueued_at", -1)])
    await db.madurador_cmds.create_index([("sent_at", -1)])
    await db.madurador_state.create_index("imei")
    await db.madurador_state.create_index("dir")
    await db.madurador_pget.create_index([("imei", 1), ("ts", -1)])
    await db.madurador_pget.create_index([("dir", 1), ("ts", -1)])
    await db.messages.create_index([("imei", 1), ("ts", -1)])
    await db.homologate_log.create_index([("i", 1), ("ts", -1)])
    await db.control_log.create_index([("ts", -1)])
    await db.control_log.create_index([("imei", 1), ("ts", -1)])
    await db.control_targets.create_index("updated_at")
    await db.connect_tx.update_many({"status": "sending"}, {"$set": {"status": "armed"}})
    await _load_runtime_settings()
    await _load_control_targets()
    await _load_madurador_state()
    await _restore_homologate_queue()
    asyncio.create_task(_homologate_queue_worker())
    asyncio.create_task(_seguimiento_worker())
    asyncio.create_task(_backfill_seguimiento())
    asyncio.create_task(_comandos_janitor())
    asyncio.create_task(_madurador_janitor())


@app.on_event("shutdown")
async def shutdown() -> None:
    if client:
        client.close()


# ---------------------------------------------------------------------------
# Interno (tcp_bridge)
# ---------------------------------------------------------------------------

@app.post("/api/internal/disconnect_all")
async def disconnect_all():
    now = _now()
    result = await db.devices.update_many(
        {"is_connected": True},
        {"$set": {"is_connected": False, "disconnected_at": now}},
    )
    await db.sessions.update_many(
        {"is_active": True},
        {"$set": {"is_active": False, "ended_at": now, "last_seen": now}},
    )
    await broadcast({"type": "disconnect_all"})
    return {"ok": True, "modified": result.modified_count}


@app.post("/api/internal/connect")
async def internal_connect(body: ConnectBody):
    now = _now()
    session_id = await ensure_session(body.ip, body.addr, body.tcp_header, body.session_id)

    set_doc: dict[str, Any] = {
        "addr": body.addr,
        "ip": body.ip,
        "imei": body.imei,
        "is_connected": True,
        "connected_at": now,
        "last_seen": now,
        "session_id": session_id,
    }
    if body.tcp_header:
        set_doc["tcp_header"] = body.tcp_header
    await db.devices.update_one(
        {"addr": body.addr},
        {"$set": set_doc, "$unset": {"disconnected_at": ""}},
        upsert=True,
    )
    # Otras conexiones de la misma IP quedan huérfanas en devices
    await db.devices.update_many(
        {"ip": body.ip, "addr": {"$ne": body.addr}, "is_connected": True},
        {"$set": {"is_connected": False, "disconnected_at": now, "orphan": True}},
    )
    if body.imei:
        await db.sessions.update_one(
            {"session_id": session_id},
            {"$set": {"imei": body.imei}},
        )

    await broadcast(
        {
            "type": "connect",
            "addr": body.addr,
            "ip": body.ip,
            "session_id": session_id,
            "tcp_header": body.tcp_header,
        }
    )
    await _fire_connect_tx(body.ip, body.addr, session_id)
    return {"ok": True, "session_id": session_id}


@app.post("/api/internal/disconnect")
async def internal_disconnect(body: dict):
    addr = body.get("addr")
    if not addr:
        raise HTTPException(400, "addr requerido")
    now = _now()
    await db.devices.update_one(
        {"addr": addr},
        {"$set": {"is_connected": False, "disconnected_at": now}},
    )
    await close_session_by_addr(addr)
    await broadcast({"type": "disconnect", "addr": addr, "ip": body.get("ip")})
    return {"ok": True}


_level_by_ip: dict[str, homo.LevelGuard] = {}
_assemblers: dict[str, homo.FrameAssembler] = {}
_mac_joiners: dict[str, homo.MacJoiner] = {}
_madurador_live: dict[str, dict[str, Any]] = {}
_madurador_lock = asyncio.Lock()
_control_state: dict[str, dict[str, Any]] = {}
_targets: dict[str, dict[str, Any]] = {}


def _control_band_pct() -> float:
    raw = homo._runtime.get("band_pct")
    try:
        pct = float(2 if raw is None else raw)
    except (TypeError, ValueError):
        pct = 2.0
    if pct < 0:
        return 0.0
    if pct > 50:
        return 50.0
    return pct


def _control_gap_s() -> float:
    raw = homo._runtime.get("gap_s")
    try:
        gap = float(120 if raw is None else raw)
    except (TypeError, ValueError):
        gap = 120.0
    if gap < 15:
        return 15.0
    if gap > 900:
        return 900.0
    return gap


def _settings_view() -> dict[str, Any]:
    return {
        "url": homo.env_url(),
        "enabled": homo.env_enabled(),
        "unit": homo.env_unit(),
        "host": homo.destination_host(),
        "control_enabled": bool(homo._runtime.get("control_enabled")),
        "setpoint": float(homo._runtime.get("setpoint") or 130),
        "band_pct": _control_band_pct(),
        "gap_s": _control_gap_s(),
        "orders_tx_enabled": _orders_tx_enabled(),
        "orders_ttl_s": mcmd.COMMAND_TTL_S,
    }


async def _load_runtime_settings() -> None:
    doc = await db.settings.find_one({"_id": "runtime"}) or {}
    url = doc.get("url")
    if url is None:
        url = homo.env_url()
    enabled = doc.get("enabled")
    if enabled is None:
        enabled = True
    unit = doc.get("unit") or homo.env_unit()
    homo.set_runtime(url=str(url), enabled=bool(enabled), unit=str(unit))
    homo._runtime["control_enabled"] = bool(doc.get("control_enabled"))
    try:
        homo._runtime["setpoint"] = float(doc.get("setpoint") if doc.get("setpoint") is not None else 130)
    except (TypeError, ValueError):
        homo._runtime["setpoint"] = 130.0
    try:
        raw_band = doc.get("band_pct")
        homo._runtime["band_pct"] = float(2 if raw_band is None else raw_band)
    except (TypeError, ValueError):
        homo._runtime["band_pct"] = 2.0
    try:
        raw_gap = doc.get("gap_s")
        homo._runtime["gap_s"] = float(120 if raw_gap is None else raw_gap)
    except (TypeError, ValueError):
        homo._runtime["gap_s"] = 120.0
    tx_flag = doc.get("orders_tx_enabled")
    homo._runtime["orders_tx_enabled"] = True if tx_flag is None else bool(tx_flag)
    if not doc:
        await db.settings.update_one(
            {"_id": "runtime"},
            {"$set": {
                "url": homo.env_url(),
                "enabled": True,
                "unit": homo.env_unit(),
                "control_enabled": False,
                "setpoint": 130.0,
                "band_pct": 2.0,
                "gap_s": 120.0,
            }},
            upsert=True,
        )


def _device_key(doc: dict[str, Any]) -> str:
    code = str(doc.get("imei") or "").strip()
    if code:
        return code
    return str(doc.get("ip") or doc.get("addr") or "")


def _target_view(imei: str, doc: dict[str, Any] | None) -> dict[str, Any]:
    src = doc or {}
    try:
        setpoint = float(src.get("setpoint") if src.get("setpoint") is not None else homo._runtime.get("setpoint") or 130)
    except (TypeError, ValueError):
        setpoint = 130.0
    try:
        band = float(src.get("band_pct") if src.get("band_pct") is not None else _control_band_pct())
    except (TypeError, ValueError):
        band = 2.0
    try:
        gap = float(src.get("gap_s") if src.get("gap_s") is not None else _control_gap_s())
    except (TypeError, ValueError):
        gap = 120.0
    return {
        "imei": imei,
        "enabled": bool(src.get("enabled")),
        "setpoint": setpoint,
        "band_pct": band,
        "gap_s": gap,
        "ip": src.get("ip"),
        "addr": src.get("addr"),
        "updated_at": src.get("updated_at"),
    }


async def _load_control_targets() -> None:
    _targets.clear()
    cursor = db.control_targets.find({})
    async for doc in cursor:
        imei = str(doc.get("_id") or "")
        if not imei:
            continue
        view = _target_view(imei, doc)
        view["enabled"] = bool(doc.get("enabled"))
        _targets[imei] = view


def _stamp_level(doc: dict[str, Any]) -> None:
    """Corrige el nivel de PGet antes de guardarlo. El texto original no se toca."""
    if (doc.get("direction") or "rx").lower() != "rx":
        return
    raw = homo.pget_level(homo.payload_text(doc.get("hex"), doc.get("text")))
    if raw is None:
        return
    key = _device_key(doc)
    guard = _level_by_ip.get(key)
    if guard is None:
        guard = homo.LevelGuard()
        _level_by_ip[key] = guard
    fixed = guard.feed(doc.get("ts"), raw)
    doc["level_raw"] = fixed["raw"]
    doc["level"] = fixed["value"]
    doc["level_corrected"] = fixed["corrected"]
    doc["level_reason"] = fixed["reason"]
    if fixed["corrected"]:
        log.info(
            "nivel corregido ip=%s raw=%s valor=%s motivo=%s",
            key,
            fixed["raw"],
            fixed["value"],
            fixed["reason"],
        )


@app.post("/api/internal/telemetry")
async def internal_telemetry(body: TelemetryBody):
    """Persiste SIEMPRE cada trama RX/TX en MongoDB, ligada a sesión por IP."""
    now = body.ts or _now()
    value_type = (body.value_type or body.encoding or "hex").lower()
    if value_type in ("hexadecimal",):
        value_type = "hex"

    hex_str = body.hex or ""
    text = body.text or ""
    frame_len = body.frame_len
    if (body.direction or "rx").lower() == "rx" and value_type != "tcp_header":
        joiner = _mac_joiners.get(body.addr)
        holding = bool(joiner and joiner.held)
        if holding or homo.mac_imei(hex_str) or (hex_str or "").lower().startswith("d4"):
            if joiner is None:
                joiner = homo.MacJoiner()
                _mac_joiners[body.addr] = joiner
            joined = joiner.feed_hex(hex_str)
            if joined is None:
                return {"ok": True, "held": True}
            if joined != hex_str:
                hex_str = joined
                raw = homo.mac_raw(joined)
                frame_len = len(raw)
                text = homo.payload_text(joined, text)
            elif homo.mac_imei(hex_str):
                text = homo.payload_text(hex_str, text)

    session_id = body.session_id
    if not session_id:
        session_id = await ensure_session(body.ip, body.addr, body.tcp_header)

    doc = {
        "addr": body.addr,
        "ip": body.ip,
        "session_id": session_id,
        "direction": body.direction,
        "text": text,
        "hex": hex_str,
        "decimal": body.decimal,
        "value_type": value_type,
        "int_value": _bson_safe_int(body.int_value),
        "frame_len": _bson_safe_int(frame_len),
        "tcp_header": _sanitize_for_mongo(body.tcp_header) if body.tcp_header else None,
        "encoding": body.encoding,
        "ts": now,
        "imei": (
            homo.mac_imei(hex_str)
            or (body.imei or "").strip()
            or homo.identification_code(text)
        ) or None,
    }
    _stamp_level(doc)
    try:
        inserted = await db.messages.insert_one(doc)
    except OverflowError:
        log.warning("int overflow en telemetry ip=%s; se guarda sin enteros grandes", body.ip)
        doc = _sanitize_for_mongo(doc)
        inserted = await db.messages.insert_one(doc)
    doc["_id"] = inserted.inserted_id

    # Contadores de sesión
    inc = {"rx_count": 1} if body.direction == "rx" else {"tx_count": 1}
    if value_type == "tcp_header":
        inc = {}
    update_session: dict[str, Any] = {
        "$set": {"last_seen": now, "addr": body.addr, "is_active": True},
        "$addToSet": {"addrs": body.addr},
    }
    if inc:
        update_session["$inc"] = inc
    await db.sessions.update_one({"session_id": session_id}, update_session, upsert=False)

    asyncio.create_task(_homologate_after_persist(doc))
    _enqueue_seguimiento(doc)
    asyncio.create_task(_comandos_on_rx(doc))

    device_set: dict[str, Any] = {
        "ip": body.ip,
        "is_connected": True,
        "last_seen": now,
        "last_direction": body.direction,
        "last_value_type": value_type,
        "last_hex": hex_str,
        "last_decimal": body.decimal,
        "session_id": session_id,
    }
    if body.tcp_header:
        device_set["tcp_header"] = body.tcp_header
    if doc.get("imei"):
        device_set["imei"] = doc.get("imei")
    await db.devices.update_one(
        {"addr": body.addr},
        {"$set": device_set},
        upsert=True,
    )

    await broadcast({"type": "message", **_jsonable(doc)})
    return {"ok": True, "session_id": session_id}


# ---------------------------------------------------------------------------
# Homologación POLLO → POST estándar (no bloquea el socket)
# ---------------------------------------------------------------------------

async def _mark_message(doc: dict[str, Any], fields: dict[str, Any]) -> None:
    mid = doc.get("_id")
    if not mid:
        return
    try:
        await db.messages.update_one({"_id": mid}, {"$set": fields})
    except Exception:
        log.exception("no se pudo marcar homologate_status")


async def _recent_duplicate(payload_hash: str, session_id: str | None) -> bool:
    window = homo.env_dedup_s()
    if window <= 0 or not payload_hash:
        return False
    since = (datetime.now(timezone.utc) - timedelta(seconds=window)).isoformat()
    q: dict[str, Any] = {
        "payload_hash": payload_hash,
        "status": "ok",
        "ts": {"$gte": since},
    }
    if session_id:
        q["session_id"] = session_id
    found = await db.homologate_log.find_one(q, {"_id": 1})
    return found is not None


async def _post_standard(payload: dict[str, Any]) -> tuple[int | None, str | None]:
    url = homo.env_url()
    last_err = None
    retries = homo.env_retries()
    timeout = homo.env_timeout()
    for attempt in range(1, retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as http:
                r = await http.post(url, json=payload)
            if 200 <= r.status_code < 300:
                return r.status_code, None
            last_err = f"http_{r.status_code}"
        except Exception as e:
            last_err = str(e)
        if attempt < retries:
            await asyncio.sleep(0.5 * attempt)
    return None, last_err


def _group_key(doc: dict[str, Any]) -> str:
    return _device_key(doc)


def _push_group(doc: dict[str, Any]) -> dict[str, Any] | None:
    if (doc.get("direction") or "rx").lower() != "rx":
        return None
    if (doc.get("value_type") or "") == "tcp_header":
        return None
    key = _group_key(doc)
    asm = _assemblers.get(key)
    if asm is None:
        asm = homo.FrameAssembler()
        _assemblers[key] = asm
    # d3 lleva el PPM_Now detectado en la cadena PGet, no el valor corregido.
    level = doc.get("level_raw")
    if level is None:
        level = homo.pget_level(homo.payload_text(doc.get("hex"), doc.get("text")))
    try:
        level_f = float(level) if level is not None else None
    except (TypeError, ValueError):
        level_f = None
    return asm.push(doc.get("ts"), doc.get("text"), level_f, doc.get("hex"))


async def _post_grouped(doc: dict[str, Any], payload: dict[str, Any]) -> None:
    payload_hash = homo.payload_hash(payload)
    url = homo.env_url()
    if not homo.env_enabled() or not url:
        await db.homologate_log.insert_one(
            {
                "ts": _now(),
                "i": payload.get("i"),
                "imei": doc.get("imei") or payload.get("i"),
                "status": "disabled",
                "error": "no_url" if not url else "disabled",
                "payload": payload,
                "payload_hash": payload_hash,
                "hour": homo.hour_key(doc.get("ts")),
                "session_id": doc.get("session_id"),
                "addr": doc.get("addr"),
                "ip": doc.get("ip"),
                "message_ts": doc.get("ts"),
                "source": "live",
            }
        )
        await _mark_message(
            doc,
            {
                "homologate_status": "disabled",
                "homologate_reason": "no_url" if not url else "disabled",
                "homologate_i": payload.get("i"),
            },
        )
        return
    if await _recent_duplicate(payload_hash, doc.get("session_id")):
        await _mark_message(
            doc,
            {"homologate_status": "skip", "homologate_reason": "duplicate", "homologate_hash": payload_hash},
        )
        return
    await _mark_message(doc, {"homologate_status": "pending", "homologate_hash": payload_hash})
    http_status, err = await _post_standard(payload)
    now = _now()
    log_doc = {
        "ts": now,
        "i": payload.get("i"),
        "opcodes": ["82A700", "82A701"],
        "host": homo.destination_host(url),
        "http_status": http_status,
        "error": err,
        "status": "ok" if http_status else "error",
        "payload_hash": payload_hash,
        "payload": payload,
        "hour": homo.hour_key(doc.get("ts")),
        "session_id": doc.get("session_id"),
        "addr": doc.get("addr"),
        "ip": doc.get("ip"),
        "imei": doc.get("imei"),
        "message_ts": doc.get("ts"),
        "source": "live",
    }
    await db.homologate_log.insert_one(log_doc)
    if http_status:
        await _mark_message(
            doc,
            {
                "homologate_status": "ok",
                "homologate_reason": "sent",
                "homologate_http": http_status,
                "homologate_i": payload.get("i"),
                "homologate_hash": payload_hash,
            },
        )
        log.info(
            "homologate ok i=%s host=%s http=%s nivel=%s",
            payload.get("i"),
            log_doc["host"],
            http_status,
            payload.get("d3"),
        )
    else:
        await _mark_message(
            doc,
            {
                "homologate_status": "error",
                "homologate_reason": err or "post_failed",
                "homologate_i": payload.get("i"),
                "homologate_hash": payload_hash,
            },
        )
        log.warning("homologate error i=%s err=%s", payload.get("i"), err)


async def _bridge_control_send(ip: str, addr: Any, message: str) -> tuple[bool, str | None]:
    try:
        async with httpx.AsyncClient(timeout=5.0) as http:
            response = await http.post(
                f"{BRIDGE_URL}/send",
                json={"ip": ip, "addr": addr, "message": message, "encoding": "string"},
            )
            data = response.json()
        if data.get("ok"):
            return True, None
        return False, data.get("error") or "send falló"
    except Exception as exc:
        return False, str(exc)


def _control_row(doc: dict[str, Any], ip: str, event: dict[str, Any]) -> dict[str, Any]:
    return {
        "ts": doc.get("ts") or _now(),
        "ip": ip,
        "addr": doc.get("addr"),
        "kind": event.get("kind"),
        "imei": doc.get("imei"),
        "sent": bool(event.get("sent")),
        "armed": bool(event.get("armed")),
        "ack": event.get("ack"),
        "ack_text": event.get("ack_text"),
        "token": event.get("token"),
        "send_error": event.get("send_error"),
        "error": event.get("error") if isinstance(event.get("error"), (int, float)) else None,
        "level": event.get("level"),
        "setpoint": event.get("setpoint"),
        "band": event.get("band"),
        "band_pct": event.get("band_pct"),
        "gap_s": event.get("gap_s"),
        "slope": event.get("slope"),
        "p": event.get("p"),
        "i": event.get("i"),
        "d": event.get("d"),
        "n": event.get("n"),
        "tx": event.get("tx"),
        "reason": event.get("reason"),
    }


async def _stamp_control_ack(token: str | None, ack: bool, ack_text: str | None, ts: str | None) -> bool:
    if not token:
        return False
    updated = await db.control_log.find_one_and_update(
        {"token": token, "ack": None},
        {"$set": {"ack": ack, "ack_text": ack_text, "ack_ts": ts or _now()}},
    )
    return updated is not None


async def _maybe_control(doc: dict[str, Any]) -> None:
    if (doc.get("direction") or "rx").lower() != "rx":
        return
    if (doc.get("value_type") or "") == "tcp_header":
        return
    code = str(doc.get("imei") or "").strip()
    ip = str(doc.get("ip") or "")
    if not code or not ip:
        return
    target = _targets.get(code)
    if target is not None:
        target["ip"] = ip
        target["addr"] = doc.get("addr")
    if not target or not target.get("enabled"):
        return
    try:
        setpoint = float(target.get("setpoint") or 130)
        band_pct = float(target.get("band_pct") if target.get("band_pct") is not None else 2)
        gap_s = float(target.get("gap_s") if target.get("gap_s") is not None else 120)
        now = homo._epoch(doc.get("ts"))
    except (TypeError, ValueError):
        return
    raw_level = doc.get("level_raw")
    if raw_level is None:
        raw_level = homo.pget_level(homo.payload_text(doc.get("hex"), doc.get("text")))
    try:
        level = float(raw_level) if raw_level is not None else None
    except (TypeError, ValueError):
        level = None
    if level is not None and level < 0:
        level = None

    state, event = ctrl.on_frame(
        _control_state.get(code),
        now=now,
        text=homo.payload_text(doc.get("hex"), doc.get("text")),
        level=level,
        setpoint=setpoint,
        band_pct=band_pct,
        gap_s=gap_s,
    )
    if event is None:
        _control_state[code] = state
        return

    if event.get("kind") == "ack":
        stamped = await _stamp_control_ack(
            event.get("token"),
            bool(event.get("ack")),
            event.get("ack_text"),
            doc.get("ts"),
        )
        if stamped:
            state.pop("ack_done", None)
            state.pop("ack_token", None)
        _control_state[code] = state
        return

    if event.get("kind") == "tx" and event.get("tx"):
        pending = dict(state.get("pending") or {})
        token = f"{ip}:{now:.3f}:{pending.get('n')}"
        event["token"] = token
        n = int(pending.get("n") or event.get("n") or 0)
        try:
            live = await _madurador_lookup(imei=code, addr=doc.get("addr"))
            live["imei"] = mcmd.norm_imei(code) or code
            live["addr"] = doc.get("addr") or live.get("addr")
            live["ip"] = ip or live.get("ip")
            if not live.get("dir"):
                raise ValueError("aún no hay dir del equipo")
            body = MaduradorCmdBody(imei=live["imei"], dir=live.get("dir"), cmd="RELE", n=1, t=n)
            job = await _enqueue_madurador(body, live, source="control", token=token)
            wire = str(job.get("wire") or f"{live['dir']}_RELE(1,{n})")
            event["tx"] = wire
            state["last_dose_t"] = now
            state.pop("pending", None)
            state["awaiting"] = {"n": n, "tx": wire, "token": token, "queue_id": job.get("queue_id")}
            event["sent"] = False
            event["armed"] = True
            event["reason"] = f"Server_Get: encola {wire} para TX string"
            log.info("control encola %s imei=%s ppm_now=%s", wire, code, event.get("level"))
        except Exception as exc:
            event["send"] = False
            event["sent"] = False
            event["send_error"] = str(exc)
            event["reason"] = f"Server_Get pero no se encoló la dosis: {exc}"
        _control_state[code] = state
        await db.control_log.insert_one(_control_row(doc, ip, event))
        return

    _control_state[code] = state
    await db.control_log.insert_one(_control_row(doc, ip, event))


async def _homologate_after_persist(doc: dict[str, Any]) -> None:
    """Corre en background: persistencia ya ocurrió."""
    try:
        await _maybe_control(doc)
        await _madurador_on_rx(doc)
        grouped = _push_group(doc)
        if grouped:
            await _post_grouped(doc, grouped)
            return
        classified = homo.classify_frame(doc)
        status = classified["status"]
        reason = classified["reason"]

        if status == "skip":
            await _mark_message(doc, {"homologate_status": "skip", "homologate_reason": reason})
            return
        if status == "incomplete":
            await _mark_message(
                doc,
                {
                    "homologate_status": "incomplete",
                    "homologate_reason": reason,
                    "homologate_opcodes": classified.get("opcodes") or [],
                },
            )
            log.info(
                "homologate incompleta ip=%s opcodes=%s reason=%s",
                doc.get("ip"),
                classified.get("opcodes"),
                reason,
            )
            return

        payload = classified.get("payload")
        payload_hash = classified.get("payload_hash")
        if not payload:
            await _mark_message(doc, {"homologate_status": "skip", "homologate_reason": "no_payload"})
            return

        url = homo.env_url()
        if not homo.env_enabled() or not url:
            await _mark_message(
                doc,
                {
                    "homologate_status": "disabled",
                    "homologate_reason": "no_url" if not url else "disabled",
                    "homologate_opcodes": classified.get("opcodes") or [],
                    "homologate_i": payload.get("i"),
                },
            )
            return

        if await _recent_duplicate(payload_hash, doc.get("session_id")):
            await _mark_message(
                doc,
                {
                    "homologate_status": "skip",
                    "homologate_reason": "duplicate",
                    "homologate_hash": payload_hash,
                },
            )
            return

        await _mark_message(doc, {"homologate_status": "pending", "homologate_hash": payload_hash})
        http_status, err = await _post_standard(payload)
        now = _now()
        log_doc = {
            "ts": now,
            "i": payload.get("i"),
            "opcodes": classified.get("opcodes") or [],
            "host": homo.destination_host(url),
            "http_status": http_status,
            "error": err,
            "status": "ok" if http_status else "error",
            "payload_hash": payload_hash,
            "payload": payload,
            "hour": homo.hour_key(doc.get("ts")),
            "session_id": doc.get("session_id"),
            "addr": doc.get("addr"),
            "ip": doc.get("ip"),
            "message_ts": doc.get("ts"),
            "source": "live",
        }
        await db.homologate_log.insert_one(log_doc)
        if http_status:
            await _mark_message(
                doc,
                {
                    "homologate_status": "ok",
                    "homologate_reason": "sent",
                    "homologate_http": http_status,
                    "homologate_i": payload.get("i"),
                    "homologate_hash": payload_hash,
                },
            )
            log.info(
                "homologate ok i=%s host=%s http=%s ip=%s",
                payload.get("i"),
                log_doc["host"],
                http_status,
                doc.get("ip"),
            )
        else:
            await _mark_message(
                doc,
                {
                    "homologate_status": "error",
                    "homologate_reason": err or "post_failed",
                    "homologate_i": payload.get("i"),
                    "homologate_hash": payload_hash,
                },
            )
            log.warning(
                "homologate error i=%s host=%s err=%s ip=%s",
                payload.get("i"),
                log_doc["host"],
                err,
                doc.get("ip"),
            )
    except Exception:
        log.exception("homologate task falló")
        await _mark_message(doc, {"homologate_status": "error", "homologate_reason": "internal"})


def _looks_decodable(doc: dict[str, Any]) -> bool:
    if (doc.get("direction") or "rx").lower() != "rx":
        return False
    if (doc.get("value_type") or "") == "tcp_header":
        return False
    text = str(doc.get("text") or "")
    upper = text.upper()
    return "82A7" in upper or '"D0' in upper or decode_rs.looks_rs_text(text)


def _decode_job_from_doc(doc: dict[str, Any]) -> dict[str, Any]:
    mid = doc.get("_id")
    return {
        "message_id": str(mid) if mid else None,
        "ts": doc.get("ts"),
        "text": doc.get("text"),
        "addr": doc.get("addr"),
        "ip": doc.get("ip"),
        "session_id": doc.get("session_id"),
        "enqueued_at": _now(),
    }


def _enqueue_seguimiento(doc: dict[str, Any]) -> None:
    """Encola decodificación. Independiente del POST de homologación."""
    if not _looks_decodable(doc):
        return
    _decode_q.append(_decode_job_from_doc(doc))
    _decode_wake.set()


async def _relay_names_for(ident: str | None) -> dict[int, str]:
    if not ident:
        return dict(decode_rs.DEFAULT_RELAY_NAMES)
    doc = await db.relay_labels.find_one({"ident": ident}, {"_id": 0, "names": 1})
    return decode_rs.merge_relay_names((doc or {}).get("names"))


def _decode_tracking(text: str, *, ts: str | None, relay_names: dict[Any, Any] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    unit = decode_tk.decode_unit_status(text, ts=ts)
    if unit:
        unit["kind"] = "mp5000"
        rows.append(unit)
    rows.extend(decode_rs.decode_rs_text(text, relay_names=relay_names, ts=ts))
    return rows


def _row_from_decoded(job: dict[str, Any], decoded: dict[str, Any]) -> dict[str, Any]:
    ts = job.get("ts") or decoded.get("ts")
    kind = decoded.get("kind") or "mp5000"
    snap = decoded.get("snapshot") or {}
    row: dict[str, Any] = {
        "ts": ts,
        "decoded_at": _now(),
        "date": homo.date_key(ts),
        "hour": homo.hour_key(ts),
        "kind": kind,
        "source": decoded.get("source") or kind,
        "i": decoded.get("i"),
        "addr": job.get("addr"),
        "ip": job.get("ip"),
        "session_id": job.get("session_id"),
        "message_id": job.get("message_id"),
        "snapshot": snap,
    }
    if kind == "mp5000":
        row.update(
            {
                "container_id": snap.get("container_id"),
                "opcodes": decoded.get("opcodes") or [],
                "crc_all_ok": decoded.get("crc_all_ok"),
                "sensors": decoded.get("sensors"),
                "control": decoded.get("control"),
                "io": decoded.get("io"),
                "caption": decoded.get("caption"),
                "alarms": decoded.get("alarms"),
            }
        )
    elif kind == "info":
        row.update({"screen": decoded.get("screen"), "field_count": decoded.get("field_count")})
    elif kind == "relay":
        row.update(
            {
                "node": decoded.get("node"),
                "relays": decoded.get("relays"),
                "analogs": decoded.get("analogs"),
                "humidity_pct": decoded.get("humidity_pct"),
                "humidity_setpoint_pct": decoded.get("humidity_setpoint_pct"),
            }
        )
    return _sanitize_for_mongo(row)


async def _save_seguimiento(job: dict[str, Any], *, notify: bool = True) -> dict[str, Any] | None:
    text = job.get("text") or ""
    ident = None
    objs = homo.split_json_objects(text)
    if objs:
        ident = str(objs[0].get("i") or "") or None
    names = await _relay_names_for(ident)
    decoded_rows = _decode_tracking(text, ts=job.get("ts"), relay_names=names)
    if not decoded_rows:
        return None
    mid = job.get("message_id")
    last = None
    saved = 0
    for decoded in decoded_rows:
        kind = decoded.get("kind") or "mp5000"
        if mid:
            exists = await db.seguimiento.find_one({"message_id": mid, "kind": kind}, {"_id": 1})
            if exists:
                continue
        row = _row_from_decoded(job, decoded)
        try:
            await db.seguimiento.insert_one(row)
        except Exception as e:
            if "E11000" in str(e) or "duplicate" in str(e).lower():
                continue
            raise
        last = row
        saved += 1
        if notify:
            await broadcast({"type": "seguimiento", **_jsonable(row)})
    if mid and saved:
        try:
            await db.messages.update_one(
                {"_id": ObjectId(mid)},
                {"$set": {"seguimiento": True, "seguimiento_date": last.get("date") if last else None}},
            )
        except Exception:
            log.exception("no se pudo marcar mensaje seguimiento")
    return last


async def _seguimiento_worker() -> None:
    """Proceso aparte del POST: decodifica y persiste datos de seguimiento."""
    while True:
        try:
            if not _decode_q:
                _decode_wake.clear()
                await _decode_wake.wait()
                continue
            job = _decode_q.popleft()
            await _save_seguimiento(job)
        except Exception:
            log.exception("seguimiento worker")
            await asyncio.sleep(0.2)


async def _backfill_seguimiento(limit: int = 2000) -> int:
    """Decodifica tramas RX ya guardadas que aún no están en seguimiento."""
    try:
        q = {
            "direction": "rx",
            "value_type": {"$ne": "tcp_header"},
            "seguimiento": {"$ne": True},
        }
        rows = await db.messages.find(q).sort("ts", -1).limit(limit).to_list(limit)
        n = 0
        for doc in reversed(rows):
            if not _looks_decodable(doc):
                continue
            try:
                if await _save_seguimiento(_decode_job_from_doc(doc), notify=False):
                    n += 1
            except Exception:
                log.exception("backfill seguimiento doc=%s", doc.get("_id"))
        if n:
            log.info("seguimiento backfill: %s decodificados", n)
        return n
    except Exception:
        log.exception("backfill seguimiento falló")
        return 0


# ---------------------------------------------------------------------------
# Comandos (ventanas TX + cola + registro)
# ---------------------------------------------------------------------------

def _cmd_ttl_cutoff() -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=cmdb.COMMAND_TTL_S)).isoformat()


async def _session_online(
    *, addr: str | None = None, ip: str | None = None, session_id: str | None = None
) -> dict[str, Any] | None:
    if session_id:
        found = await db.sessions.find_one({"session_id": session_id, "is_active": True})
        if found:
            return found
    if addr:
        found = await db.sessions.find_one({"addr": addr, "is_active": True})
        if found:
            return found
        found = await db.sessions.find_one({"addrs": addr, "is_active": True})
        if found:
            return found
    if ip:
        return await db.sessions.find_one({"ip": ip, "is_active": True}, sort=[("last_seen", -1)])
    return None


async def _is_online(addr: str | None, ip: str | None, session_id: str | None) -> tuple[bool, dict[str, Any] | None]:
    sess = await _session_online(addr=addr, ip=ip, session_id=session_id)
    if not sess:
        return False, None
    if addr:
        dev = await db.devices.find_one({"addr": addr}, {"is_connected": 1})
        if dev is not None and not dev.get("is_connected"):
            return False, sess
    return True, sess


def _window_open_for(addr: str | None, ip: str | None) -> dict[str, Any] | None:
    now = time.monotonic()
    if addr:
        w = _cmd_win.get(addr)
        if w and w.get("open") and float(w.get("until") or 0) > now:
            return w
    if ip:
        for w in _cmd_win.values():
            if w.get("ip") == ip and w.get("open") and float(w.get("until") or 0) > now:
                return w
    return None


def _built_comando(body: ComandoBody) -> dict[str, Any]:
    ident = (body.ident or cmdb.IDENT_DEFAULT).strip() or cmdb.IDENT_DEFAULT
    kind = (body.kind or "mp5000_write").strip()
    if kind == "mp5000_write":
        if body.idx is None:
            raise HTTPException(400, "idx requerido")
        return cmdb.build_mp5000(int(body.idx), body.value, body.fp, ident)
    if kind == "relay_set":
        if not body.bits:
            raise HTTPException(400, "bits requerido (10 dígitos 0/1)")
        return cmdb.build_relay(body.bits, ident)
    if kind == "relay_pot":
        if body.pot is None:
            raise HTTPException(400, "pot requerido (0..1000)")
        return cmdb.build_pot(int(body.pot), ident)
    if kind == "pantalla_cmd":
        if body.reglas:
            built = regl.build_program(body.reglas, ident=ident, modo=body.modo or "DEC")
        elif body.hex:
            hx = "".join(str(body.hex).split()).upper()
            if not hx or len(hx) % 2:
                raise HTTPException(400, "hex de programa inválido")
            rs = regl.PREFIJO + hx
            payload = {"i": ident, "rs": rs}
            built = {
                "kind": "pantalla_cmd",
                "i": ident,
                "rs": rs,
                "payload": payload,
                "hex": hx,
                "line": cmdb.encode_line(payload),
                "label": body.label or "PANTALLA_CMD",
                "timed": True,
                "ok": True,
                "errors": [],
            }
        else:
            raise HTTPException(400, "reglas o hex requerido")
        if not built.get("ok", True):
            raise HTTPException(400, "; ".join(built.get("errors") or ["programa inválido"]))
        if body.label:
            built["label"] = body.label
        return built
    raise HTTPException(400, "kind no soportado")


async def _expire_comandos() -> int:
    cutoff = _cmd_ttl_cutoff()
    q = {
        "status": {"$in": ["queued", "window_wait", "reference"]},
        "enqueued_at": {"$lt": cutoff},
    }
    rows = await db.comandos.find(q).to_list(500)
    now = _now()
    n = 0
    for row in rows:
        await db.comandos.update_one(
            {"_id": row["_id"]},
            {"$set": {"status": "canceled", "reason": "expired_2h", "canceled_at": now}},
        )
        n += 1
    if n:
        log.info("comandos: %s cancelados por TTL 2h", n)
        await broadcast({"type": "comando", "action": "expired", "count": n})
    return n


async def _comandos_janitor() -> None:
    while True:
        try:
            await _expire_comandos()
        except Exception:
            log.exception("comandos janitor")
        await asyncio.sleep(30)


async def _comandos_on_rx(doc: dict[str, Any]) -> None:
    try:
        if (doc.get("direction") or "rx").lower() != "rx":
            return
        action = cmdb.classify_window(doc.get("text") or "")
        if not action:
            return
        addr = doc.get("addr") or ""
        if action == "close":
            prev = _cmd_win.get(addr) or {}
            _cmd_win[addr] = {
                "open": False,
                "name": None,
                "until": 0,
                "ip": doc.get("ip"),
                "session_id": doc.get("session_id"),
            }
            if prev.get("open"):
                await broadcast({"type": "comando", "action": "window_close", "addr": addr})
            return
        _cmd_win[addr] = {
            "open": True,
            "name": action,
            "until": time.monotonic() + cmdb.TX_BUDGET_S,
            "ip": doc.get("ip"),
            "session_id": doc.get("session_id"),
            "opened_at": _now(),
        }
        await broadcast({"type": "comando", "action": "window_open", "window": action, "addr": addr})
        await _try_send_one_comando(addr=addr, ip=doc.get("ip"), window=action)
    except Exception:
        log.exception("comandos on_rx")


async def _bridge_send_line(addr: str | None, ip: str | None, line: str) -> dict[str, Any]:
    payload: dict[str, Any] = {"message": line, "encoding": "string"}
    if addr:
        payload["addr"] = addr
    if ip:
        payload["ip"] = ip
    async with httpx.AsyncClient(timeout=5.0) as http:
        r = await http.post(f"{BRIDGE_URL}/send", json=payload)
        data = r.json()
    if data.get("ok") or not ip or not addr:
        return data
    async with httpx.AsyncClient(timeout=5.0) as http:
        r = await http.post(
            f"{BRIDGE_URL}/send",
            json={"ip": ip, "message": line, "encoding": "string"},
        )
        return r.json()


async def _try_send_one_comando(*, addr: str | None, ip: str | None, window: str) -> dict[str, Any] | None:
    async with _cmd_lock:
        await _expire_comandos()
        online, sess = await _is_online(addr, ip, None)
        if not online:
            return None
        q: dict[str, Any] = {"status": {"$in": ["queued", "window_wait"]}}
        if addr:
            q["$or"] = [{"addr": addr}, {"ip": ip}] if ip else [{"addr": addr}]
        elif ip:
            q["ip"] = ip
        else:
            return None
        job = await db.comandos.find_one(q, sort=[("enqueued_at", 1)])
        if not job:
            return None
        win = _window_open_for(addr, ip)
        if not win:
            await db.comandos.update_one({"_id": job["_id"]}, {"$set": {"status": "window_wait"}})
            return None
        line = cmdb.encode_line(job.get("payload") or {"i": job.get("i"), "rs": job.get("rs")})
        try:
            result = await _bridge_send_line(job.get("addr") or addr, job.get("ip") or ip, line)
        except Exception as e:
            await db.comandos.update_one(
                {"_id": job["_id"]},
                {"$set": {"status": "error", "reason": str(e), "sent_at": _now()}},
            )
            await broadcast({"type": "comando", "action": "error", "id": str(job.get("queue_id") or job["_id"])})
            return None
        ok = bool(result.get("ok"))
        now = _now()
        await db.comandos.update_one(
            {"_id": job["_id"]},
            {
                "$set": {
                    "status": "sent" if ok else "error",
                    "reason": None if ok else (result.get("error") or "send_failed"),
                    "sent_at": now,
                    "window_used": win.get("name") or window,
                    "http": result,
                    "session_id": job.get("session_id") or (sess or {}).get("session_id"),
                }
            },
        )
        snap = await db.comandos.find_one({"_id": job["_id"]}, {"_id": 0})
        await broadcast({"type": "comando", "action": "sent" if ok else "error", **(snap or {})})
        log.info("comando %s i=%s rs=%s win=%s", "ok" if ok else "error", job.get("i"), job.get("rs"), win.get("name"))
        return snap


async def _latest_by_kind(ident: str | None, ip: str | None) -> dict[str, Any]:
    q: dict[str, Any] = {}
    if ident:
        q["i"] = ident
    if ip:
        q["ip"] = ip
    out: dict[str, Any] = {}
    for kind in ("info", "relay", "mp5000"):
        row = await db.seguimiento.find_one({**q, "kind": kind}, {"_id": 0}, sort=[("ts", -1)])
        if row:
            out[kind] = row
    return out


def _candidate_from_doc(doc: dict[str, Any]) -> dict[str, Any] | None:
    classified = homo.classify_frame(doc)
    if classified["status"] != "ready" or not classified.get("payload"):
        return None
    return {
        "message_id": str(doc.get("_id") or ""),
        "ts": doc.get("ts"),
        "hour": homo.hour_key(doc.get("ts")),
        "addr": doc.get("addr"),
        "ip": doc.get("ip"),
        "session_id": doc.get("session_id"),
        "i": classified["payload"].get("i"),
        "opcodes": classified.get("opcodes") or [],
        "payload": classified["payload"],
        "payload_hash": classified.get("payload_hash"),
        "homologate_status": doc.get("homologate_status"),
    }


async def _scan_candidates(
    *,
    addr: str | None = None,
    ip: str | None = None,
    session_id: str | None = None,
    date: str | None = None,
    hour: str | None = None,
    limit: int = 5000,
) -> list[dict[str, Any]]:
    scan_date = date
    if hour and not scan_date and len(hour) >= 10:
        scan_date = hour[:10]
    q = _history_query(session_id=session_id, addr=addr, ip=ip, date=scan_date)
    q["direction"] = "rx"
    q["value_type"] = {"$ne": "tcp_header"}
    limit = max(1, min(limit, 10000))
    cursor = db.messages.find(q).sort("ts", 1).limit(limit)
    rows = await cursor.to_list(limit)
    out: list[dict[str, Any]] = []
    for doc in rows:
        item = _candidate_from_doc(doc)
        if not item:
            continue
        if hour and item["hour"] != hour:
            continue
        out.append(item)
    return out


def _queue_snapshot() -> dict[str, Any]:
    pending = [x for x in _queue if x.get("status") == "queued"]
    by_hour: dict[str, int] = {}
    for item in pending:
        hk = item.get("hour") or "?"
        by_hour[hk] = by_hour.get(hk, 0) + 1
    return {
        "configured": bool(homo.env_url()),
        "enabled": homo.env_enabled(),
        "host": homo.destination_host(),
        "interval_s": homo.env_queue_interval_s(),
        "running": _queue_state["running"],
        "paused": _queue_state["paused"],
        "pending": len(pending),
        "sending": _queue_state["sending"],
        "sent": _queue_state["sent"],
        "errors": _queue_state["errors"],
        "enqueued": _queue_state["enqueued"],
        "last_sent_at": _queue_state["last_sent_at"],
        "hours": by_hour,
    }


async def _restore_homologate_queue() -> None:
    try:
        rows = await db.homologate_queue.find({"status": "queued"}).sort("enqueued_at", 1).to_list(2000)
    except Exception:
        return
    for row in rows:
        item = {
            "queue_id": row.get("queue_id"),
            "message_id": row.get("message_id"),
            "hour": row.get("hour"),
            "payload": row.get("payload"),
            "payload_hash": row.get("payload_hash"),
            "i": row.get("i"),
            "status": "queued",
        }
        if item["queue_id"] and item.get("payload"):
            _queue.append(item)
    if _queue:
        _queue_wake.set()
        log.info("cola homologate restaurada: %s pendientes", len(_queue))


async def _enqueue_candidates(items: list[dict[str, Any]]) -> dict[str, Any]:
    added = 0
    skipped = 0
    async with _queue_lock:
        pending_hashes = {x.get("payload_hash") for x in _queue if x.get("status") == "queued"}
        if _queue_state.get("sending") and _queue_state["sending"].get("payload_hash"):
            pending_hashes.add(_queue_state["sending"]["payload_hash"])
        for item in items:
            ph = item.get("payload_hash")
            if not item.get("payload"):
                skipped += 1
                continue
            if ph and ph in pending_hashes:
                skipped += 1
                continue
            queue_id = str(uuid.uuid4())
            job = {
                "queue_id": queue_id,
                "message_id": item.get("message_id"),
                "hour": item.get("hour"),
                "payload": item["payload"],
                "payload_hash": ph,
                "i": item.get("i"),
                "addr": item.get("addr"),
                "ip": item.get("ip"),
                "status": "queued",
                "enqueued_at": _now(),
            }
            _queue.append(job)
            pending_hashes.add(ph)
            added += 1
            _queue_state["enqueued"] += 1
            try:
                await db.homologate_queue.insert_one(dict(job))
            except Exception:
                log.exception("no se persistió item de cola")
    if added:
        _queue_wake.set()
    return {"added": added, "skipped": skipped, "pending": sum(1 for x in _queue if x.get("status") == "queued")}


async def _homologate_queue_worker() -> None:
    _queue_state["running"] = True
    while True:
        try:
            if _queue_state["paused"] or not any(x.get("status") == "queued" for x in _queue):
                _queue_wake.clear()
                await _queue_wake.wait()
                continue
            async with _queue_lock:
                job = next((x for x in _queue if x.get("status") == "queued"), None)
                if job:
                    job["status"] = "sending"
                    _queue_state["sending"] = {
                        "i": job.get("i"),
                        "hour": job.get("hour"),
                        "payload_hash": job.get("payload_hash"),
                    }
            if not job:
                continue
            last = _queue_state.get("last_sent_at")
            gap = homo.env_queue_interval_s()
            if last and gap > 0:
                wait = gap - (time.monotonic() - last)
                if wait > 0:
                    await asyncio.sleep(wait)
            if not homo.env_enabled() or not homo.env_url():
                http_status, err = None, "no_url"
            else:
                http_status, err = await _post_standard(job["payload"])
            now = _now()
            ok = bool(http_status)
            log_doc = {
                "ts": now,
                "i": job.get("i"),
                "opcodes": list((job.get("payload") or {}).keys()),
                "host": homo.destination_host(),
                "http_status": http_status,
                "error": err,
                "status": "ok" if ok else "error",
                "payload_hash": job.get("payload_hash"),
                "payload": job.get("payload"),
                "hour": job.get("hour"),
                "message_id": job.get("message_id"),
                "addr": job.get("addr"),
                "ip": job.get("ip"),
                "source": "queue",
            }
            try:
                await db.homologate_log.insert_one(log_doc)
                await db.homologate_queue.update_one(
                    {"queue_id": job["queue_id"]},
                    {"$set": {"status": "ok" if ok else "error", "http_status": http_status, "error": err, "sent_at": now}},
                )
                if job.get("message_id"):
                    try:
                        mid = ObjectId(job["message_id"])
                        await db.messages.update_one(
                            {"_id": mid},
                            {
                                "$set": {
                                    "homologate_status": "ok" if ok else "error",
                                    "homologate_reason": "queue_sent" if ok else (err or "queue_error"),
                                    "homologate_http": http_status,
                                    "homologate_i": job.get("i"),
                                }
                            },
                        )
                    except Exception:
                        pass
            except Exception:
                log.exception("cola homologate: no se pudo auditar")
            async with _queue_lock:
                job["status"] = "ok" if ok else "error"
                try:
                    _queue.remove(job)
                except ValueError:
                    pass
                _queue_state["sending"] = None
                _queue_state["last_sent_at"] = time.monotonic()
                if ok:
                    _queue_state["sent"] += 1
                else:
                    _queue_state["errors"] += 1
            log.info(
                "cola homologate %s i=%s hour=%s pending=%s",
                "ok" if ok else f"error:{err}",
                job.get("i"),
                job.get("hour"),
                sum(1 for x in _queue if x.get("status") == "queued"),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("cola homologate worker")
            await asyncio.sleep(1)


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------

def _madurador_key(imei: str | None, addr: str | None) -> str:
    return str(imei or addr or "").strip()


async def _load_madurador_state() -> None:
    _madurador_live.clear()
    cursor = db.madurador_state.find({})
    async for doc in cursor:
        key = _madurador_key(doc.get("imei"), doc.get("addr"))
        if key:
            doc.pop("_id", None)
            _madurador_live[key] = doc


async def _save_madurador_state(state: dict[str, Any]) -> None:
    key = _madurador_key(state.get("imei"), state.get("addr"))
    if not key:
        return
    _madurador_live[key] = state
    await db.madurador_state.update_one(
        {"imei": state.get("imei") or key},
        {"$set": {k: v for k, v in state.items() if k != "_id"}},
        upsert=True,
    )


def _imei_same(left: str | None, right: str | None) -> bool:
    a = mcmd.norm_imei(left)
    b = mcmd.norm_imei(right)
    return bool(a) and a == b


def _madurador_find(
    *,
    imei: str | None = None,
    dir_device: str | None = None,
    addr: str | None = None,
) -> dict[str, Any] | None:
    want = mcmd.norm_imei(imei) if imei else ""
    if want and want in _madurador_live:
        return dict(_madurador_live[want])
    if imei and imei in _madurador_live:
        return dict(_madurador_live[imei])
    for state in _madurador_live.values():
        if want and _imei_same(state.get("imei"), want):
            return dict(state)
        if dir_device and str(state.get("dir") or "") == dir_device:
            return dict(state)
        if addr and state.get("addr") == addr:
            return dict(state)
    return None


async def _madurador_lookup(
    *,
    imei: str | None = None,
    dir_device: str | None = None,
    addr: str | None = None,
) -> dict[str, Any]:
    want = mcmd.norm_imei(imei) if imei else ""
    state = _madurador_find(imei=want or imei, dir_device=dir_device, addr=addr) or {}
    if want:
        doc = await db.madurador_state.find_one({"imei": want}, {"_id": 0})
        if not doc:
            doc = await db.madurador_state.find_one(
                {"imei": {"$regex": f"^{want}$", "$options": "i"}},
                {"_id": 0},
            )
        if doc:
            state = {**doc, **state}
        if not state.get("dir") or not state.get("addr"):
            pget = await db.madurador_pget.find_one({"imei": want}, {"_id": 0}, sort=[("ts", -1)])
            if pget:
                state.setdefault("imei", pget.get("imei") or want)
                if pget.get("dir") and not state.get("dir"):
                    state["dir"] = pget["dir"]
                if pget.get("addr") and not state.get("addr"):
                    state["addr"] = pget["addr"]
                if pget.get("ip") and not state.get("ip"):
                    state["ip"] = pget["ip"]
        dev = await db.devices.find_one({"imei": want}, sort=[("last_seen", -1)])
        if not dev:
            dev = await db.devices.find_one(
                {"imei": {"$regex": f"^{want}$", "$options": "i"}},
                sort=[("last_seen", -1)],
            )
        if dev:
            state.setdefault("imei", mcmd.norm_imei(dev.get("imei")) or want)
            if dev.get("dir") and not state.get("dir"):
                state["dir"] = dev["dir"]
            if dev.get("addr"):
                state["addr"] = dev["addr"]
            if dev.get("ip"):
                state["ip"] = dev["ip"]
            if dev.get("session_id") and not state.get("session_id"):
                state["session_id"] = dev["session_id"]
    elif dir_device and not state:
        doc = await db.madurador_state.find_one({"dir": dir_device}, {"_id": 0})
        if doc:
            state = dict(doc)
    elif addr and not state:
        doc = await db.madurador_state.find_one({"addr": addr}, {"_id": 0})
        if doc:
            state = dict(doc)
        else:
            dev = await db.devices.find_one({"addr": addr})
            if dev:
                state = {
                    "imei": mcmd.norm_imei(dev.get("imei")) or dev.get("imei"),
                    "dir": dev.get("dir"),
                    "addr": dev.get("addr"),
                    "ip": dev.get("ip"),
                    "session_id": dev.get("session_id"),
                }
    if want and not state.get("imei"):
        state["imei"] = want
    return state


SENT_CONFIRM_S = 45


def _orders_tx_enabled() -> bool:
    raw = homo._runtime.get("orders_tx_enabled")
    if raw is None:
        return True
    return bool(raw)


async def _expire_madurador() -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=mcmd.COMMAND_TTL_S)).isoformat()
    sent_cut = (datetime.now(timezone.utc) - timedelta(seconds=SENT_CONFIRM_S)).isoformat()
    rows = await db.madurador_cmds.find(
        {"status": {"$in": ["queued", "reference"]}, "enqueued_at": {"$lt": cutoff}}
    ).to_list(1000)
    hung = await db.madurador_cmds.find(
        {"status": "sent", "sent_at": {"$lt": sent_cut}}
    ).to_list(200)
    now = _now()
    n = 0
    for row in rows:
        await db.madurador_cmds.update_one(
            {"_id": row["_id"], "status": {"$in": ["queued", "reference"]}},
            {"$set": {"status": "canceled", "reason": "expired_3m", "canceled_at": now}},
        )
        n += 1
    for row in hung:
        await db.madurador_cmds.update_one(
            {"_id": row["_id"], "status": "sent"},
            {"$set": {"status": "unconfirmed", "reason": "sin_respuesta_serial", "confirmed_at": now}},
        )
        n += 1
    return n


async def _madurador_janitor() -> None:
    while True:
        try:
            await _expire_madurador()
        except Exception:
            log.exception("madurador janitor")
        await asyncio.sleep(30)


def _madurador_job_query(
    *,
    imei: str | None = None,
    dir_device: str | None = None,
    status: str | None = None,
    cmd: str | None = None,
    queue_id: str | None = None,
    executed: bool | None = None,
    hours: float | None = None,
    date: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {}
    if queue_id:
        q["queue_id"] = queue_id.strip()
    if imei:
        q["imei"] = mcmd.norm_imei(imei) or imei.strip()
    if dir_device:
        q["dir"] = dir_device.strip()
    if cmd:
        q["cmd"] = cmd.strip()
    if status and status != "all":
        q["status"] = status
    elif executed is True:
        q["status"] = {"$in": ["sent", "confirmed", "unconfirmed"]}
    elif executed is False:
        q["status"] = {"$in": ["queued", "reference"]}
    span: dict[str, str] = {}
    if date:
        start, end = _day_bounds(date)
        span = {"$gte": start, "$lt": end}
    elif date_from or date_to:
        if date_from:
            span["$gte"] = _day_bounds(date_from)[0]
        if date_to:
            span["$lt"] = _day_bounds(date_to)[1]
    elif hours is not None:
        window = max(0.25, min(float(hours), 24 * 31))
        span["$gte"] = (datetime.now(timezone.utc) - timedelta(hours=window)).isoformat()
    if span:
        q["enqueued_at"] = span
    return q


def _madurador_public(row: dict[str, Any]) -> dict[str, Any]:
    out = _jsonable(row)
    status = str(out.get("status") or "")
    replies = list(out.get("replies") or [])
    out["executed"] = status in {"sent", "confirmed", "unconfirmed"}
    out["confirmed"] = status == "confirmed"
    out["reply_count"] = len(replies)
    out["last_reply"] = out.get("ack_text") or ((replies[-1] or {}).get("text") if replies else None)
    return out


async def _madurador_capture_reply(state: dict[str, Any], doc: dict[str, Any], text: str) -> None:
    q: dict[str, Any] = {"status": "sent"}
    if state.get("imei"):
        q["imei"] = mcmd.norm_imei(state.get("imei")) or state["imei"]
    elif state.get("dir"):
        q["dir"] = state["dir"]
    else:
        return
    job = await db.madurador_cmds.find_one(q, sort=[("sent_at", -1)])
    if not job:
        return
    reply = {
        "ts": doc.get("ts") or _now(),
        "text": str(text or "")[:2000],
        "hex": str(doc.get("hex") or "")[:4000],
        "addr": doc.get("addr") or state.get("addr"),
    }
    await db.madurador_cmds.update_one(
        {"_id": job["_id"]},
        {"$push": {"replies": {"$each": [reply], "$slice": -30}}},
    )


async def _madurador_confirm(state: dict[str, Any], text: str, pget: dict[str, Any] | None) -> None:
    q: dict[str, Any] = {"status": "sent"}
    if state.get("dir"):
        q["dir"] = state["dir"]
    elif state.get("imei"):
        q["imei"] = state["imei"]
    else:
        q["addr"] = state.get("addr")
    rows = await db.madurador_cmds.find(q).sort("sent_at", -1).to_list(20)
    now = _now()
    resumed = mcmd.pause_event(text) == "resume" or mcmd.is_server_get(text) or bool(pget)
    if resumed:
        state["saw_resume"] = True
        state["paused"] = False
    for job in rows:
        ok = False
        if job.get("confirm") == "ack" and mcmd.ack_matches(job, text):
            ok = True
        elif job.get("confirm") == "dir" and mcmd.dir_from_text(text) == job.get("value"):
            ok = True
        elif job.get("confirm") in {"pget", "reefer"} and pget and mcmd.pget_confirms(job, pget):
            ok = True
        elif job.get("confirm") == "reefer" and resumed:
            continue
        if not ok:
            if pget and job.get("confirm") == "pget" and int(job.get("attempts") or 1) < 2:
                await db.madurador_cmds.update_one(
                    {"_id": job["_id"]},
                    {"$set": {"status": "queued", "reason": "pget_mismatch", "attempts": 2}},
                )
            elif pget and job.get("confirm") == "pget":
                await db.madurador_cmds.update_one(
                    {"_id": job["_id"]},
                    {"$set": {"status": "unconfirmed", "confirmed_at": now, "pget": pget}},
                )
            continue
        await db.madurador_cmds.update_one(
            {"_id": job["_id"]},
            {"$set": {"status": "confirmed", "confirmed_at": now, "ack_text": text[:2000]}},
        )
        if job.get("kind") == "set_dir" and job.get("value"):
            state["dir"] = job.get("value")
        if job.get("source") == "control" and job.get("token"):
            await _stamp_control_ack(job.get("token"), True, text[:240], now)
            code = str(job.get("imei") or "")
            ctrl_state = dict(_control_state.get(code) or {})
            ctrl_state.pop("awaiting", None)
            _control_state[code] = ctrl_state
        await broadcast({"type": "madurador", "action": "confirmed", "queue_id": job.get("queue_id")})


async def _madurador_send_next(state: dict[str, Any]) -> bool:
    await _expire_madurador()
    if not _orders_tx_enabled():
        return False
    addr = state.get("addr")
    ip = state.get("ip")
    if not addr and not ip:
        return False
    inflight_q: dict[str, Any] = {"status": "sent"}
    if state.get("imei"):
        inflight_q["imei"] = mcmd.norm_imei(state.get("imei")) or state["imei"]
    elif state.get("dir"):
        inflight_q["dir"] = state["dir"]
    inflight = await db.madurador_cmds.find_one(inflight_q, sort=[("sent_at", -1)])
    if inflight:
        return False
    if not state.get("dir") and state.get("imei"):
        pending = await db.madurador_cmds.find_one(
            {"status": {"$in": ["queued", "reference"]}, "imei": state["imei"]},
            sort=[("enqueued_at", 1)],
        )
        if pending and pending.get("dir"):
            state["dir"] = pending["dir"]
    q: dict[str, Any] = {"status": {"$in": ["queued", "reference"]}}
    if state.get("imei"):
        q["imei"] = mcmd.norm_imei(state.get("imei")) or state["imei"]
    elif state.get("dir"):
        q["dir"] = state["dir"]
    else:
        return False
    job = None
    for _ in range(50):
        job = await db.madurador_cmds.find_one(q, sort=[("enqueued_at", 1)])
        if not job and state.get("dir"):
            job = await db.madurador_cmds.find_one(
                {"status": {"$in": ["queued", "reference"]}, "dir": state["dir"]},
                sort=[("enqueued_at", 1)],
            )
        if not job:
            return False
        try:
            age_s = (datetime.now(timezone.utc) - datetime.fromisoformat(str(job.get("enqueued_at")).replace("Z", "+00:00"))).total_seconds()
        except (TypeError, ValueError):
            age_s = 0
        if age_s > mcmd.COMMAND_TTL_S:
            await db.madurador_cmds.update_one(
                {"_id": job["_id"], "status": {"$in": ["queued", "reference"]}},
                {"$set": {"status": "canceled", "reason": "expired_3m", "canceled_at": _now()}},
            )
            job = None
            continue
        break
    if not job:
        return False
    if job.get("imei") and state.get("imei") and not _imei_same(job.get("imei"), state.get("imei")):
        return False
    if job.get("dir") and not state.get("dir"):
        state["dir"] = job["dir"]
    if not job.get("wire") and state.get("dir"):
        job = await _complete_madurador_job(job, state)
    if not state.get("dir") and not job.get("dir"):
        return False
    wire = str(job.get("wire") or "")
    if not wire:
        return False
    try:
        result = await _bridge_send_line(addr, ip, wire + "\r\n")
    except Exception as exc:
        await db.madurador_cmds.update_one(
            {"_id": job["_id"]},
            {"$set": {"status": "error", "reason": str(exc), "sent_at": _now()}},
        )
        return False
    ok = bool(result.get("ok"))
    if ok and job.get("kind") == "tw":
        state["saw_resume"] = False
        await _save_madurador_state(state)
    await db.madurador_cmds.update_one(
        {"_id": job["_id"]},
        {
            "$set": {
                "status": "sent" if ok else "error",
                "reason": None if ok else (result.get("error") or "send_failed"),
                "sent_at": _now(),
                "addr": result.get("addr") or addr,
                "http": result,
            }
        },
    )
    await broadcast({
        "type": "madurador",
        "action": "sent" if ok else "error",
        "queue_id": job.get("queue_id"),
        "wire": wire,
    })
    if ok and job.get("source") == "control" and job.get("token"):
        await db.control_log.update_one(
            {"token": job.get("token")},
            {"$set": {"sent": True, "tx": wire, "reason": f"tras Server_Get se envió {wire}"}},
        )
    log.info("madurador %s dir=%s wire=%s", "ok" if ok else "error", job.get("dir"), wire)
    return ok


async def _madurador_on_rx(doc: dict[str, Any]) -> bool:
    """Actualiza el equipo y, si llegó Server_Get, manda una orden de su cola."""
    if (doc.get("direction") or "rx").lower() != "rx":
        return False
    if (doc.get("value_type") or "") == "tcp_header":
        return False
    text = mcmd.frame_text(doc.get("hex"), doc.get("text"))
    imei = str(doc.get("imei") or "").strip()
    addr = str(doc.get("addr") or "")
    key = _madurador_key(imei, addr)
    if not key:
        return False
    async with _madurador_lock:
        state = dict(_madurador_live.get(key) or _madurador_find(imei=imei, addr=addr) or {})
        state["imei"] = imei or state.get("imei")
        state["addr"] = addr or state.get("addr")
        state["ip"] = doc.get("ip") or state.get("ip")
        state["session_id"] = doc.get("session_id") or state.get("session_id")
        state["last_seen"] = doc.get("ts") or _now()
        found_dir = mcmd.dir_from_text(text)
        if found_dir:
            state["dir"] = found_dir
        pget = mcmd.parse_pget(text)
        if pget:
            state["pget"] = pget
            state["pget_at"] = state["last_seen"]
            if pget.get("dir"):
                state["dir"] = pget["dir"]
            await db.madurador_pget.insert_one({
                "ts": state["last_seen"],
                "imei": state.get("imei"),
                "dir": state.get("dir"),
                "addr": state.get("addr"),
                "ip": state.get("ip"),
                "ppm_now": pget.get("ppm_now"),
                "p_co2": pget.get("p_co2"),
                "t_retorno": pget.get("t_retorno"),
                "t_suministro": pget.get("t_suministro"),
                "values": {k: v for k, v in pget.items() if k not in {"raw", "fields"}},
            })
        event = mcmd.pause_event(text)
        if event == "pause":
            state["paused"] = True
        elif event == "resume" or mcmd.is_server_get(text):
            state["paused"] = False
            state["saw_resume"] = True
        await _save_madurador_state(state)
        if addr and state.get("dir"):
            await db.devices.update_one({"addr": addr}, {"$set": {"dir": state["dir"], "imei": state.get("imei")}})
        if state.get("dir"):
            await _complete_madurador_pending(state)
        await _expire_madurador()
        await _madurador_capture_reply(state, doc, text)
        await _madurador_confirm(state, text, pget)
        if not mcmd.is_server_get(text):
            return False
        return await _madurador_send_next(state)


async def _complete_madurador_job(job: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    built = mcmd.build(
        state["dir"],
        str(job.get("cmd") or ""),
        value=job.get("value"),
        writes=job.get("writes"),
        n=job.get("n"),
        t=job.get("t"),
    )
    patch = {
        "dir": built["dir"],
        "addr": state.get("addr") or job.get("addr"),
        "ip": state.get("ip") or job.get("ip"),
        "imei": state.get("imei") or job.get("imei"),
        "cmd": built.get("cmd"),
        "kind": built.get("kind"),
        "wire": built.get("wire"),
        "value": built.get("value") if built.get("value") is not None else job.get("value"),
        "n": built.get("n") if built.get("n") is not None else job.get("n"),
        "t": built.get("t") if built.get("t") is not None else job.get("t"),
        "writes": built.get("writes") if built.get("writes") is not None else job.get("writes"),
        "pget": built.get("pget"),
        "confirm": built.get("confirm"),
        "ack": built.get("ack"),
        "label": built.get("label"),
        "reason": None if job.get("reason") == "waiting_dir" else job.get("reason"),
    }
    await db.madurador_cmds.update_one({"queue_id": job.get("queue_id")}, {"$set": patch})
    job.update(patch)
    return job


async def _complete_madurador_pending(state: dict[str, Any]) -> None:
    if not state.get("dir") or not state.get("imei"):
        return
    imei = mcmd.norm_imei(state.get("imei")) or state["imei"]
    rows = await db.madurador_cmds.find({
        "status": {"$in": ["queued", "reference"]},
        "imei": imei,
        "$or": [{"wire": None}, {"wire": ""}, {"dir": None}, {"dir": ""}, {"reason": "waiting_dir"}],
    }).to_list(50)
    for row in rows:
        try:
            await _complete_madurador_job(row, state)
        except ValueError:
            log.exception("no se pudo armar la orden pendiente %s", row.get("queue_id"))


async def _madurador_resolve(body: "MaduradorCmdBody") -> dict[str, Any]:
    imei = mcmd.norm_imei(body.imei) if body.imei else ""
    dir_device = (body.dir or "").strip()
    addr = (body.addr or "").strip()
    if not imei and not dir_device and not addr:
        raise HTTPException(400, "indique imei: es el dato que identifica al equipo")
    state = await _madurador_lookup(imei=imei or None, dir_device=dir_device or None, addr=addr or None)
    if dir_device:
        state["dir"] = mcmd.clean_dir(dir_device)
    if imei:
        state["imei"] = imei
    if addr and not state.get("addr"):
        state["addr"] = addr
    if body.ip and not state.get("ip"):
        state["ip"] = body.ip
    if imei and not state.get("dir") and not state.get("addr") and not _madurador_find(imei=imei):
        seen = await db.devices.find_one({"imei": imei}) or await db.madurador_state.find_one({"imei": imei})
        if not seen:
            raise HTTPException(400, f"no hay un equipo detectado con imei {imei}")
    if not state.get("imei") and not state.get("addr") and not state.get("ip"):
        raise HTTPException(400, "indique imei, addr o un equipo ya visto")
    if state.get("dir"):
        for other in _madurador_live.values():
            other_dir = str(other.get("dir") or "")
            if other_dir and mcmd.names_collide(state["dir"], other_dir) and other.get("addr") == state.get("addr"):
                raise HTTPException(400, f"el nombre {state['dir']} choca con {other_dir} en el mismo bus")
    return state


async def _enqueue_madurador(
    body: "MaduradorCmdBody",
    state: dict[str, Any],
    *,
    source: str | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    built: dict[str, Any] | None = None
    if state.get("dir"):
        built = mcmd.build(
            state["dir"],
            body.cmd,
            value=body.value,
            writes=body.writes,
            n=body.n,
            t=body.t,
        )
    online, sess = await _is_online(state.get("addr"), state.get("ip"), None)
    now = _now()
    qid = str(uuid.uuid4())
    doc = {
        "queue_id": qid,
        "enqueued_at": now,
        "status": "queued" if online else "reference",
        "reason": None if online else "offline_or_no_session",
        "imei": state.get("imei"),
        "dir": (built or {}).get("dir") or state.get("dir"),
        "addr": state.get("addr"),
        "ip": state.get("ip"),
        "session_id": (sess or {}).get("session_id") or state.get("session_id"),
        "cmd": (built or {}).get("cmd") or str(body.cmd or "").strip().upper(),
        "kind": (built or {}).get("kind"),
        "wire": (built or {}).get("wire"),
        "value": (built or {}).get("value") if built else body.value,
        "n": (built or {}).get("n") if built else body.n,
        "t": (built or {}).get("t") if built else body.t,
        "writes": (built or {}).get("writes") if built else body.writes,
        "pget": (built or {}).get("pget"),
        "confirm": (built or {}).get("confirm"),
        "ack": (built or {}).get("ack"),
        "label": (built or {}).get("label") or str(body.cmd or ""),
        "attempts": 1,
        "replies": [],
        "source": source,
        "token": token,
    }
    if not doc.get("wire"):
        doc["reason"] = "waiting_dir"
    await db.madurador_cmds.insert_one(doc)
    await broadcast({"type": "madurador", "action": "enqueue", "queue_id": qid, "wire": doc.get("wire")})
    return _jsonable(doc)


class MaduradorCmdBody(BaseModel):
    imei: str | None = None
    dir: str | None = None
    addr: str | None = None
    ip: str | None = None
    cmd: str
    value: Any = None
    writes: list[dict[str, Any]] | None = None
    n: int | None = None
    t: int | None = None
    commands: list[dict[str, Any]] | None = None


class MaduradorCancelBody(BaseModel):
    queue_id: str


class MaduradorCancelPendingBody(BaseModel):
    imei: str | None = None
    dir: str | None = None


@app.get("/api/health")
async def health():
    msgs = await db.messages.estimated_document_count()
    sessions = await db.sessions.count_documents({"is_active": True})
    return {
        "ok": True,
        "db": MONGO_DB,
        "messages": msgs,
        "active_sessions": sessions,
        "homologate": {
            "enabled": homo.env_enabled() and bool(homo.env_url()),
            "host": homo.destination_host(),
        },
    }


@app.get("/api/madurador/catalog")
async def madurador_catalog(imei: str | None = None, dir: str | None = None, addr: str | None = None):
    state = _madurador_find(imei=imei, dir_device=dir, addr=addr) or {}
    return {
        "imei": state.get("imei") or imei,
        "dir": state.get("dir") or dir,
        "addr": state.get("addr") or addr,
        "paused": bool(state.get("paused")),
        **mcmd.catalog(state.get("pget")),
    }


@app.get("/api/madurador/devices")
async def madurador_devices():
    by_key: dict[str, dict[str, Any]] = {}
    cursor = db.madurador_state.find({}, {"_id": 0})
    async for doc in cursor:
        key = str(doc.get("imei") or doc.get("dir") or doc.get("addr") or "")
        if key:
            by_key[key] = doc
    for state in _madurador_live.values():
        key = str(state.get("imei") or state.get("dir") or state.get("addr") or "")
        if key:
            by_key[key] = {**by_key.get(key, {}), **state}
    items = []
    for state in by_key.values():
        items.append({
            "imei": state.get("imei"),
            "dir": state.get("dir"),
            "addr": state.get("addr"),
            "ip": state.get("ip"),
            "paused": bool(state.get("paused")),
            "last_seen": state.get("last_seen"),
            "pget": state.get("pget"),
            "fields": mcmd.pget_rows(state.get("pget")),
        })
    items.sort(key=lambda row: str(row.get("dir") or row.get("imei") or ""))
    return {"devices": items, "count": len(items)}


def _madurador_query(imei: str | None, dir_device: str | None) -> dict[str, Any]:
    q: dict[str, Any] = {}
    if imei:
        q["imei"] = imei
    elif dir_device:
        q["dir"] = dir_device
    return q


@app.get("/api/madurador/pget")
async def madurador_pget(imei: str | None = None, dir: str | None = None):
    state = _madurador_find(imei=imei, dir_device=dir) or {}
    if not state.get("pget"):
        row = await db.madurador_pget.find_one(_madurador_query(imei, dir), {"_id": 0}, sort=[("ts", -1)])
        if row:
            state = {**state, **row, "pget": row.get("values") or {}}
    pget = state.get("pget") or state.get("values") or {}
    return {
        "imei": state.get("imei") or imei,
        "dir": state.get("dir") or dir,
        "ts": state.get("pget_at") or state.get("ts"),
        "ppm_now": pget.get("ppm_now"),
        "p_co2": pget.get("p_co2"),
        "t_retorno": pget.get("t_retorno"),
        "t_suministro": pget.get("t_suministro"),
        "fields": mcmd.pget_rows(pget),
    }


@app.get("/api/madurador/series")
async def madurador_series(
    imei: str | None = None,
    dir: str | None = None,
    hours: float = 6,
    limit: int = 400,
):
    if not imei and not dir:
        raise HTTPException(400, "indique imei o dir")
    hours = max(0.25, min(float(hours or 6), 72))
    limit = max(10, min(int(limit or 400), 2000))
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    q = _madurador_query(imei, dir)
    q["ts"] = {"$gte": since}
    rows = await db.madurador_pget.find(q, {"_id": 0}).sort("ts", 1).to_list(limit)
    points = [
        {
            "ts": row.get("ts"),
            "ppm_now": row.get("ppm_now"),
            "p_co2": row.get("p_co2"),
            "t_retorno": row.get("t_retorno"),
            "t_suministro": row.get("t_suministro"),
        }
        for row in rows
    ]
    return {"imei": imei, "dir": dir, "hours": hours, "points": points, "count": len(points)}


@app.post("/api/madurador/preview")
async def madurador_preview(body: MaduradorCmdBody):
    try:
        state = await _madurador_resolve(body)
        if not state.get("dir"):
            raise HTTPException(400, "el equipo aún no publicó su nombre de bus; la orden espera ese dato")
        built = mcmd.build(state["dir"], body.cmd, value=body.value, writes=body.writes, n=body.n, t=body.t)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    online, sess = await _is_online(state.get("addr"), state.get("ip"), None)
    return {"ok": True, "built": built, "online": online, "session_id": (sess or {}).get("session_id"), "state": {
        "imei": state.get("imei"),
        "dir": state.get("dir"),
        "addr": state.get("addr"),
        "paused": bool(state.get("paused")),
    }}


@app.post("/api/madurador/command")
async def madurador_command(body: MaduradorCmdBody):
    await _expire_madurador()
    try:
        state = await _madurador_resolve(body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    jobs = body.commands or [{"cmd": body.cmd, "value": body.value, "writes": body.writes, "n": body.n, "t": body.t}]
    queued = []
    for item in jobs:
        one = MaduradorCmdBody(
            imei=state.get("imei"),
            dir=state.get("dir"),
            addr=state.get("addr"),
            ip=state.get("ip"),
            cmd=str(item.get("cmd") or ""),
            value=item.get("value"),
            writes=item.get("writes"),
            n=item.get("n"),
            t=item.get("t"),
        )
        try:
            queued.append(await _enqueue_madurador(one, state))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return {
        "ok": True,
        "count": len(queued),
        "items": queued,
        "dir": state.get("dir"),
        "imei": state.get("imei"),
        "addr": state.get("addr"),
    }


@app.get("/api/madurador/queue")
async def madurador_queue(imei: str | None = None, dir: str | None = None, addr: str | None = None):
    await _expire_madurador()
    q: dict[str, Any] = {"status": {"$in": ["queued", "reference", "sent"]}}
    if imei:
        q["imei"] = mcmd.norm_imei(imei) or imei
    elif dir:
        q["dir"] = dir
    elif addr:
        q["addr"] = addr
    rows = await db.madurador_cmds.find(q, {"_id": 0}).sort("enqueued_at", 1).to_list(200)
    return {"items": [_madurador_public(row) for row in rows], "count": len(rows)}


@app.get("/api/madurador/sent")
async def madurador_sent(
    imei: str | None = None,
    dir: str | None = None,
    status: str | None = None,
    cmd: str | None = None,
    queue_id: str | None = None,
    executed: bool | None = None,
    hours: float | None = None,
    date: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 200,
):
    await _expire_madurador()
    q = _madurador_job_query(
        imei=imei,
        dir_device=dir,
        status=status,
        cmd=cmd,
        queue_id=queue_id,
        executed=executed,
        hours=hours,
        date=date,
        date_from=date_from,
        date_to=date_to,
    )
    limit = max(1, min(limit, 1000))
    rows = await db.madurador_cmds.find(q, {"_id": 0}).sort("enqueued_at", -1).limit(limit).to_list(limit)
    items = [_madurador_public(row) for row in rows]
    return {
        "items": items,
        "count": len(items),
        "hours": hours,
        "date": date,
        "date_from": date_from,
        "date_to": date_to,
    }


@app.get("/api/madurador/stats")
async def madurador_stats(
    imei: str | None = None,
    dir: str | None = None,
    cmd: str | None = None,
    hours: float | None = 12,
    date: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
):
    await _expire_madurador()
    if date or date_from or date_to:
        hours = None
    q = _madurador_job_query(
        imei=imei,
        dir_device=dir,
        cmd=cmd,
        hours=hours,
        date=date,
        date_from=date_from,
        date_to=date_to,
    )
    pipeline = [
        {"$match": q},
        {"$group": {"_id": "$status", "n": {"$sum": 1}}},
    ]
    counts = {str(row["_id"] or "unknown"): int(row["n"]) for row in await db.madurador_cmds.aggregate(pipeline).to_list(50)}
    executed = counts.get("sent", 0) + counts.get("confirmed", 0) + counts.get("unconfirmed", 0)
    pending = counts.get("queued", 0) + counts.get("reference", 0)
    return {
        "imei": (mcmd.norm_imei(imei) if imei else None) or imei,
        "dir": dir,
        "cmd": cmd,
        "hours": hours,
        "date": date,
        "date_from": date_from,
        "date_to": date_to,
        "total": sum(counts.values()),
        "executed": executed,
        "confirmed": counts.get("confirmed", 0),
        "sent": counts.get("sent", 0),
        "unconfirmed": counts.get("unconfirmed", 0),
        "pending": pending,
        "queued": counts.get("queued", 0),
        "reference": counts.get("reference", 0),
        "canceled": counts.get("canceled", 0),
        "error": counts.get("error", 0),
        "by_status": counts,
        "orders_tx_enabled": _orders_tx_enabled(),
        "orders_ttl_s": mcmd.COMMAND_TTL_S,
    }


@app.get("/api/madurador/command/{queue_id}")
async def madurador_command_status(queue_id: str):
    row = await db.madurador_cmds.find_one({"queue_id": queue_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "comando no encontrado")
    return _madurador_public(row)


@app.get("/api/madurador/serial")
async def madurador_serial(
    imei: str | None = None,
    dir: str | None = None,
    hours: float | None = 12,
    date: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    direction: str | None = None,
    limit: int = 200,
):
    if not imei and not dir:
        raise HTTPException(400, "indique imei o dir")
    if date or date_from or date_to:
        hours = None
    q: dict[str, Any] = {"value_type": {"$ne": "tcp_header"}}
    if direction in {"rx", "tx"}:
        q["direction"] = direction
    want_imei = ""
    if imei:
        want_imei = mcmd.norm_imei(imei) or imei.strip()
    elif dir:
        state = _madurador_find(dir_device=dir) or await db.madurador_state.find_one({"dir": dir.strip()}, {"_id": 0}) or {}
        if state.get("imei"):
            want_imei = mcmd.norm_imei(state.get("imei")) or str(state.get("imei"))
        else:
            q["dir"] = dir.strip()
    if want_imei:
        q["imei"] = {"$regex": f"^{re.escape(want_imei)}$", "$options": "i"}
    span: dict[str, str] = {}
    if date:
        start, end = _day_bounds(date)
        span = {"$gte": start, "$lt": end}
    elif date_from or date_to:
        if date_from:
            span["$gte"] = _day_bounds(date_from)[0]
        if date_to:
            span["$lt"] = _day_bounds(date_to)[1]
    elif hours is not None:
        window = max(0.25, min(float(hours), 24 * 31))
        span["$gte"] = (datetime.now(timezone.utc) - timedelta(hours=window)).isoformat()
    if span:
        q["ts"] = span
    limit = max(1, min(int(limit or 200), 1000))
    rows = await db.messages.find(q, {"_id": 0}).sort("ts", -1).limit(limit).to_list(limit)
    items = []
    for row in rows:
        items.append({
            "ts": row.get("ts"),
            "direction": row.get("direction") or "rx",
            "imei": row.get("imei"),
            "dir": row.get("dir"),
            "addr": row.get("addr"),
            "text": row.get("text"),
            "hex": row.get("hex"),
        })
    return {
        "imei": want_imei or imei,
        "direction": direction if direction in {"rx", "tx"} else None,
        "dir": dir,
        "hours": hours,
        "date": date,
        "date_from": date_from,
        "date_to": date_to,
        "items": items,
        "count": len(items),
    }


@app.post("/api/madurador/cancel")
async def madurador_cancel(body: MaduradorCancelBody):
    row = await db.madurador_cmds.find_one({"queue_id": body.queue_id})
    if not row:
        raise HTTPException(404, "comando no encontrado")
    if row.get("status") not in {"queued", "reference"}:
        raise HTTPException(400, "solo se cancelan pendientes")
    await db.madurador_cmds.update_one(
        {"_id": row["_id"]},
        {"$set": {"status": "canceled", "reason": "user", "canceled_at": _now()}},
    )
    await broadcast({"type": "madurador", "action": "canceled", "queue_id": body.queue_id})
    return {"ok": True, "queue_id": body.queue_id}


@app.post("/api/madurador/cancel-pending")
async def madurador_cancel_pending(body: MaduradorCancelPendingBody):
    q: dict[str, Any] = {"status": {"$in": ["queued", "reference"]}}
    if body.imei:
        q["imei"] = mcmd.norm_imei(body.imei) or body.imei.strip()
    elif body.dir:
        q["dir"] = body.dir.strip()
    now = _now()
    result = await db.madurador_cmds.update_many(
        q,
        {"$set": {"status": "canceled", "reason": "user_pending", "canceled_at": now}},
    )
    await broadcast({"type": "madurador", "action": "cancel_pending", "canceled": result.modified_count})
    return {
        "ok": True,
        "canceled": result.modified_count,
        "imei": q.get("imei"),
        "dir": body.dir,
    }


@app.get("/api/madurador/tx")
async def madurador_tx_status():
    await _expire_madurador()
    pending = await db.madurador_cmds.count_documents({"status": {"$in": ["queued", "reference"]}})
    sent = await db.madurador_cmds.count_documents({"status": "sent"})
    return {
        "orders_tx_enabled": _orders_tx_enabled(),
        "orders_ttl_s": mcmd.COMMAND_TTL_S,
        "pending": pending,
        "sent": sent,
    }


@app.put("/api/madurador/tx")
async def madurador_tx_set(body: RuntimeSettingsBody):
    if body.orders_tx_enabled is None:
        raise HTTPException(400, "indique orders_tx_enabled")
    await db.settings.update_one(
        {"_id": "runtime"},
        {"$set": {"orders_tx_enabled": bool(body.orders_tx_enabled)}},
        upsert=True,
    )
    await _load_runtime_settings()
    return await madurador_tx_status()


@app.get("/api/homologate/status")
async def homologate_status(limit: int = 20):
    limit = max(1, min(limit, 100))
    cursor = db.homologate_log.find({}, {"_id": 0}).sort("ts", -1).limit(limit)
    logs = await cursor.to_list(limit)
    pending = await db.messages.count_documents({"homologate_status": "pending"})
    errors = await db.messages.count_documents({"homologate_status": "error"})
    return {
        "enabled": homo.env_enabled(),
        "configured": bool(homo.env_url()),
        "host": homo.destination_host(),
        "unit": homo.env_unit(),
        "pending": pending,
        "errors": errors,
        "recent": logs,
        "queue": _queue_snapshot(),
    }


@app.get("/api/homologate/sent")
async def homologate_sent(
    status: str | None = None,
    source: str | None = None,
    date: str | None = None,
    hour: str | None = None,
    ident: str | None = None,
    code: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 40,
    skip: int = 0,
):
    """JSON enviado o no enviado, con el código `i` de cada trama."""
    q: dict[str, Any] = {}
    if status and status != "all":
        q["status"] = status
    if source and source != "all":
        q["source"] = source
    ident_code = (code or ident or "").strip()
    if ident_code:
        q["i"] = ident_code
    if hour:
        q["hour"] = hour
    elif date:
        q["hour"] = {"$regex": f"^{date}"}
    elif date_from or date_to:
        span: dict[str, str] = {}
        if date_from:
            span["$gte"] = _day_bounds(date_from)[0]
        if date_to:
            span["$lt"] = _day_bounds(date_to)[1]
        q["ts"] = span
    limit = max(1, min(limit, 5000))
    skip = max(0, skip)
    found = (
        await db.homologate_log.find(q, {"_id": 0})
        .sort("ts", -1)
        .skip(skip)
        .limit(limit + 1)
        .to_list(limit + 1)
    )
    more = len(found) > limit
    rows = found[:limit]
    pending = []
    if skip == 0:
        for item in list(_queue):
            if item.get("status") not in {"queued", "sending"}:
                continue
            if ident_code and item.get("i") != ident_code:
                continue
            pending.append(
                {
                    "ts": item.get("enqueued_at"),
                    "i": item.get("i"),
                    "status": item.get("status"),
                    "source": "queue",
                    "hour": item.get("hour"),
                    "payload": item.get("payload"),
                    "payload_hash": item.get("payload_hash"),
                    "addr": item.get("addr"),
                    "ip": item.get("ip"),
                    "host": homo.destination_host(),
                    "http_status": None,
                    "error": None,
                }
            )
    ok = sum(1 for r in rows if r.get("status") == "ok")
    err = sum(1 for r in rows if r.get("status") != "ok")
    return {
        "items": pending + rows,
        "count": len(rows),
        "pending": len(pending),
        "ok": ok,
        "errors": err,
        "skip": skip,
        "limit": limit,
        "more": more,
        "configured": bool(homo.env_url()),
        "host": homo.destination_host(),
        "queue": _queue_snapshot(),
    }


@app.get("/api/homologate/summary")
async def homologate_summary(
    code: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
):
    """Cuántos JSON salieron, por día y por código."""
    q: dict[str, Any] = {}
    if code and code.strip():
        q["i"] = code.strip()
    if date_from or date_to:
        span: dict[str, str] = {}
        if date_from:
            span["$gte"] = _day_bounds(date_from)[0]
        if date_to:
            span["$lt"] = _day_bounds(date_to)[1]
        q["ts"] = span
    pipeline: list[dict[str, Any]] = [
        {"$match": q},
        {
            "$group": {
                "_id": {
                    "day": {
                        "$dateToString": {
                            "format": "%Y-%m-%d",
                            "date": {"$dateFromString": {"dateString": "$ts"}},
                            "timezone": str(homo.env_tz()),
                        }
                    },
                    "i": "$i",
                },
                "ok": {"$sum": {"$cond": [{"$eq": ["$status", "ok"]}, 1, 0]}},
                "error": {"$sum": {"$cond": [{"$ne": ["$status", "ok"]}, 1, 0]}},
            }
        },
        {"$sort": {"_id.day": -1, "_id.i": 1}},
        {"$limit": 200},
    ]
    rows = await db.homologate_log.aggregate(pipeline).to_list(200)
    days = [
        {
            "date": (r.get("_id") or {}).get("day"),
            "i": (r.get("_id") or {}).get("i") or "—",
            "ok": r.get("ok") or 0,
            "error": r.get("error") or 0,
        }
        for r in rows
        if (r.get("_id") or {}).get("day")
    ]
    return {"days": days, "count": len(days)}


def _seguimiento_query(
    *,
    ident: str | None = None,
    ip: str | None = None,
    date: str | None = None,
    hour: str | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {}
    if ident:
        q["i"] = ident
    if ip:
        q["ip"] = ip
    if hour:
        q["hour"] = hour
    elif date:
        q["date"] = date
    if kind and kind != "all":
        q["kind"] = kind
    return q


@app.get("/api/seguimiento/days")
async def seguimiento_days(ident: str | None = None, ip: str | None = None, limit: int = 365):
    q = _seguimiento_query(ident=ident, ip=ip)
    limit = max(1, min(limit, 1000))
    pipeline: list[dict[str, Any]] = [
        {"$match": q},
        {"$group": {"_id": "$date", "count": {"$sum": 1}}},
        {"$sort": {"_id": -1}},
        {"$limit": limit},
    ]
    rows = await db.seguimiento.aggregate(pipeline).to_list(limit)
    days = [{"date": r["_id"], "count": r["count"]} for r in rows if r.get("_id")]
    return {"days": days, "count": len(days)}


@app.get("/api/seguimiento")
async def list_seguimiento(
    date: str | None = None,
    hour: str | None = None,
    ident: str | None = None,
    ip: str | None = None,
    kind: str | None = None,
    limit: int = 500,
):
    q = _seguimiento_query(ident=ident, ip=ip, date=date, hour=hour, kind=kind)
    limit = max(1, min(limit, 2000))
    cursor = db.seguimiento.find(q, {"_id": 0}).sort("ts", -1).limit(limit)
    rows = await cursor.to_list(limit)
    hours: dict[str, int] = {}
    latest_by_kind: dict[str, Any] = {}
    for r in rows:
        hk = r.get("hour") or "desconocida"
        hours[hk] = hours.get(hk, 0) + 1
        k = r.get("kind") or "mp5000"
        latest_by_kind.setdefault(k, r)
    return {
        "date": date,
        "hour": hour,
        "kind": kind,
        "latest": rows[0] if rows else None,
        "latest_by_kind": latest_by_kind,
        "items": rows,
        "hours": [{"hour": k, "count": hours[k]} for k in sorted(hours.keys(), reverse=True)],
        "count": len(rows),
    }


@app.get("/api/relay-labels")
async def get_relay_labels(ident: str = "POLLO_BEBE"):
    names = await _relay_names_for(ident)
    stored = await db.relay_labels.find_one({"ident": ident}, {"_id": 0})
    return {
        "ident": ident,
        "names": {str(k): names[k] for k in range(1, 11)},
        "defaults": {str(k): v for k, v in decode_rs.DEFAULT_RELAY_NAMES.items()},
        "custom": bool(stored),
    }


@app.put("/api/relay-labels")
async def put_relay_labels(body: RelayLabelsBody):
    ident = (body.ident or "").strip()
    if not ident:
        raise HTTPException(400, "ident requerido")
    names = decode_rs.merge_relay_names(body.names)
    await db.relay_labels.update_one(
        {"ident": ident},
        {"$set": {"ident": ident, "names": {str(k): names[k] for k in range(1, 11)}, "updated_at": _now()}},
        upsert=True,
    )
    return await get_relay_labels(ident)


@app.get("/api/comandos/catalog")
async def comandos_catalog(ident: str = "POLLO_BEBE", ip: str | None = None):
    latest = await _latest_by_kind(ident, ip)
    names = await _relay_names_for(ident)
    cat = cmdb.catalog(latest, names)
    online, sess = await _is_online(None, ip, None)
    return {
        "ident": ident,
        "online": online,
        "session_id": (sess or {}).get("session_id"),
        "window": next((w for w in _cmd_win.values() if w.get("ip") == ip and w.get("open")), None)
        if ip
        else None,
        **cat,
    }


@app.post("/api/comandos/preview")
async def comandos_preview(body: ComandoBody):
    try:
        built = _built_comando(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    line = cmdb.encode_line(built["payload"])
    online, sess = await _is_online(body.addr, body.ip, body.session_id)
    return {
        "ok": True,
        "built": built,
        "line": line,
        "online": online,
        "would_queue": online,
        "would_reference": not online,
        "session_id": (sess or {}).get("session_id"),
        "ttl_s": cmdb.COMMAND_TTL_S,
    }


@app.post("/api/comandos/enqueue")
async def comandos_enqueue(body: ComandoBody):
    await _expire_comandos()
    try:
        built = _built_comando(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    online, sess = await _is_online(body.addr, body.ip, body.session_id)
    now = _now()
    qid = str(uuid.uuid4())
    status = "queued" if online else "reference"
    doc = {
        "queue_id": qid,
        "ts": now,
        "enqueued_at": now,
        "status": status,
        "reason": None if online else "offline_or_no_session",
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=cmdb.COMMAND_TTL_S)).isoformat(),
        "i": built.get("i"),
        "kind": built.get("kind"),
        "rs": built.get("rs"),
        "payload": built.get("payload"),
        "label": built.get("label"),
        "expected": built.get("value") if "value" in built else built.get("bits") or built.get("n"),
        "idx": built.get("idx"),
        "fp": built.get("fp"),
        "scaled": built.get("scaled"),
        "window": body.window or "any",
        "addr": body.addr,
        "ip": body.ip,
        "session_id": body.session_id or (sess or {}).get("session_id"),
        "origin": "reglas" if built.get("kind") == "pantalla_cmd" else "ui",
        "timed": bool(built.get("timed")),
        "built": built,
    }
    await db.comandos.insert_one(doc)
    if online:
        win = _window_open_for(body.addr, body.ip)
        if win:
            await _try_send_one_comando(addr=body.addr, ip=body.ip, window=win.get("name") or "any")
            fresh = await db.comandos.find_one({"queue_id": qid}, {"_id": 0})
            if fresh:
                doc = fresh
    await broadcast({"type": "comando", "action": "enqueue", "status": doc.get("status"), "queue_id": qid})
    return {"ok": True, "item": _jsonable(doc), "online": online}


@app.get("/api/comandos/queue")
async def comandos_queue(addr: str | None = None, ip: str | None = None):
    await _expire_comandos()
    q: dict[str, Any] = {"status": {"$in": ["queued", "window_wait", "reference"]}}
    if addr:
        q["addr"] = addr
    elif ip:
        q["ip"] = ip
    rows = await db.comandos.find(q, {"_id": 0}).sort("enqueued_at", 1).to_list(200)
    return {
        "items": rows,
        "count": len(rows),
        "queued": sum(1 for r in rows if r.get("status") in {"queued", "window_wait"}),
        "reference": sum(1 for r in rows if r.get("status") == "reference"),
        "ttl_s": cmdb.COMMAND_TTL_S,
        "windows": {
            k: {kk: vv for kk, vv in v.items() if kk != "until"} | {"open": bool(v.get("open") and float(v.get("until") or 0) > time.monotonic()), "name": v.get("name")}
            for k, v in _cmd_win.items()
        },
    }


@app.get("/api/comandos/sent")
async def comandos_sent(
    ident: str | None = None,
    ip: str | None = None,
    status: str | None = None,
    limit: int = 200,
):
    q: dict[str, Any] = {}
    if ident:
        q["i"] = ident
    if ip:
        q["ip"] = ip
    if status and status != "all":
        q["status"] = status
    limit = max(1, min(limit, 1000))
    rows = await db.comandos.find(q, {"_id": 0}).sort("enqueued_at", -1).limit(limit).to_list(limit)
    return {
        "items": rows,
        "count": len(rows),
        "sent": sum(1 for r in rows if r.get("status") == "sent"),
        "canceled": sum(1 for r in rows if r.get("status") == "canceled"),
        "errors": sum(1 for r in rows if r.get("status") == "error"),
    }


class ComandoCancelBody(BaseModel):
    queue_id: str | None = None


@app.post("/api/comandos/cancel")
async def comandos_cancel(body: ComandoCancelBody):
    if not body.queue_id:
        raise HTTPException(400, "queue_id requerido")
    row = await db.comandos.find_one({"queue_id": body.queue_id})
    if not row:
        raise HTTPException(404, "comando no encontrado")
    if row.get("status") not in {"queued", "window_wait", "reference"}:
        raise HTTPException(400, "solo se cancelan pendientes o referencias")
    await db.comandos.update_one(
        {"_id": row["_id"]},
        {"$set": {"status": "canceled", "reason": "user", "canceled_at": _now()}},
    )
    await broadcast({"type": "comando", "action": "canceled", "queue_id": body.queue_id})
    return {"ok": True, "queue_id": body.queue_id}


@app.get("/api/reglas/catalog")
async def reglas_catalog(ident: str = "POLLO_BEBE", ip: str | None = None, addr: str | None = None):
    latest = await _latest_by_kind(ident, ip)
    if not latest.get("info") and not latest.get("relay"):
        latest = await _latest_by_kind(ident, None)
    names = await _relay_names_for(ident)
    info = ((latest.get("info") or {}).get("snapshot") or {})
    relay = latest.get("relay") or {}
    rsnap = relay.get("snapshot") or {}
    relays = []
    for r in relay.get("relays") or []:
        rid = r.get("id")
        relays.append(
            {
                **r,
                "name": r.get("name") or names.get(rid) or f"RELAY{rid}",
            }
        )
    motores = []
    for a in relay.get("analogs") or []:
        motores.append(
            {
                "id": a.get("id"),
                "label": f"Motor {a.get('id')}",
                "source": a.get("label"),
                "volts": a.get("volts"),
                "speed_pct": a.get("speed_pct"),
            }
        )
    online, sess = await _is_online(addr, ip, None)
    return {
        "ident": ident,
        "online": online,
        "session_id": (sess or {}).get("session_id"),
        "tables": regl.tables(),
        "live": {
            "info": info,
            "relays": relays,
            "motores": motores,
            "humidity_pct": info.get("humidity_pct") if info.get("humidity_pct") is not None else rsnap.get("humidity_pct"),
        },
        "nota": "Acciones con tiempo: no reemplazan consignas MP-5000 ni SET_RELE. Motores = 4 analógicas de RELAY_DATA.",
    }


class ReglasPreviewBody(BaseModel):
    ident: str = "POLLO_BEBE"
    modo: str = "DEC"
    reglas: list[dict[str, Any]] = Field(default_factory=list)


@app.post("/api/reglas/preview")
async def reglas_preview(body: ReglasPreviewBody):
    try:
        built = regl.build_program(body.reglas, ident=body.ident, modo=body.modo or "DEC")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return built


@app.post("/api/comandos/queue/clear")
async def comandos_queue_clear():
    now = _now()
    result = await db.comandos.update_many(
        {"status": {"$in": ["queued", "window_wait", "reference"]}},
        {"$set": {"status": "canceled", "reason": "cleared", "canceled_at": now}},
    )
    await broadcast({"type": "comando", "action": "cleared", "count": result.modified_count})
    return {"ok": True, "canceled": result.modified_count}


async def _unit_context(ident: str) -> tuple[dict[str, Any], bool, dict[str, Any] | None]:
    latest = await _latest_by_kind(ident, None)
    ip = None
    addr = None
    for kind in ("info", "relay", "mp5000"):
        row = latest.get(kind) or {}
        ip = ip or row.get("ip")
        addr = addr or row.get("addr")
    online, sess = await _is_online(addr, ip, None)
    if sess and addr:
        sess = {**sess, "addr": sess.get("addr") or addr, "ip": sess.get("ip") or ip}
    return latest, online, sess


@app.post("/api/client/login")
async def client_login(body: ClientLoginBody):
    key = (body.username or "").strip().lower()
    user = CLIENT_USERS.get(key)
    if not user or user["password"] != (body.password or ""):
        raise HTTPException(401, "Usuario o contraseña incorrectos")
    return {
        "ok": True,
        "role": user["role"],
        "name": user["name"],
        "username": key,
        "ident": capi.IDENT_DEFAULT,
    }


@app.get("/api/client/live")
async def client_live(ident: str = capi.IDENT_DEFAULT):
    latest, online, sess = await _unit_context(ident)
    names = await _relay_names_for(ident)
    snap = capi.build_live(latest, ident=ident, online=online, names=names)
    snap["session_id"] = (sess or {}).get("session_id")
    snap["ip"] = (sess or {}).get("ip")
    snap["addr"] = (sess or {}).get("addr")
    return snap


@app.get("/api/client/series")
async def client_series(ident: str = capi.IDENT_DEFAULT, hours: int = 6):
    hours = max(1, min(hours, 168))
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    q = {"i": ident, "kind": "info", "ts": {"$gte": since}}
    rows = await db.seguimiento.find(q, {"_id": 0}).sort("ts", 1).to_list(4000)
    return capi.build_series(rows, hours)


@app.post("/api/client/setpoints")
async def client_setpoints(body: ClientSetpointsBody):
    ident = (body.ident or capi.IDENT_DEFAULT).strip() or capi.IDENT_DEFAULT
    latest, online, sess = await _unit_context(ident)
    addr = (sess or {}).get("addr")
    ip = (sess or {}).get("ip")
    session_id = (sess or {}).get("session_id")
    writes: list[tuple[str, int, float]] = []
    if body.temperature_c is not None:
        writes.append(("temperature_c", 0, float(body.temperature_c)))
    if body.humidity_pct is not None:
        writes.append(("humidity_pct", 4, float(body.humidity_pct)))
    if body.co2_pct is not None:
        writes.append(("co2_pct", 3, float(body.co2_pct)))
    if not writes:
        raise HTTPException(400, "indique temperature_c, humidity_pct o co2_pct")
    queued = []
    for key, idx, value in writes:
        built = cmdb.build_mp5000(idx, value, None, ident)
        item = await comandos_enqueue(
            ComandoBody(
                ident=ident,
                addr=addr,
                ip=ip,
                session_id=session_id,
                kind="mp5000_write",
                idx=idx,
                value=value,
                fp=built.get("fp"),
            )
        )
        queued.append({"key": key, "idx": idx, "value": value, **item})
    return {"ok": True, "online": online, "count": len(queued), "items": queued}


@app.get("/api/unit-status")
async def list_unit_status(
    ident: str | None = None,
    ip: str | None = None,
    date: str | None = None,
    limit: int = 50,
):
    """Alias de /api/seguimiento (compatibilidad)."""
    return await list_seguimiento(date=date, ident=ident, ip=ip, limit=limit)


@app.get("/api/homologate/candidates")
async def homologate_candidates(
    addr: str | None = None,
    ip: str | None = None,
    session_id: str | None = None,
    date: str | None = None,
    hour: str | None = None,
    limit: int = 5000,
):
    """Explora el histórico y lista tramas que se pueden homologar al JSON estándar."""
    items = await _scan_candidates(
        addr=addr, ip=ip, session_id=session_id, date=date, hour=hour, limit=limit
    )
    hours: dict[str, int] = {}
    for it in items:
        hk = it["hour"]
        hours[hk] = hours.get(hk, 0) + 1
    return {
        "count": len(items),
        "hours": [{"hour": k, "count": hours[k]} for k in sorted(hours.keys(), reverse=True)],
        "configured": bool(homo.env_url()),
        "enabled": homo.env_enabled(),
        "host": homo.destination_host(),
        "unit": homo.env_unit(),
        "interval_s": homo.env_queue_interval_s(),
        "items": items,
        "queue": _queue_snapshot(),
    }


@app.get("/api/settings")
async def get_runtime_settings():
    return _settings_view()


@app.put("/api/settings")
async def put_runtime_settings(body: RuntimeSettingsBody):
    fields: dict[str, Any] = {}
    if body.url is not None:
        url = body.url.strip()
        if url and not (url.startswith("http://") or url.startswith("https://")):
            raise HTTPException(400, "la URL debe empezar por http:// o https://")
        fields["url"] = url
    if body.enabled is not None:
        fields["enabled"] = bool(body.enabled)
    if body.unit is not None:
        unit = body.unit.strip() or "UNIT111"
        fields["unit"] = unit[:40]
    if body.control_enabled is not None:
        fields["control_enabled"] = bool(body.control_enabled)
    if body.setpoint is not None:
        if not (0 < body.setpoint <= 500):
            raise HTTPException(400, "el objetivo debe estar entre 0 y 500")
        fields["setpoint"] = float(body.setpoint)
    if body.band_pct is not None:
        if not (0 <= body.band_pct <= 50):
            raise HTTPException(400, "el margen debe estar entre 0 y 50 %")
        fields["band_pct"] = float(body.band_pct)
    if body.gap_s is not None:
        if not (15 <= body.gap_s <= 900):
            raise HTTPException(400, "la espera debe estar entre 15 y 900 s")
        fields["gap_s"] = float(body.gap_s)
    if body.orders_tx_enabled is not None:
        fields["orders_tx_enabled"] = bool(body.orders_tx_enabled)
    if not fields:
        return _settings_view()
    await db.settings.update_one({"_id": "runtime"}, {"$set": fields}, upsert=True)
    await _load_runtime_settings()
    return _settings_view()


@app.get("/api/control/log")
async def control_log(limit: int = 40, skip: int = 0, imei: str | None = None):
    limit = max(1, min(limit, 5000))
    skip = max(0, skip)
    q: dict[str, Any] = {}
    if imei and imei.strip():
        q["imei"] = imei.strip()
    rows = (
        await db.control_log.find(q, {"_id": 0})
        .sort("ts", -1)
        .skip(skip)
        .limit(limit + 1)
        .to_list(limit + 1)
    )
    more = len(rows) > limit
    rows = rows[:limit]
    view = _settings_view()
    return {
        "items": rows,
        "control_enabled": view["control_enabled"],
        "setpoint": view["setpoint"],
        "band_pct": view["band_pct"],
        "gap_s": view["gap_s"],
        "skip": skip,
        "limit": limit,
        "more": more,
        "count": len(rows),
    }


@app.get("/api/control/targets")
async def control_targets():
    """Cada código tiene su objetivo. La lista junta los vistos y los ya guardados."""
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    seen = await db.messages.aggregate(
        [
            {"$match": {"imei": {"$nin": [None, ""]}, "ts": {"$gte": since}}},
            {"$sort": {"ts": -1}},
            {
                "$group": {
                    "_id": "$imei",
                    "ip": {"$first": "$ip"},
                    "addr": {"$first": "$addr"},
                    "ts": {"$first": "$ts"},
                }
            },
            {"$limit": 100},
        ]
    ).to_list(100)
    by_code: dict[str, dict[str, Any]] = {}
    for row in seen:
        code = str(row.get("_id") or "")
        if not code:
            continue
        saved = _targets.get(code)
        view = _target_view(code, saved)
        view["ip"] = (saved or {}).get("ip") or row.get("ip")
        view["addr"] = (saved or {}).get("addr") or row.get("addr")
        view["last_ts"] = row.get("ts")
        by_code[code] = view
    for code, saved in _targets.items():
        if code not in by_code:
            by_code[code] = _target_view(code, saved)
    items = sorted(by_code.values(), key=lambda item: str(item.get("imei")))
    return {"items": items, "count": len(items)}


@app.put("/api/control/targets")
async def put_control_target(body: ControlTargetBody):
    imei = body.imei.strip()
    if not imei:
        raise HTTPException(400, "falta el código del equipo")
    current = dict(_targets.get(imei) or _target_view(imei, None))
    if body.enabled is not None:
        current["enabled"] = bool(body.enabled)
    if body.setpoint is not None:
        if not (0 < body.setpoint <= 500):
            raise HTTPException(400, "el objetivo debe estar entre 0 y 500")
        current["setpoint"] = float(body.setpoint)
    if body.band_pct is not None:
        if not (0 <= body.band_pct <= 50):
            raise HTTPException(400, "el margen debe estar entre 0 y 50 %")
        current["band_pct"] = float(body.band_pct)
    if body.gap_s is not None:
        if not (15 <= body.gap_s <= 900):
            raise HTTPException(400, "la espera debe estar entre 15 y 900 s")
        current["gap_s"] = float(body.gap_s)
    current["updated_at"] = _now()
    current["imei"] = imei
    _targets[imei] = current
    await db.control_targets.update_one(
        {"_id": imei},
        {"$set": {
            "enabled": bool(current.get("enabled")),
            "setpoint": float(current.get("setpoint") or 130),
            "band_pct": float(current.get("band_pct") or 2),
            "gap_s": float(current.get("gap_s") or 120),
            "ip": current.get("ip"),
            "addr": current.get("addr"),
            "updated_at": current["updated_at"],
        }},
        upsert=True,
    )
    return _target_view(imei, current)


@app.get("/api/homologate/queue")
async def homologate_queue_get():
    return _queue_snapshot()


@app.post("/api/homologate/enqueue")
async def homologate_enqueue(body: HomologateEnqueueBody):
    """Encola tramas homologables. Si ya hay un envío, se agregan al final (5 s entre POST)."""
    if not homo.env_enabled() or not homo.env_url():
        raise HTTPException(400, "HOMOLOGATE_URL no configurada")
    items: list[dict[str, Any]] = []
    if body.ids:
        oids = []
        for raw in body.ids:
            try:
                oids.append(ObjectId(raw))
            except Exception:
                continue
        if oids:
            cursor = db.messages.find({"_id": {"$in": oids}})
            rows = await cursor.to_list(len(oids))
            for doc in rows:
                item = _candidate_from_doc(doc)
                if item:
                    items.append(item)
    else:
        items = await _scan_candidates(
            addr=body.addr, ip=body.ip, date=body.date, hour=body.hour, limit=10000
        )
    if not items:
        return {"ok": True, "added": 0, "skipped": 0, "queue": _queue_snapshot(), "detail": "sin tramas homologables"}
    result = await _enqueue_candidates(items)
    result["ok"] = True
    result["queue"] = _queue_snapshot()
    return result


@app.post("/api/homologate/queue/clear")
async def homologate_queue_clear():
    """Quita pendientes que aún no se están enviando."""
    removed = 0
    async with _queue_lock:
        keep: deque[dict[str, Any]] = deque()
        ids = []
        for item in _queue:
            if item.get("status") == "queued":
                removed += 1
                if item.get("queue_id"):
                    ids.append(item["queue_id"])
            else:
                keep.append(item)
        _queue.clear()
        _queue.extend(keep)
    if ids:
        await db.homologate_queue.update_many(
            {"queue_id": {"$in": ids}},
            {"$set": {"status": "cancelled", "cancelled_at": _now()}},
        )
    return {"ok": True, "removed": removed, "queue": _queue_snapshot()}


@app.get("/api/devices")
async def get_devices(connected_only: bool = True):
    bridge_devices = []
    bridge_ok = False
    try:
        async with httpx.AsyncClient(timeout=3.0) as http:
            r = await http.get(f"{BRIDGE_URL}/devices")
            if r.status_code == 200:
                bridge_ok = True
                bridge_devices = r.json().get("devices", [])
    except Exception:
        pass

    if bridge_ok:
        live_addrs = {d["addr"] for d in bridge_devices}
        await db.devices.update_many(
            {"addr": {"$nin": list(live_addrs)}, "is_connected": True},
            {"$set": {"is_connected": False, "disconnected_at": _now(), "orphan": True}},
        )
        for d in bridge_devices:
            sess = await db.sessions.find_one(
                {"ip": d.get("ip"), "is_active": True},
                {"_id": 0, "session_id": 1, "rx_count": 1, "tx_count": 1},
            )
            if sess:
                d["session_id"] = sess.get("session_id")
                d["rx_count"] = sess.get("rx_count", 0)
                d["tx_count"] = sess.get("tx_count", 0)
        return {"devices": bridge_devices, "source": "bridge"}

    if connected_only:
        return {"devices": [], "source": "bridge_unavailable"}

    cursor = db.devices.find({}, {"_id": 0}).sort("last_seen", -1)
    devices = await cursor.to_list(500)
    return {"devices": devices, "source": "mongo"}


@app.get("/api/sessions")
async def list_sessions(ip: str | None = None, active_only: bool = False, limit: int = 100):
    """Lista sesiones por IP (activas e históricas)."""
    q: dict[str, Any] = {}
    if ip:
        q["ip"] = ip
    if active_only:
        q["is_active"] = True
    limit = max(1, min(limit, 500))
    cursor = db.sessions.find(q, {"_id": 0}).sort("started_at", -1).limit(limit)
    rows = await cursor.to_list(limit)
    return {"sessions": rows, "count": len(rows)}


@app.get("/api/sessions/{session_id}")
async def get_session(session_id: str, limit: int = 200):
    """Detalle de una sesión + sus mensajes RX/TX."""
    sess = await db.sessions.find_one({"session_id": session_id}, {"_id": 0})
    if not sess:
        raise HTTPException(404, "sesión no encontrada")
    limit = max(1, min(limit, 2000))
    cursor = db.messages.find({"session_id": session_id}, {"_id": 0}).sort("ts", -1).limit(limit)
    msgs = await cursor.to_list(limit)
    msgs.reverse()
    return {"session": sess, "messages": msgs, "count": len(msgs)}


@app.get("/api/messages")
async def get_messages(
    addr: str | None = None,
    ip: str | None = None,
    session_id: str | None = None,
    limit: int = 200,
    value_type: str | None = None,
    direction: str | None = None,
    exclude_headers: bool = False,
):
    q: dict[str, Any] = {}
    if session_id:
        q["session_id"] = session_id
    elif addr:
        q["addr"] = addr
    elif ip:
        q["ip"] = ip
    if value_type:
        q["value_type"] = value_type
    if direction:
        q["direction"] = direction
    if exclude_headers:
        q["value_type"] = {"$ne": "tcp_header"}
    limit = max(1, min(limit, 2000))
    cursor = db.messages.find(q, {"_id": 0}).sort("ts", -1).limit(limit)
    rows = await cursor.to_list(limit)
    rows.reverse()
    return {"messages": rows, "count": len(rows)}


@app.get("/api/history/days")
async def get_history_days(
    addr: str | None = None,
    ip: str | None = None,
    session_id: str | None = None,
    imei: str | None = None,
    limit: int = 365,
):
    """Lista días con tramas guardadas (más recientes primero)."""
    q = _history_query(session_id=session_id, addr=addr, ip=ip, imei=imei)
    limit = max(1, min(limit, 1000))
    pipeline: list[dict[str, Any]] = [
        {"$match": q},
        {
            "$project": {
                "date": {"$substr": ["$ts", 0, 10]},
                "direction": 1,
            }
        },
        {
            "$group": {
                "_id": "$date",
                "count": {"$sum": 1},
                "rx": {"$sum": {"$cond": [{"$eq": ["$direction", "rx"]}, 1, 0]}},
                "tx": {"$sum": {"$cond": [{"$eq": ["$direction", "tx"]}, 1, 0]}},
            }
        },
        {"$sort": {"_id": -1}},
        {"$limit": limit},
    ]
    rows = await db.messages.aggregate(pipeline).to_list(limit)
    days = [
        {"date": r["_id"], "count": r["count"], "rx": r["rx"], "tx": r["tx"]}
        for r in rows
        if r.get("_id")
    ]
    return {"days": days, "count": len(days)}


def _history_hour_expr() -> dict[str, Any]:
    return {
        "$dateToString": {
            "format": "%Y-%m-%d %H:00",
            "date": {"$toDate": "$ts"},
            "timezone": str(homo.env_tz()),
        }
    }


@app.get("/api/history/hours")
async def get_history_hours(
    addr: str | None = None,
    ip: str | None = None,
    session_id: str | None = None,
    date: str | None = None,
    imei: str | None = None,
    limit: int = 24,
):
    """Índice de horas (conteos). No devuelve tramas."""
    q = _history_query(session_id=session_id, addr=addr, ip=ip, imei=imei, date=date)
    if not date:
        since = (datetime.now(timezone.utc) - timedelta(hours=36)).isoformat()
        q["ts"] = {"$gte": since}
    limit = max(1, min(limit, 48))
    pipeline: list[dict[str, Any]] = [
        {"$match": q},
        {"$project": {"direction": 1, "hour": _history_hour_expr()}},
        {
            "$group": {
                "_id": "$hour",
                "count": {"$sum": 1},
                "rx": {"$sum": {"$cond": [{"$eq": ["$direction", "rx"]}, 1, 0]}},
                "tx": {"$sum": {"$cond": [{"$eq": ["$direction", "tx"]}, 1, 0]}},
            }
        },
        {"$sort": {"_id": -1}},
        {"$limit": limit},
    ]
    rows = await db.messages.aggregate(pipeline).to_list(limit)
    hours = [
        {"hour": r["_id"], "count": r["count"], "rx": r["rx"], "tx": r["tx"]}
        for r in rows
        if r.get("_id")
    ]
    return {"hours": hours, "count": len(hours), "date": date}


@app.get("/api/history")
async def get_history(
    addr: str | None = None,
    ip: str | None = None,
    session_id: str | None = None,
    date: str | None = None,
    hour: str | None = None,
    imei: str | None = None,
    direction: str | None = None,
    value_type: str | None = None,
    limit: int = 40,
    skip: int = 0,
):
    """Página de tramas. `hour` es YYYY-MM-DD HH:00 en la zona de operación.

    La interfaz pide 40 y muestra 20. Un tope alto queda para la descarga explícita.
    """
    q = _history_query(
        session_id=session_id,
        addr=addr,
        ip=ip,
        imei=imei,
        date=None if hour else date,
    )
    if hour:
        try:
            start, end = homo.history_window(hour)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        q["ts"] = {"$gte": start, "$lt": end}
    if direction in {"rx", "tx"}:
        q["direction"] = direction
    if value_type and value_type != "all":
        q["value_type"] = value_type
    if hour:
        max_limit = 5000
    elif date:
        max_limit = 10000
    else:
        max_limit = 2000
    limit = max(1, min(limit, max_limit))
    skip = max(0, skip)
    total = await db.messages.count_documents(q)
    cursor = db.messages.find(q, {"_id": 0}).sort("ts", -1).skip(skip).limit(limit)
    rows = await cursor.to_list(limit)
    return {
        "messages": rows,
        "total": total,
        "skip": skip,
        "limit": limit,
        "date": date,
        "hour": hour,
    }


def _connect_tx_view(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "ip": doc.get("_id"),
        "message": doc.get("message"),
        "encoding": doc.get("encoding"),
        "crlf": bool(doc.get("crlf")),
        "status": doc.get("status"),
        "armed_at": doc.get("armed_at"),
        "sent_at": doc.get("sent_at"),
        "sent_addr": doc.get("sent_addr"),
        "error": doc.get("error"),
        "bytes": doc.get("bytes"),
    }


async def _fire_connect_tx(ip: str, addr: str, session_id: str | None) -> None:
    """Si hay un comando listo para esta IP, lo manda una vez por el socket nuevo."""
    try:
        key = connect_tx.clean_ipv4(ip)
    except ValueError:
        return
    doc = await db.connect_tx.find_one_and_update(
        {"_id": key, "status": "armed"},
        {"$set": {"status": "sending"}},
    )
    if not doc:
        return
    payload = {
        "message": doc.get("prepared") or doc.get("message"),
        "encoding": doc.get("encoding") or "hex",
        "addr": addr,
        "ip": key,
    }
    data: dict[str, Any] | None = None
    last_err = "send falló"
    for _ in range(3):
        try:
            async with httpx.AsyncClient(timeout=5.0) as http:
                r = await http.post(f"{BRIDGE_URL}/send", json=payload)
                data = r.json()
        except Exception as exc:
            data = None
            last_err = str(exc)
        if data and data.get("ok"):
            break
        last_err = (data or {}).get("error") or last_err
        await asyncio.sleep(0.25)
    now = _now()
    if data and data.get("ok"):
        await db.connect_tx.update_one(
            {"_id": key},
            {
                "$set": {
                    "status": "sent",
                    "sent_at": now,
                    "sent_addr": data.get("addr") or addr,
                    "session_id": session_id,
                    "error": None,
                    "bytes": data.get("bytes"),
                    "hex": data.get("hex"),
                }
            },
        )
        await broadcast({"type": "connect_tx", "action": "sent", "ip": key, "addr": data.get("addr") or addr})
        log.info("connect-tx enviado %s → %s", key, addr)
        return
    await db.connect_tx.update_one(
        {"_id": key},
        {"$set": {"status": "armed", "error": last_err, "last_try_at": now}},
    )
    await broadcast({"type": "connect_tx", "action": "error", "ip": key, "error": last_err})
    log.warning("connect-tx sigue listo %s: %s", key, last_err)


@app.get("/api/connect-tx")
async def connect_tx_list():
    rows = await db.connect_tx.find({}).sort("armed_at", -1).to_list(40)
    return {"commands": [_connect_tx_view(row) for row in rows]}


@app.put("/api/connect-tx")
async def connect_tx_arm(body: ConnectTxBody):
    try:
        ip = connect_tx.clean_ipv4(body.ip)
        prepared, encoding = connect_tx.prepare_connect_message(body.message, body.encoding, body.crlf)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    now = _now()
    await db.connect_tx.update_one(
        {"_id": ip},
        {
            "$set": {
                "message": prepared,
                "prepared": prepared,
                "encoding": encoding,
                "crlf": bool(body.crlf),
                "status": "armed",
                "armed_at": now,
                "error": None,
                "sent_at": None,
                "sent_addr": None,
            }
        },
        upsert=True,
    )
    log.info("connect-tx listo %s (%s)", ip, encoding)
    doc = await db.connect_tx.find_one({"_id": ip})
    await broadcast({"type": "connect_tx", "action": "armed", "ip": ip})
    return _connect_tx_view(doc or {"_id": ip})


@app.delete("/api/connect-tx")
async def connect_tx_clear(ip: str):
    try:
        key = connect_tx.clean_ipv4(ip)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.connect_tx.delete_one({"_id": key})
    await broadcast({"type": "connect_tx", "action": "cleared", "ip": key})
    return {"ok": True, "ip": key}


@app.post("/api/send")
async def api_send(body: SendBody):
    if not body.addr and not body.ip:
        raise HTTPException(400, "addr o ip requerido")
    payload = body.model_dump(exclude_none=True)
    try:
        async with httpx.AsyncClient(timeout=5.0) as http:
            r = await http.post(f"{BRIDGE_URL}/send", json=payload)
            data = r.json()
    except Exception as e:
        raise HTTPException(502, f"bridge no disponible: {e}") from e
    if not data.get("ok"):
        raise HTTPException(404, data.get("error", "send falló"))
    return data


@app.post("/api/sweep")
async def api_sweep():
    try:
        async with httpx.AsyncClient(timeout=5.0) as http:
            r = await http.post(f"{BRIDGE_URL}/sweep")
            bridge = r.json()
    except Exception as e:
        raise HTTPException(502, f"bridge no disponible: {e}") from e

    live = {d["addr"] for d in bridge.get("devices", [])}
    now = _now()
    result = await db.devices.update_many(
        {"addr": {"$nin": list(live)}, "is_connected": True},
        {"$set": {"is_connected": False, "disconnected_at": now, "orphan": True}},
    )
    # Cerrar sesiones activas sin conexiones vivas de su IP
    live_ips = {d.get("ip") for d in bridge.get("devices", []) if d.get("ip")}
    await db.sessions.update_many(
        {"is_active": True, "ip": {"$nin": list(live_ips)}},
        {"$set": {"is_active": False, "ended_at": now, "last_seen": now}},
    )
    await broadcast({"type": "sweep", "removed_db": result.modified_count})
    return {
        "ok": True,
        "bridge_removed": bridge.get("removed", 0),
        "db_orphans_cleared": result.modified_count,
        "devices": bridge.get("devices", []),
    }


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    _ws_clients.add(ws)
    try:
        await ws.send_json({"type": "hello", "msg": "connected"})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _ws_clients.discard(ws)
