"""Consulta NATIONAL_USA_UNIT y arma el JSON para la API.

Grupo 1, una conexión: UNIT111, UNIT222, UNIT333.
Grupo 2, la otra conexión: UNIT444, UNIT555.
Cada unidad se pide con NATIONAL_USA_UNITnnn_GET_DATA.
La respuesta se parte en tramas 1B02040000 … 1B04.
"""

from __future__ import annotations

import re

GROUPS = (
    ("NATIONAL_USA_UNIT111", "NATIONAL_USA_UNIT222", "NATIONAL_USA_UNIT333"),
    ("NATIONAL_USA_UNIT444", "NATIONAL_USA_UNIT555"),
)
UNIT_RE = re.compile(r"NATIONAL_USA_UNIT\d{3}")
FRAME_RE = re.compile(r"1B02040000(82A7[0-9A-Fa-f]{2})[0-9A-Fa-f]*?1B04")
OP_FIELD = {
    "82A700": "d01",
    "82A701": "d02",
    "82A702": "d03",
    "82A703": "d04",
    "82A706": "d05",
}


def command_for(unit: str) -> str:
    return f"{unit}_GET_DATA"


def unit_group(unit: str) -> int | None:
    for index, group in enumerate(GROUPS):
        if unit in group:
            return index
    return None


def assign_groups(live: list[str], bound: dict[str, int]) -> dict[str, int]:
    """Conserva el grupo de cada conexión viva y libera las que ya no están."""
    live_set = {addr for addr in live if addr}
    return {addr: group for addr, group in bound.items() if addr in live_set and group in (0, 1)}


def plan_commands(live: list[str], bound: dict[str, int], prefer: dict[str, int] | None = None) -> list[tuple[str, str, bool]]:
    """Devuelve (addr, unidad, es_sondeo).

    Una conexión ya identificada recibe las unidades de su grupo.
    Una conexión nueva solo recibe la primera unidad de un grupo libre,
    para ver cuál de las dos líneas es.
    """
    prefer = prefer or {}
    live_set = [addr for addr in dict.fromkeys(live) if addr]
    bound = assign_groups(live_set, bound)
    used = set(bound.values())
    sends: list[tuple[str, str, bool]] = []
    for addr in sorted(live_set):
        if addr in bound:
            for unit in GROUPS[bound[addr]]:
                sends.append((addr, unit, False))
            continue
        free = [group for group in (0, 1) if group not in used]
        if not free:
            continue
        wanted = prefer.get(addr, free[0])
        group = wanted if wanted in free else free[0]
        used.add(group)
        sends.append((addr, GROUPS[group][0], True))
    return sends


def extract_frames(text: str | None, hex_text: str | None) -> tuple[str | None, dict[str, str]]:
    raw_text = str(text or "")
    found = UNIT_RE.search(raw_text)
    unit = found.group(0) if found else None
    source = re.sub(r"[^0-9A-Fa-f]", "", str(hex_text or "")).upper()
    if not source:
        source = re.sub(r"[^0-9A-Fa-f]", "", raw_text).upper()
    if unit is None and source:
        try:
            decoded = bytes.fromhex(source).decode("ascii", errors="ignore")
        except ValueError:
            decoded = ""
        found = UNIT_RE.search(decoded)
        unit = found.group(0) if found else None
    frames: dict[str, str] = {}
    for match in FRAME_RE.finditer(source):
        opcode = match.group(1).upper()
        if opcode in OP_FIELD and opcode not in frames:
            frames[opcode] = match.group(0).upper()
    return unit, frames


def build_payload(unit: str, frames: dict[str, str]) -> dict[str, str] | None:
    sensor = frames.get("82A700")
    if not unit or not sensor:
        return None
    payload = {"i": unit, "d01": sensor}
    for opcode, field in OP_FIELD.items():
        if opcode == "82A700":
            continue
        if opcode in frames:
            payload[field] = frames[opcode]
    return payload
