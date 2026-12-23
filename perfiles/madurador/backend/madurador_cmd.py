"""Comandos RS485 del madurador (DTU). Sin I/O.

Cada orden sale como <DIR_DEVICE>_<COMANDO>. El IMEI o la MAC eligen el
socket; el nombre del equipo es el que viaja en el bus.
"""

from __future__ import annotations

import re
from typing import Any

from homologate import loose_object, payload_text

COMMAND_TTL_S = 2 * 3600
WINDOW_S = 2.0
GAP_S = 0.2
DIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,28}$")
PGET_RE = re.compile(r"PGet:([0-9eE.+\-,]+)")

# Campo PGet (1..44) → clave estable.
PGET_FIELDS: list[tuple[int, str, str, str]] = [
    (1, "t_setpoint", "T_Setpoint", "°C"),
    (2, "t_suministro", "T_Suministro", "°C"),
    (3, "t_retorno", "T_Retorno", "°C"),
    (4, "t_usda1", "T_Usda1", "°C"),
    (5, "t_usda2", "T_Usda2", "°C"),
    (6, "t_usda3", "T_Usda3", "°C"),
    (7, "t_usda4", "T_Usda4", "°C"),
    (8, "p_humedad_sp", "P_HumedadSP", "%"),
    (9, "p_humedad", "P_Humedad", "%"),
    (10, "p_co2_sp", "P_Co2SP", "%"),
    (11, "p_co2", "P_Co2", "%"),
    (12, "ppm_now", "PPM_Now", "ppm"),
    (13, "ppm_sp", "PPM_SP", "ppm"),
    (14, "ppm_emax", "PPM_Emax", "ppm"),
    (15, "ppm_emin", "PPM_Emin", "ppm"),
    (16, "ppm_enable", "PPM_Enable", ""),
    (17, "ppm_hduration", "PPM_HDuration", "h"),
    (18, "ppm_mduration", "PPM_MDuration", "min"),
    (19, "ppm_horas", "PPM_Horas", "h"),
    (20, "ppm_minutos", "PPM_Minutos", "min"),
    (21, "ppm_segundos", "PPM_Segundos", "s"),
    (22, "ppm_tmax", "PPM_Tmax", "s"),
    (23, "ppm_tmin", "PPM_Tmin", "s"),
    (24, "ppm_tpulso", "PPM_Tpulso", "s"),
    (25, "ppm_tinyeccion", "PPM_Tinyeccion", "s"),
    (26, "hum_emax", "Hum_Emax", "%"),
    (27, "hum_emin", "Hum_Emin", "%"),
    (28, "hum_enable", "Hum_Enable", ""),
    (29, "hum_reposo", "Hum_Reposo", "s"),
    (30, "hum_sp", "Hum_SP", "%"),
    (31, "hum_tmax", "Hum_Tmax", "s"),
    (32, "hum_tmin", "Hum_Tmin", "s"),
    (33, "hum_ventana", "Hum_Ventana", "s"),
    (34, "co2_sp", "CO2_SP", "%"),
    (35, "tk_state", "Tk_State", ""),
    (36, "t_ambiente", "T_Ambiente", "°C"),
    (37, "t_evaporador", "T_Evaporador", "°C"),
    (38, "t_condensador", "T_Condensador", "°C"),
    (39, "ppm_muestras", "PPM_Muestras", ""),
    (40, "s_power", "S_Power", ""),
    (41, "s_humedad", "S_Humedad", ""),
    (42, "rele1", "Rele1", ""),
    (43, "rele2", "Rele2", ""),
    (44, "rele3", "Rele3", ""),
]

