"""Una ficha por IMEI. No lee el histórico de tramas.

Sirve para unos 300 equipos: el documento guarda el último dato,
el último POST y hasta 24 conexiones ip:puerto.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("imei_roster")

SILENT_S = 2 * 3600
MAX_LINKS = 24
SNAP_EVERY_S = 300
SNAP_KEEP_DAYS = 7


def _digits(imei: str | None) -> str:
    text = str(imei or "").strip().lower()
    compact = "".join(ch for ch in text if ch in "0123456789abcdef")
    if compact.startswith("d4") and len(compact) in {11, 12}:
        return compact[:11]
    if compact.startswith("d4") and len(compact) == 14 and compact.endswith("00"):
        return compact[:11]
    return "".join(ch for ch in text if ch.isdigit())


def split_addr(addr: str | None) -> tuple[str, str]:
    raw = str(addr or "")
    if ":" not in raw:
        return raw, ""
    ip, _, port = raw.rpartition(":")
    return ip, port


def _parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _age_s(ts: str | None, now: datetime) -> float | None:
    dt = _parse_ts(ts)
    if dt is None:
        return None
    return (now - dt).total_seconds()


def build_view(rows: list[dict[str, Any]], now_iso: str) -> dict[str, Any]:
    now = _parse_ts(now_iso) or datetime.now(timezone.utc)
    items: list[dict[str, Any]] = []
    connected = 0
    silent = 0
    live_sockets = 0
    for row in rows:
        links = list(row.get("links") or [])
        live = [link for link in links if link.get("live")]
        last_info = row.get("last_info_at")
        age = _age_s(last_info, now)
        is_live = bool(live)
        if last_info:
            is_silent = age is not None and age >= SILENT_S
        else:
            first_age = _age_s(row.get("first_at"), now)
            is_silent = first_age is not None and first_age >= SILENT_S
        if is_live:
            connected += 1
            live_sockets += len(live)
        if is_silent and (last_info or row.get("first_at")):
            silent += 1
        items.append(
            {
                "imei": row.get("imei") or row.get("_id"),
                "live": is_live,
                "connections": len(live) if is_live else len(links),
                "live_connections": len(live),
                "links": [
                    {
                        "addr": link.get("addr"),
                        "ip": link.get("ip"),
                        "port": link.get("port"),
                        "live": bool(link.get("live")),
                        "last_at": link.get("last_at"),
                    }
                    for link in links
                ],
                "last_info_at": last_info,
                "last_api_at": row.get("last_api_at"),
                "last_api_status": row.get("last_api_status"),
                "last_api_error": row.get("last_api_error"),
                "last_http": row.get("last_http"),
                "silent_2h": bool(is_silent and (last_info or row.get("first_at"))),
                "age_s": None if age is None else int(age),
            }
        )
    items.sort(key=lambda item: (not item["live"], not item["silent_2h"], str(item.get("imei") or "")))
    return {
        "connected": connected,
        "live_sockets": live_sockets,
        "silent_2h": silent,
        "known": len(items),
        "items": items,
    }


async def ensure_indexes(db) -> None:
    await db.imei_stats.create_index("ts")


async def note(
    db,
    *,
    imei: str | None,
    addr: str | None,
    ip: str | None = None,
    when: str,
    info: bool = False,
    api_status: str | None = None,
    api_error: str | None = None,
    http_status: int | None = None,
) -> None:
    ident = _digits(imei)
    if len(ident) < 8:
        return
    fields: dict[str, Any] = {"imei": ident, "updated_at": when}
    if info:
        fields["last_info_at"] = when
    if api_status is not None:
        fields["last_api_at"] = when
        fields["last_api_status"] = api_status
        fields["last_api_error"] = api_error
        fields["last_http"] = http_status
    link_expr: Any = {"$ifNull": ["$links", []]}
    if addr:
        host, port = split_addr(addr)
        link = {
            "addr": addr,
            "ip": ip or host,
            "port": port,
            "live": True,
            "last_at": when,
        }
        link_expr = {
            "$slice": [
                {
                    "$concatArrays": [
                        {
                            "$filter": {
                                "input": {"$ifNull": ["$links", []]},
                                "as": "link",
                                "cond": {"$ne": ["$$link.addr", addr]},
                            }
                        },
                        [link],
                    ]
                },
                -MAX_LINKS,
            ]
        }
    await db.imei_roster.update_one(
        {"_id": ident},
        [
            {
                "$set": {
                    **fields,
                    "first_at": {"$ifNull": ["$first_at", when]},
                    "links": link_expr,
                }
            }
        ],
        upsert=True,
    )


async def mark_offline(db, addr: str | None, when: str) -> None:
    if not addr:
        return
    await db.imei_roster.update_many(
        {"links.addr": addr},
        {"$set": {"links.$[el].live": False, "updated_at": when}},
        array_filters=[{"el.addr": addr}],
    )


async def mark_all_offline(db, when: str) -> None:
    await db.imei_roster.update_many(
        {},
        {"$set": {"links.$[].live": False, "updated_at": when}},
    )


async def report(db, now_iso: str) -> dict[str, Any]:
    rows = await db.imei_roster.find({}).sort("imei", 1).to_list(2000)
    view = build_view(rows, now_iso)
    stats = await (
        db.imei_stats.find({}, {"_id": 0})
        .sort("ts", -1)
        .limit(48)
        .to_list(48)
    )
    view["stats"] = list(reversed(stats))
    view["since"] = "desde el arranque de esta versión"
    return view


async def write_snapshot(db, now_iso: str) -> None:
    view = build_view(await db.imei_roster.find({}).to_list(2000), now_iso)
    await db.imei_stats.insert_one(
        {
            "ts": now_iso,
            "connected": view["connected"],
            "live_sockets": view["live_sockets"],
            "silent_2h": view["silent_2h"],
            "known": view["known"],
        }
    )
    cutoff = (datetime.now(timezone.utc) - timedelta(days=SNAP_KEEP_DAYS)).isoformat()
    await db.imei_stats.delete_many({"ts": {"$lt": cutoff}})


async def snapshot_loop(db, now_fn) -> None:
    import asyncio

    await asyncio.sleep(60)
    while True:
        try:
            await write_snapshot(db, now_fn())
        except Exception:
            log.exception("imei roster snapshot")
        await asyncio.sleep(SNAP_EVERY_S)
