"""Consulta NATIONAL_USA_UNIT y arma el JSON para la API.

Grupo 1, una conexión: UNIT111, y si responde, UNIT222 y UNIT333 cada 15 s.
Grupo 2, la otra conexión: si UNIT111 no responde, UNIT444, y si responde, UNIT555 a los 20 s.
Cada unidad se pide con NATIONAL_USA_UNITnnn_GET_DATA.
La respuesta se parte en tramas 1B02040000 … 1B04.
El ciclo vuelve a UNIT111 al minuto.
"""

from __future__ import annotations

import json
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
# Espera para decidir que la unidad no contestó, y hueco antes de la siguiente.
PROBE_TIMEOUT_S = 8.0
GAP_S = (15.0, 20.0)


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


def leader(group: int) -> str:
    return GROUPS[group][0]


def followers(group: int) -> tuple[str, ...]:
    return GROUPS[group][1:]


def gap_s(group: int) -> float:
    return GAP_S[group]


def _ascii_from_hex(hex_text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", hex_text or "")
    if len(cleaned) < 2 or len(cleaned) % 2:
        return ""
    try:
        return bytes.fromhex(cleaned).decode("utf-8", errors="ignore")
    except ValueError:
        return ""


def _frames_in(blob: str) -> dict[str, str]:
    frames: dict[str, str] = {}
    for match in FRAME_RE.finditer((blob or "").upper()):
        opcode = match.group(1).upper()
        if opcode in OP_FIELD and opcode not in frames:
            frames[opcode] = match.group(0).upper()
    return frames


def _json_answer(blob: str) -> tuple[str | None, dict[str, str]]:
    raw = blob or ""
    if "{" not in raw or "}" not in raw:
        return None, {}
    try:
        obj = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except json.JSONDecodeError:
        return None, {}
    if not isinstance(obj, dict):
        return None, {}
    named = UNIT_RE.search(str(obj.get("i") or ""))
    unit = named.group(0) if named else None
    frames: dict[str, str] = {}
    field_for = {field: opcode for opcode, field in OP_FIELD.items()}
    for field, opcode in field_for.items():
        value = obj.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        inner = _frames_in(value)
        frames[opcode] = inner.get(opcode) or value.strip().upper()
    return unit, frames


def extract_frames(text: str | None, hex_text: str | None) -> tuple[str | None, dict[str, str]]:
    raw_text = str(text or "")
    decoded = _ascii_from_hex(str(hex_text or ""))
    unit = None
    for blob in (raw_text, decoded):
        found = UNIT_RE.search(blob)
        if found:
            unit = found.group(0)
            break
    frames = _frames_in(re.sub(r"[^0-9A-Fa-f]", "", str(hex_text or "")))
    for blob in (raw_text, decoded):
        for opcode, frame in _frames_in(blob).items():
            frames.setdefault(opcode, frame)
        named, from_json = _json_answer(blob)
        if named:
            unit = named
        for opcode, frame in from_json.items():
            frames.setdefault(opcode, frame)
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