# SET_… : enteros, se confirman en el campo PGet.
SET_SPECS: dict[str, dict[str, Any]] = {
    "SET_PPM_SP": {"label": "Setpoint de etileno", "unit": "ppm", "min": 0, "max": 1000, "pget": 13},
    "SET_PPM_EMAX": {"label": "Error máximo de etileno", "unit": "ppm", "min": 0, "max": 1000, "pget": 14},
    "SET_PPM_EMIN": {"label": "Error mínimo de etileno", "unit": "ppm", "min": 0, "max": 1000, "pget": 15},
    "SET_PPM_TMAX": {"label": "Tiempo máximo de inyección", "unit": "s", "min": 0, "max": 60000, "pget": 22},
    "SET_PPM_TMIN": {"label": "Tiempo mínimo de inyección", "unit": "s", "min": 0, "max": 60000, "pget": 23},
    "SET_PPM_TINYECCION": {"label": "Ciclo entre inyecciones", "unit": "s", "min": 0, "max": 254, "pget": 25},
    "SET_PPM_TMUESTRAS": {"label": "Muestras del sensor", "unit": "", "min": 0, "max": 100, "pget": 39},
    "SET_PPM_HDURATION": {"label": "Duración de maduración, horas", "unit": "h", "min": 0, "max": 254, "pget": 17},
    "SET_PPM_MDURATION": {"label": "Duración de maduración, minutos", "unit": "min", "min": 0, "max": 59, "pget": 18},
    "SET_HUM_SP": {"label": "Setpoint de humedad", "unit": "%", "min": 0, "max": 100, "pget": 30},
    "SET_HUM_EMAX": {"label": "Error máximo de humedad", "unit": "%", "min": 0, "max": 100, "pget": 26},
    "SET_HUM_EMIN": {"label": "Error mínimo de humedad", "unit": "%", "min": 0, "max": 100, "pget": 27},
    "SET_HUM_TMAX": {"label": "Tiempo máximo de agua", "unit": "s", "min": 0, "max": 254, "pget": 31},
    "SET_HUM_TMIN": {"label": "Tiempo mínimo de agua", "unit": "s", "min": 0, "max": 254, "pget": 32},
    "SET_HUM_REPOSO": {"label": "Reposo entre humidificaciones", "unit": "s", "min": 0, "max": 254, "pget": 29},
    "SET_HUM_VENTANA": {"label": "Purga de aire", "unit": "s", "min": 1, "max": 254, "pget": 33},
}

OP_SPECS: dict[str, dict[str, Any]] = {
    "GET_DATA": {"label": "Pedir trama PGet", "ack": ("SOLICITANDO DATOS",), "confirm": "pget"},
    "GET_MP5000": {"label": "Leer el reefer", "ack": ("INIANDO LECTURA MP5000", "INICIANDO LECTURA MP5000"), "confirm": "ack"},
    "RIPENER_RUN": {"label": "Iniciar maduración", "ack": ("RIPENER RUN", "ACTIVANDO RIPENER"), "confirm": "ack"},
    "RIPENER_PAUSE": {"label": "Pausar maduración", "ack": ("RIPENER PAUSE", "PAUSANDO RIPENER"), "confirm": "ack"},
    "RIPENER_STOP": {"label": "Detener maduración", "ack": ("RIPENER STOP", "STOP RIPENER"), "confirm": "ack"},
    "HUMEDAD_RUN": {"label": "Activar humidificación", "ack": ("HUMEDAD RUN", "ACTIVANDO HUMEDAD"), "confirm": "ack"},
    "HUMEDAD_STOP": {"label": "Detener humidificación", "ack": ("HUMEDAD STOP", "DESACTIVANDO HUMEDAD"), "confirm": "ack"},
    "RUN_PLANT": {"label": "Encender el reefer", "ack": ("RUN PLANT", "ENCENDIENDO PLANTA"), "confirm": "ack"},
    "STOP_PLANT": {"label": "Apagar el reefer", "ack": ("STOP PLANT", "PARANDO PLANTA"), "confirm": "ack"},
    "VENTILACION": {"label": "Modo ventilación", "ack": ("VENTILACION OK", "MODO VENTILACION"), "confirm": "ack"},
}

# RESET y CONFIG? reinician el equipo. No se ofrecen ni se envían.
BLOCKED = {"RESET", "CONFIG", "CONFIG?"}

TW_FORBIDDEN = {7, 25, 27, 28, 31, 32, 33, 34, 41, 42, 44, 45, 46, 47, 48, 49, 50}
TW_TEXT = {25, 31, 32, 33, 41, 42}
TW_PGET = {0: 1, 3: 34, 4: 30, 8: 41}


def clean_dir(value: str | None) -> str:
    name = str(value or "").strip()
    if not DIR_RE.fullmatch(name):
        raise ValueError("dir debe tener 1 a 29 caracteres: letras, números, _ o -")
    return name


def names_collide(a: str, b: str) -> bool:
    left, right = a.upper(), b.upper()
    if not left or not right or left == right:
        return False
    return left in right or right in left


def frame_text(hex_str: str | None, text: str | None) -> str:
    return payload_text(hex_str, text)


def dir_from_text(text: str | None) -> str:
    obj = loose_object(text) or {}
    raw = obj.get("i")
    if raw is None:
        return ""
    name = str(raw).strip()
    return name if DIR_RE.fullmatch(name) else ""


def is_server_get(text: str | None) -> bool:
    return "Server_Get" in str(text or "")


def pause_event(text: str | None) -> str | None:
    raw = str(text or "").upper()
    if "PASOS EN PAUSA" in raw:
        return "pause"
    if "PASOS REANUDADOS" in raw or "SE REANUDAN LOS PASOS" in raw:
        return "resume"
    return None


