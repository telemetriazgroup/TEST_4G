"""
Homologación POLLO → JSON estándar (datos_homologar.md).

Parseo puro, sin I/O. El envío HTTP vive en main.py para no bloquear el socket 9915.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

OP_SENSOR = "82A700"
OP_CONTROL = "82A701"
OP_IO = "82A702"
OP_CAPTION = "82A703"
OP_ALARM = "82A706"
OPS_STANDARD = (OP_SENSOR, OP_CONTROL, OP_ALARM)
D0X_RE = re.compile(r"^d\d{2}$", re.IGNORECASE)


def env_enabled() -> bool:
    raw = (os.getenv("HOMOLOGATE_ENABLED", "1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


TK_URL_DEFAULT = "http://161.132.53.51:9050/TermoKing/"
TK_CMD_D02 = "1B0204000082A71000CAE91B04"
TK_CMD_D03 = "1B0204000082A71001DAC81B04"
TK_GAP_S = 5.0
TK_PERIOD_S = 120.0
TK_FIRST_WAIT_S = 180.0
POLL_MINUTES_MIN = 2
POLL_MINUTES_MAX = 10


def first_wait_left(seen_at: datetime | None, now: datetime, spread_s: float = 0) -> float:
    """Segundos que faltan para la primera consulta de esta conexión.

    Sin IMEI todavía, devuelve 1 para seguir esperando sin consultar.
    Con IMEI, el mínimo es TK_FIRST_WAIT_S; spread_s reparte el arranque.
    """
    if seen_at is None:
        return 1.0
    if seen_at.tzinfo is None:
        seen_at = seen_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    need = TK_FIRST_WAIT_S + max(0.0, spread_s)
    return max(0.0, need - (now - seen_at).total_seconds())


def parse_poll_minutes(value: Any) -> int:
    """Minutos entre consultas. De 2 a 10."""
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        raise ValueError("el intervalo debe ser un número de minutos")
    if minutes < POLL_MINUTES_MIN or minutes > POLL_MINUTES_MAX:
        raise ValueError(
            f"el intervalo va de {POLL_MINUTES_MIN} a {POLL_MINUTES_MAX} minutos"
        )
    return minutes


def poll_minutes_for(general: int, overrides: dict[str, int], imei: str | None) -> int:
    """Minutos de este IMEI, o el general si no tiene valor propio."""
    key = normalize_ident(imei) or ""
    if key and key in overrides:
        return int(overrides[key])
    return int(general)


def env_url() -> str:
    return (os.getenv("HOMOLOGATE_URL", "") or "").strip()


def tk_url() -> str:
    return env_url() or TK_URL_DEFAULT


def env_unit() -> str:
    return (os.getenv("HOMOLOGATE_UNIT", "UNIT111") or "UNIT111").strip() or "UNIT111"


def env_timeout() -> float:
    try:
        return max(1.0, float(os.getenv("HOMOLOGATE_TIMEOUT_S", "5")))
    except ValueError:
        return 5.0


def env_retries() -> int:
    try:
        return max(1, min(int(os.getenv("HOMOLOGATE_RETRIES", "3")), 8))
    except ValueError:
        return 3


def env_dedup_s() -> int:
    try:
        return max(0, min(int(os.getenv("HOMOLOGATE_DEDUP_S", "30")), 600))
    except ValueError:
        return 30


def env_queue_interval_s() -> float:
    try:
        return max(0.0, min(float(os.getenv("HOMOLOGATE_QUEUE_INTERVAL_S", "5")), 120))
    except ValueError:
        return 5.0


def env_tz() -> ZoneInfo:
    name = (os.getenv("HOMOLOGATE_TZ", "America/Lima") or "America/Lima").strip()
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("America/Lima")


def hour_key(ts: str | None) -> str:
    """Misma clave que el frontend: YYYY-MM-DD HH:00 en zona local (Lima)."""
    if not ts:
        return "desconocida"
    raw = str(ts).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local = dt.astimezone(env_tz())
        return f"{local.year:04d}-{local.month:02d}-{local.day:02d} {local.hour:02d}:00"
    except Exception:
        return "desconocida"


def date_key(ts: str | None) -> str:
    """YYYY-MM-DD en zona local (Lima), alineado con hour_key."""
    hk = hour_key(ts)
    return hk[:10] if len(hk) >= 10 and hk != "desconocida" else "desconocida"


def destination_host(url: str | None = None) -> str | None:
    target = url if url is not None else env_url()
    if not target:
        return None
    try:
        return urlparse(target).netloc or None
    except Exception:
        return None


def split_json_objects(raw: str) -> list[dict[str, Any]]:
    """Parte JSON concatenados (`}{`) con contador de llaves."""
    text = str(raw or "")
    if "{" not in text:
        return []
    objs: list[dict[str, Any]] = []
    depth = 0
    start = -1
    in_str = False
    escape = False
    for i, ch in enumerate(text):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth <= 0:
                continue
            depth -= 1
            if depth == 0 and start >= 0:
                chunk = text[start : i + 1]
                try:
                    parsed = json.loads(chunk)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict):
                    objs.append(parsed)
                start = -1
    return objs


def normalize_hex(value: Any) -> str:
    return re.sub(r"[\s:]", "", str(value or "")).upper()


def has_d0x(obj: dict[str, Any]) -> bool:
    return any(isinstance(k, str) and D0X_RE.match(k) for k in obj)


def index_opcodes(obj: dict[str, Any]) -> dict[str, str]:
    """Opcode → valor hex original (sin remapear por nombre d0x)."""
    found: dict[str, str] = {}
    for value in obj.values():
        if not isinstance(value, str):
            continue
        hexv = normalize_hex(value)
        if not hexv:
            continue
        for op in (OP_SENSOR, OP_CONTROL, OP_IO, OP_CAPTION, OP_ALARM):
            if op in hexv and op not in found:
                found[op] = hexv
    return found


def payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_standard(obj: dict[str, Any], unit: str | None = None) -> dict[str, Any] | None:
    ident = obj.get("i")
    if ident is None or str(ident).strip() == "":
        return None
    if not has_d0x(obj):
        return None
    ops = index_opcodes(obj)
    sensor = ops.get(OP_SENSOR)
    control = ops.get(OP_CONTROL)
    if not sensor or not control:
        return None
    payload: dict[str, Any] = {
        "i": str(ident),
        "d01": unit or env_unit(),
        "d02": sensor,
        "d03": control,
    }
    alarm = ops.get(OP_ALARM)
    if alarm:
        payload["d08"] = alarm
    return payload


def classify_frame(doc: dict[str, Any]) -> dict[str, Any]:
    """
    Decide si un mensaje persistido debe generar POST.

    status:
      skip | incomplete | ready
    """
    direction = (doc.get("direction") or "rx").lower()
    value_type = (doc.get("value_type") or "").lower()
    raw = doc.get("text") or ""
    result: dict[str, Any] = {
        "status": "skip",
        "reason": "",
        "objects": 0,
        "opcodes": [],
        "payload": None,
        "payload_hash": None,
    }

    if direction != "rx":
        result["reason"] = "not_rx"
        return result
    if value_type == "tcp_header":
        result["reason"] = "tcp_header"
        return result
    if not str(raw).strip():
        result["reason"] = "empty_text"
        return result

    objects = split_json_objects(raw)
    result["objects"] = len(objects)
    if not objects:
        result["reason"] = "no_json"
        return result

    data_objs = [o for o in objects if has_d0x(o)]
    if not data_objs:
        result["reason"] = "status_rs"
        return result

    # Un POST por frame: primer objeto de datos completo
    incomplete = False
    for obj in data_objs:
        ops = index_opcodes(obj)
        result["opcodes"] = sorted(ops.keys())
        if not obj.get("i"):
            incomplete = True
            result["reason"] = "missing_i"
            continue
        payload = build_standard(obj)
        if payload:
            result["status"] = "ready"
            result["reason"] = "ok"
            result["payload"] = payload
            result["payload_hash"] = payload_hash(payload)
            return result
        incomplete = True
        result["reason"] = "incomplete_opcodes"

    if incomplete:
        result["status"] = "incomplete"
    return result


_HEX = set("0123456789abcdef")


def _unstuff_mac(blob: str) -> str | None:
    """Latido de 8 bytes: un 0 delante de cada byte siguiente y sin el último dígito."""
    if len(blob) != 16 or not blob.startswith("d4"):
        return None
    out = blob[:2]
    i = 2
    while len(blob) - i > 2:
        group = blob[i : i + 3]
        if group[0] != "0":
            return None
        out += group[1:]
        i += 3
    if blob[i] != "0":
        return None
    out += blob[i + 1]
    if len(out) != 11:
        return None
    return out


def short_mac_id(raw: str | None) -> str | None:
    """Identificador corto del equipo de red, por ejemplo d4ad20e010d."""
    blob = str(raw or "").strip().lower()
    if not blob or any(ch not in _HEX for ch in blob) or not blob.startswith("d4"):
        return None
    if len(blob) == 11:
        return blob
    if len(blob) == 12:
        return blob[:11]
    if len(blob) == 14 and blob.endswith("00"):
        return blob[:11]
    if len(blob) == 16:
        return _unstuff_mac(blob)
    return None


def normalize_ident(raw: str | None) -> str | None:
    """IMEI numérico, o la forma corta de la MAC si el equipo empieza por d4."""
    text = str(raw or "").strip().lower()
    if text.isdigit() and 8 <= len(text) <= 20:
        return text
    compact = "".join(ch for ch in text if ch in _HEX)
    return short_mac_id(compact)


def _ident_from_head(head: str) -> str | None:
    mac = short_mac_id(head)
    if mac:
        return mac
    return _ascii_digits(head)


def _ascii_digits(hex_pairs: str) -> str | None:
    raw = str(hex_pairs or "")
    if not raw or len(raw) % 2:
        return None
    try:
        text = bytes.fromhex(raw).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return None
    if not text.isdigit() or not 14 <= len(text) <= 17:
        return None
    return text


_TK_OP_RE = re.compile(r"82a7[0-9a-f]{2}|8219[0-9a-f]{2}|0202|0203|0208")


def tk_reply_opcode(payload: str | None) -> str | None:
    """Código de respuesta dentro de la trama: 82a700, 82a706, 821931, 0202…"""
    match = _TK_OP_RE.search(str(payload or "").lower())
    return match.group(0) if match else None


def parse_tk_rx(hex_str: str | None) -> dict[str, Any] | None:
    """IMEI en ASCII-hex y la trama que empieza en 1b02.

    El módem puede separar el IMEI con ffffffff o pegar la trama justo
    después. Un ffffffff que va dentro de la trama no es el separador.
    Los equipos de red empiezan por d4: el latido viene relleno y la
    respuesta trae la MAC pegada a la trama. El identificador es la forma corta.
    """
    blob = re.sub(r"[^0-9a-fA-F]", "", str(hex_str or "")).lower()
    if not blob:
        return None
    start = blob.find("1b02")
    if start < 0:
        imei = _ident_from_head(blob)
        if imei:
            return {"imei": imei, "payload": "", "opcode": None}
        return None
    head = blob[:start]
    marker = "ffffffff"
    if head.endswith(marker):
        head = head[: -len(marker)]
    imei = _ident_from_head(head)
    payload = blob[start:]
    opcode = tk_reply_opcode(payload)
    if imei or payload:
        return {"imei": imei, "payload": payload, "opcode": opcode}
    return None


def poll_state(
    *,
    grace_left: float,
    last_query_age_s: float | None,
    last_answer_age_s: float | None,
    period_s: float,
) -> str:
    """Estado de consulta de un equipo en línea."""
    if grace_left > 0:
        return "espera"
    if last_query_age_s is None or last_query_age_s > period_s + 90:
        return "atrasado"
    if last_answer_age_s is not None and last_answer_age_s <= period_s + 90:
        return "contesto"
    return "sin_respuesta"


def poll_summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"en_linea": len(rows), "espera": 0, "atrasado": 0, "contesto": 0, "sin_respuesta": 0}
    for row in rows:
        state = row.get("state")
        if state in counts:
            counts[state] += 1
    return counts


def board_cards(live: list[dict[str, Any]], last: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Una ficha por equipo. Los intentos sin identificador quedan en una sola ficha."""
    by_ident: dict[str, dict[str, Any]] = {}
    missing: dict[str, Any] = {
        "i": None,
        "kind": "missing",
        "count": 0,
        "live_count": 0,
        "status": None,
        "error": None,
        "http_status": None,
        "ts": None,
        "addr": None,
        "ip": None,
        "live": False,
    }
    seen_addr: set[str] = set()

    def newer(left: Any, right: Any) -> bool:
        return str(left or "") >= str(right or "")

    def touch_missing(entry: dict[str, Any], live_flag: bool) -> None:
        missing["count"] += 1
        if live_flag:
            missing["live_count"] += 1
            missing["live"] = True
        if newer(entry.get("ts"), missing.get("ts")) or not missing.get("ts"):
            missing["ts"] = entry.get("ts")
            missing["status"] = entry.get("status") or ("pending" if live_flag else "error")
            missing["error"] = entry.get("error")
            missing["http_status"] = entry.get("http_status")
            missing["addr"] = entry.get("addr")
            missing["ip"] = entry.get("ip")

    for dev in live:
        imei = normalize_ident(dev.get("imei")) or (str(dev.get("imei")).strip() if dev.get("imei") else None)
        addr = dev.get("addr")
        remembered = last.get(imei) if imei else None
        if remembered is None and addr:
            remembered = last.get(f"addr:{addr}")
        remembered = remembered or {}
        if addr:
            seen_addr.add(str(addr))
        if imei:
            candidate = {
                "i": imei,
                "kind": "imei",
                "addr": addr,
                "ip": dev.get("ip"),
                "status": remembered.get("status") or "pending",
                "error": remembered.get("error"),
                "http_status": remembered.get("http_status"),
                "ts": remembered.get("ts"),
                "live": True,
            }
            current = by_ident.get(imei)
            if current is None:
                by_ident[imei] = candidate
            else:
                current["live"] = True
                if newer(candidate.get("ts"), current.get("ts")):
                    by_ident[imei] = candidate
            continue
        touch_missing(
            {
                "ts": remembered.get("ts"),
                "status": remembered.get("status") or "pending",
                "error": remembered.get("error"),
                "http_status": remembered.get("http_status"),
                "addr": addr,
                "ip": dev.get("ip"),
            },
            True,
        )

    for entry in last.values():
        imei = normalize_ident(entry.get("i")) or (str(entry.get("i")).strip() if entry.get("i") else None)
        addr = entry.get("addr")
        if imei:
            if imei in by_ident:
                continue
            by_ident[imei] = {
                "i": imei,
                "kind": "imei",
                "addr": addr,
                "ip": entry.get("ip"),
                "status": entry.get("status") or "error",
                "error": entry.get("error"),
                "http_status": entry.get("http_status"),
                "ts": entry.get("ts"),
                "live": False,
            }
            continue
        if addr and str(addr) in seen_addr:
            continue
        if addr:
            seen_addr.add(str(addr))
        touch_missing(entry, False)

    cards = list(by_ident.values())

    def rank(card: dict[str, Any]) -> int:
        if card.get("live") and card.get("status") != "ok":
            return 0
        if card.get("live"):
            return 1
        if card.get("status") != "ok":
            return 2
        return 3

    cards.sort(key=lambda card: str(card.get("ts") or ""), reverse=True)
    cards.sort(key=rank)
    if missing["count"]:
        if missing["live"]:
            cards.insert(0, missing)
        else:
            cards.append(missing)

    live_cards = [card for card in cards if card.get("kind") == "imei" and card.get("live")]
    return {
        "items": cards,
        "live_sessions": len(live),
        "with_imei": len(live_cards),
        "ok": sum(1 for card in live_cards if card.get("status") == "ok"),
        "error": sum(1 for card in live_cards if card.get("status") not in {"ok", "pending"}),
        "pending": sum(1 for card in live_cards if card.get("status") == "pending"),
        "missing": missing["count"],
        "missing_live": missing["live_count"],
    }


def build_tk_payload(imei: str, d02: str, d03: str, unit: str | None = None) -> dict[str, Any]:
    return {
        "i": str(imei),
        "d01": unit or env_unit(),
        "d02": str(d02 or "").lower(),
        "d03": str(d03 or "").lower(),
        "d08": "",
    }