def parse_pget(text: str | None) -> dict[str, Any] | None:
    raw = str(text or "")
    obj = loose_object(raw) or {}
    rs = obj.get("rs") if isinstance(obj.get("rs"), str) else raw
    match = PGET_RE.search(str(rs or ""))
    if not match:
        return None
    parts = match.group(1).split(",")
    values: dict[str, Any] = {"fields": len(parts), "raw": parts}
    for idx, key, _name, _unit in PGET_FIELDS:
        if idx > len(parts):
            break
        token = parts[idx - 1].strip()
        try:
            num = float(token)
        except ValueError:
            continue
        values[key] = int(num) if num.is_integer() and "." not in token else num
    if obj.get("i"):
        values["dir"] = str(obj.get("i"))
    return values


def _int_value(value: Any, spec: dict[str, Any]) -> int:
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("el valor SET debe ser un entero") from exc
    if not num.is_integer():
        raise ValueError("el valor SET debe ser un entero")
    n = int(num)
    if n < int(spec["min"]) or n > int(spec["max"]):
        raise ValueError(f"valor fuera de rango {spec['min']}–{spec['max']}")
    return n


def _tw_number(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("valor TW numérico requerido") from exc
    if abs(num) >= 10000:
        raise ValueError("valor TW fuera de rango")
    text = f"{num:.1f}".rstrip("0").rstrip(".")
    return text


def build_tw(writes: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    rows = list(writes or [])
    if not rows:
        raise ValueError("TW requiere al menos un índice")
    if len(rows) > 10:
        raise ValueError("TW admite hasta 10 escrituras por mensaje")
    built: list[dict[str, Any]] = []
    seen_afam = False
    for item in rows:
        try:
            idx = int(item.get("idx"))
            div = int(item.get("div") if item.get("div") is not None else item.get("fp") or 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("idx y div de TW deben ser enteros") from exc
        if idx < 0 or idx >= 44:
            raise ValueError("el equipo solo acepta índices menores a 44")
        if idx in TW_FORBIDDEN or idx in TW_TEXT:
            raise ValueError(f"índice {idx} no se puede enviar")
        if div < 1 or div > 100:
            raise ValueError("el divisor va de 1 a 100")
        value = item.get("value")
        num = float(value)
        if idx == 0 and (num < -50 or num > 60):
            raise ValueError("la temperatura va de −50 a 60 °C")
        if idx == 9 and int(num) == 2:
            seen_afam = True
        if idx == 3 and not seen_afam:
            raise ValueError("el setpoint de CO2 exige TW(9,2,1) antes")
        built.append({"idx": idx, "value": num, "div": div, "text": _tw_number(num)})
    if any(row["idx"] == 0 for row in built) and built[0]["idx"] != 0:
        raise ValueError("si hay cambio de temperatura, TW(0,…) va primero")
    return built


def build(
    dir_device: str,
    cmd: str,
    *,
    value: Any = None,
    writes: list[dict[str, Any]] | None = None,
    n: int | None = None,
    t: int | None = None,
) -> dict[str, Any]:
    name = clean_dir(dir_device)
    command = str(cmd or "").strip().upper()
    if command in BLOCKED or command.endswith("_RESET") or "RESET" in command:
        raise ValueError("RESET y CONFIG? no se envían")
    if command == "SET_DIR":
        new_name = clean_dir(str(value or ""))
        wire = f"{name}_SET_DIR>{new_name}*"
        return {
            "kind": "set_dir",
            "dir": name,
            "cmd": command,
            "value": new_name,
            "wire": wire,
            "confirm": "dir",
            "label": f"Cambiar nombre a {new_name}",
        }
    if command in SET_SPECS:
        spec = SET_SPECS[command]
        nval = _int_value(value, spec)
        wire = f"{name}_{command}>{nval}*"
        return {
            "kind": "set",
            "dir": name,
            "cmd": command,
            "value": nval,
            "pget": spec["pget"],
            "wire": wire,
            "confirm": "pget",
            "label": spec["label"],
            "unit": spec["unit"],
        }
    if command in OP_SPECS:
        spec = OP_SPECS[command]
        wire = f"{name}_{command}"
        return {
            "kind": "op",
            "dir": name,
            "cmd": command,
            "wire": wire,
            "confirm": spec["confirm"],
            "ack": list(spec["ack"]),
            "label": spec["label"],
        }
    if command == "RELE":
        try:
            relay = int(n if n is not None else value)
            seconds = int(t if t is not None else 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("RELE pide n=1..3 y t=0..65535") from exc
        if relay not in (1, 2, 3):
            raise ValueError("el relé es 1, 2 o 3")
        if seconds < 0 or seconds > 65535:
            raise ValueError("t va de 0 a 65535 segundos")
        wire = f"{name}_RELE({relay},{seconds})"
        return {
            "kind": "rele",
            "dir": name,
            "cmd": command,
            "n": relay,
            "t": seconds,
            "wire": wire,
            "confirm": "ack",
            "ack": [f"SET_RELE {relay} -> {seconds} OK"],
            "label": f"Relé {relay} durante {seconds} s",
        }
    if command in {"TW", "TRAMA_WRITE"}:
        rows = build_tw(writes if writes is not None else (
            [{"idx": n, "value": value, "div": t}] if n is not None else None
        ))
        if command == "TRAMA_WRITE":
            if len(rows) != 1:
                raise ValueError("Trama_Write escribe un solo parámetro")
            row = rows[0]
            wire = f"{name}_Trama_Write({row['idx']},{row['text']},{row['div']})"
            return {
                "kind": "trama_write",
                "dir": name,
                "cmd": "Trama_Write",
                "writes": rows,
                "wire": wire,
                "confirm": "ack",
                "ack": ["Comando_Aceptado"],
                "label": f"Trama_Write {row['idx']}",
            }
        body = ",".join(f"TW({row['idx']},{row['text']},{row['div']})" for row in rows) + ","
        wire = f"{name}_{body}"
        return {
            "kind": "tw",
            "dir": name,
            "cmd": "TW",
            "writes": rows,
            "wire": wire,
            "confirm": "reefer",
            "label": "Escritura al reefer",
        }
    raise ValueError(f"comando no soportado: {command}")


def ack_matches(job: dict[str, Any], text: str | None) -> bool:
    raw = str(text or "")
    upper = raw.upper()
    for token in job.get("ack") or []:
        if str(token).upper() in upper:
            return True
    if job.get("kind") == "rele":
        return bool(re.search(
            rf"SET_RELE\s+{int(job.get('n') or 0)}\s*->\s*{int(job.get('t') or 0)}\s+OK\b",
            raw,
            re.IGNORECASE,
        ))
    return False


def pget_confirms(job: dict[str, Any], pget: dict[str, Any] | None) -> bool:
    if not pget:
        return False
    if job.get("kind") == "set":
        field = next((key for idx, key, _n, _u in PGET_FIELDS if idx == job.get("pget")), None)
        if not field or field not in pget:
            return False
        try:
            return int(float(pget[field])) == int(job.get("value"))
        except (TypeError, ValueError):
            return False
    if job.get("kind") == "set_dir":
        return str(pget.get("dir") or "") == str(job.get("value") or "")
    if job.get("kind") == "op" and job.get("cmd") == "GET_DATA":
        return True
    if job.get("kind") == "tw":
        for row in job.get("writes") or []:
            idx = int(row.get("idx"))
            field_n = TW_PGET.get(idx)
            if not field_n:
                continue
            key = next(k for i, k, _n, _u in PGET_FIELDS if i == field_n)
            if key not in pget:
                return False
            try:
                if abs(float(pget[key]) - float(row.get("value"))) > 0.15:
                    return False
            except (TypeError, ValueError):
                return False
        return True
    return False


def pget_rows(pget: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    state = pget or {}
    rows = []
    for idx, key, name, unit in PGET_FIELDS:
        rows.append({
            "n": idx,
            "key": key,
            "name": name,
            "unit": unit,
            "value": state.get(key),
        })
    return rows


def catalog(pget: dict[str, Any] | None = None) -> dict[str, Any]:
    state = pget or {}
    sets = []
    for cmd, spec in SET_SPECS.items():
        key = next(k for i, k, _n, _u in PGET_FIELDS if i == spec["pget"])
        sets.append({
            "cmd": cmd,
            "label": spec["label"],
            "unit": spec["unit"],
            "min": spec["min"],
            "max": spec["max"],
            "pget": spec["pget"],
            "current": state.get(key),
        })
    ops = [{"cmd": cmd, "label": spec["label"]} for cmd, spec in OP_SPECS.items()]
    return {
        "format": "<DIR_DEVICE>_<COMANDO>",
        "window": "Server_Get",
        "window_s": WINDOW_S,
        "gap_s": GAP_S,
        "set": sets,
        "ops": ops,
        "rele": {"cmd": "RELE", "n": [1, 2, 3], "t": "0..65535"},
        "tw": {"cmd": "TW", "max": 10, "temp_first": True, "co2_needs_afam": True},
        "trama_write": {"cmd": "Trama_Write"},
        "set_dir": {"cmd": "SET_DIR"},
        "blocked": sorted(BLOCKED),
        "pget": state,
        "fields": pget_rows(state),
    }
