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
    "SET_PPM_SP": {"mode": "etileno", "label": "Setpoint de etileno", "does": "Fija el setpoint de etileno. Se aplica en el siguiente ciclo de inyección.", "unit": "ppm", "min": 0, "max": 1000, "default": 150, "pget": 13},
    "SET_PPM_EMAX": {"mode": "etileno", "label": "Error máximo de etileno", "does": "Desde este error se inyecta el tiempo máximo.", "unit": "ppm", "min": 0, "max": 1000, "default": 40, "pget": 14},
    "SET_PPM_EMIN": {"mode": "etileno", "label": "Error mínimo de etileno", "does": "Por debajo de este error no se inyecta.", "unit": "ppm", "min": 0, "max": 1000, "default": 2, "pget": 15},
    "SET_PPM_TMAX": {"mode": "etileno", "label": "Tiempo máximo de inyección", "does": "Tiempo de inyección, en segundos, cuando el error llega a EMAX.", "unit": "s", "min": 0, "max": 60000, "default": 10, "pget": 22},
    "SET_PPM_TMIN": {"mode": "etileno", "label": "Tiempo mínimo de inyección", "does": "Tiempo de inyección, en segundos, cuando el error está en EMIN.", "unit": "s", "min": 0, "max": 60000, "default": 1, "pget": 23},
    "SET_PPM_TINYECCION": {"mode": "etileno", "label": "Ciclo entre inyecciones", "does": "Ciclo entre inyecciones: el equipo mide y decide. El tiempo de inyección no lo supera.", "unit": "s", "min": 0, "max": 254, "default": 90, "pget": 25},
    "SET_PPM_TMUESTRAS": {"mode": "etileno", "label": "Muestras del sensor", "does": "Muestras del sensor de etileno por lectura.", "unit": "", "min": 0, "max": 100, "default": 10, "pget": 39},
    "SET_PPM_HDURATION": {"mode": "etileno", "label": "Duración de maduración, horas", "does": "Duración de la maduración, en horas.", "unit": "h", "min": 0, "max": 254, "default": 48, "pget": 17},
    "SET_PPM_MDURATION": {"mode": "etileno", "label": "Duración de maduración, minutos", "does": "Duración de la maduración, en minutos.", "unit": "min", "min": 0, "max": 59, "default": 0, "pget": 18},
    "SET_HUM_SP": {"mode": "humedad", "label": "Setpoint de humedad", "does": "Cambia el setpoint de humedad del madurador. El del reefer se escribe con TW(4,valor,100).", "unit": "%", "min": 0, "max": 100, "default": 90, "pget": 30},
    "SET_HUM_EMAX": {"mode": "humedad", "label": "Error máximo de humedad", "does": "Error máximo de humedad.", "unit": "%", "min": 0, "max": 100, "default": 30, "pget": 26},
    "SET_HUM_EMIN": {"mode": "humedad", "label": "Error mínimo de humedad", "does": "Error mínimo de humedad.", "unit": "%", "min": 0, "max": 100, "default": 3, "pget": 27},
    "SET_HUM_TMAX": {"mode": "humedad", "label": "Tiempo máximo de agua", "does": "Tiempo de agua, en segundos, con error máximo.", "unit": "s", "min": 0, "max": 254, "default": 15, "pget": 31},
    "SET_HUM_TMIN": {"mode": "humedad", "label": "Tiempo mínimo de agua", "does": "Tiempo de agua, en segundos, con error mínimo.", "unit": "s", "min": 0, "max": 254, "default": 5, "pget": 32},
    "SET_HUM_REPOSO": {"mode": "humedad", "label": "Reposo entre humidificaciones", "does": "Espera entre ciclos de humidificación.", "unit": "s", "min": 0, "max": 254, "default": 40, "pget": 29},
    "SET_HUM_VENTANA": {"mode": "humedad", "label": "Purga de aire", "does": "Purga de aire después de cortar el agua.", "unit": "s", "min": 1, "max": 254, "default": 2, "pget": 33},
}

OP_SPECS: dict[str, dict[str, Any]] = {
    "GET_DATA": {"mode": "identificacion", "label": "Pedir trama PGet", "does": "Publica la trama PGet en ese momento.", "ack": ("SOLICITANDO DATOS",), "confirm": "pget", "writes_reefer": False},
    "GET_MP5000": {"mode": "identificacion", "label": "Leer el reefer", "does": "Fuerza una lectura completa del reefer.", "ack": ("INIANDO LECTURA MP5000", "INICIANDO LECTURA MP5000"), "confirm": "ack", "writes_reefer": False},
    "RIPENER_RUN": {"mode": "operacion", "label": "Iniciar maduración", "does": "Activa el ripener y fija en el reefer humedad ON, setpoint de humedad, AFAM+ y setpoint de CO2.", "ack": ("RIPENER RUN", "ACTIVANDO RIPENER"), "confirm": "ack", "writes_reefer": True, "reefer": "TW 8=1, 4=Hum_SP, 9=2, 3=CO2_SP"},
    "RIPENER_PAUSE": {"mode": "operacion", "label": "Pausar maduración", "does": "Pausa la maduración y conserva el contador.", "ack": ("RIPENER PAUSE", "PAUSANDO RIPENER"), "confirm": "ack", "writes_reefer": False},
    "RIPENER_STOP": {"mode": "operacion", "label": "Detener maduración", "does": "Detiene la maduración y pone el contador en 0.", "ack": ("RIPENER STOP", "STOP RIPENER"), "confirm": "ack", "writes_reefer": False},
    "HUMEDAD_RUN": {"mode": "operacion", "label": "Activar humidificación", "does": "Activa la humidificación y el modo humedad del reefer.", "ack": ("HUMEDAD RUN", "ACTIVANDO HUMEDAD"), "confirm": "ack", "writes_reefer": True, "reefer": "TW 8=1, 4=Hum_SP"},
    "HUMEDAD_STOP": {"mode": "operacion", "label": "Detener humidificación", "does": "Corta el agua y deja el aire la ventana.", "ack": ("HUMEDAD STOP", "DESACTIVANDO HUMEDAD"), "confirm": "ack", "writes_reefer": True, "reefer": "TW 8=0"},
    "RUN_PLANT": {"mode": "operacion", "label": "Encender el reefer", "does": "Enciende el reefer y detiene el ripener. Si la maduración debe seguir, enviar después RIPENER_RUN.", "ack": ("RUN PLANT", "ENCENDIENDO PLANTA"), "confirm": "ack", "writes_reefer": True, "reefer": "TW 30=1"},
    "STOP_PLANT": {"mode": "operacion", "label": "Apagar el reefer", "does": "Apaga el reefer, el ripener y la humidificación.", "ack": ("STOP PLANT", "PARANDO PLANTA"), "confirm": "ack", "writes_reefer": True, "reefer": "TW 30=9999"},
    "VENTILACION": {"mode": "operacion", "label": "Modo ventilación", "does": "Pone AFAM con renovación de 220 cmh y detiene el ripener.", "ack": ("VENTILACION OK", "MODO VENTILACION"), "confirm": "ack", "writes_reefer": True, "reefer": "TW 9=1, 5=220"},
}

TW_INDEXES: list[dict[str, Any]] = [
    {"idx": 0, "name": "Setpoint de temperatura", "div": 100, "unit": "°C", "pget": "t_setpoint"},
    {"idx": 1, "name": "Fin de descongelamiento", "div": 100, "unit": "°C"},
    {"idx": 2, "name": "Setpoint de O2", "div": 100, "unit": "%"},
    {"idx": 3, "name": "Setpoint de CO2", "div": 100, "unit": "%", "pget": "co2_sp", "needs": "TW(9,2,1) antes"},
    {"idx": 4, "name": "Setpoint de humedad", "div": 100, "unit": "%", "pget": "p_humedad_sp"},
    {"idx": 5, "name": "Renovación de aire", "div": 1, "unit": "cmh"},
    {"idx": 6, "name": "Intervalo de descongelamiento", "div": 1, "unit": "s"},
    {"idx": 8, "name": "Modo humedad", "div": 1, "unit": "0=OFF, 1=ON", "pget": "s_humedad", "choices": [{"value": 0, "label": "OFF"}, {"value": 1, "label": "ON"}]},
    {"idx": 9, "name": "Modo renovación de aire", "div": 1, "unit": "0=NONE, 1=AFAM, 2=AFAM+", "choices": [{"value": 0, "label": "NONE"}, {"value": 1, "label": "AFAM"}, {"value": 2, "label": "AFAM+"}]},
    {"idx": 10, "name": "Modo de control", "div": 1, "unit": ""},
    {"idx": 11, "name": "Retardo de renovación de aire", "div": 1, "unit": "s"},
    {"idx": 23, "name": "Condensador enfriado por agua", "div": 1, "unit": "0=OFF, 1=ON", "choices": [{"value": 0, "label": "OFF"}, {"value": 1, "label": "ON"}]},
    {"idx": 26, "name": "Reconocer alarma", "div": 1, "unit": "nº"},
    {"idx": 29, "name": "Encender / apagar", "div": 1, "unit": "0=OFF, 1=ON", "pget": "tk_state", "choices": [{"value": 0, "label": "OFF"}, {"value": 1, "label": "ON"}]},
    {"idx": 30, "name": "Pausa / detener maquinaria", "div": 1, "unit": "s"},
    {"idx": 35, "name": "Setpoint de humedad rhCtrl", "div": 100, "unit": "%", "pget": "p_humedad_sp"},
]


def tw_index_rows(pget: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    state = pget or {}
    rows = []
    for item in TW_INDEXES:
        row = dict(item)
        key = item.get("pget")
        row["current"] = state.get(key) if key else None
        rows.append(row)
    return rows

MODES: list[dict[str, Any]] = [
    {
        "id": "identificacion",
        "label": "Identificación y consulta",
        "format": "<DIR>_GET_DATA  ·  <DIR>_GET_MP5000  ·  <DIR>_SET_DIR>NOMBRE*",
        "how": "GET_DATA pide el PGet. GET_MP5000 lee el reefer. SET_DIR cambia el nombre y lo guarda en EEPROM.",
    },
    {
        "id": "etileno",
        "label": "Etileno · SET_PPM_…",
        "format": "<DIR>_SET_PPM_…>entero*",
        "how": "El valor va entre > y *, solo enteros. No hay respuesta: se confirma en el siguiente PGet. Un SET por mensaje.",
    },
    {
        "id": "humedad",
        "label": "Humedad · SET_HUM_…",
        "format": "<DIR>_SET_HUM_…>entero*",
        "how": "Misma forma que el etileno. SET_HUM_SP solo cambia el setpoint del madurador.",
    },
    {
        "id": "operacion",
        "label": "Operación",
        "format": "<DIR>_RIPENER_RUN  ·  HUMEDAD_…  ·  RUN_PLANT  ·  STOP_PLANT  ·  VENTILACION",
        "how": "Arrancan o detienen procesos. Los que escriben al reefer pausan el ciclo hasta PASOS REANUDADOS.",
    },
    {
        "id": "rele",
        "label": "Relé · RELE(n,t)",
        "format": "<DIR>_RELE(n,t)",
        "how": "Enciende el relé n (1 etileno, 2 aire, 3 agua) durante t segundos. t = 0 da un pulso corto.",
    },
    {
        "id": "reefer",
        "label": "Reefer · TW(índice,valor,divisor)",
        "format": "<DIR>_TW(i,v,d),TW(i,v,d),",
        "how": "Hasta 10 escrituras en un mensaje, cada una terminada en ), . Si hay temperatura, TW(0,…) va primero. El CO2 exige TW(9,2,1) antes.",
    },
    {
        "id": "trama_write",
        "label": "Reefer · Trama_Write",
        "format": "<DIR>_Trama_Write(índice,valor,divisor)",
        "how": "Escribe un solo parámetro al reefer de inmediato. Responde Comando_Aceptado. No aplica las reglas de TW.",
    },
]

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


def norm_imei(value: str | None) -> str:
    """MAC de 12 hex, con o sin separadores, queda en minúsculas. El resto se deja igual."""
    raw = str(value or "").strip()
    blob = re.sub(r"[^0-9a-fA-F]", "", raw)
    compact = re.sub(r"[:\-\s]", "", raw)
    if len(blob) == 12 and blob.lower().startswith("d4") and compact.lower() == blob.lower():
        return blob.lower()
    return raw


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


def _set_row(cmd: str, spec: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    key = next(k for i, k, _n, _u in PGET_FIELDS if i == spec["pget"])
    return {
        "cmd": cmd,
        "mode": spec["mode"],
        "label": spec["label"],
        "does": spec["does"],
        "unit": spec["unit"],
        "min": spec["min"],
        "max": spec["max"],
        "default": spec.get("default"),
        "pget": spec["pget"],
        "current": state.get(key),
        "example": f"MAD001_{cmd}>{spec.get('default', spec['min'])}*",
        "api": {"cmd": cmd, "value": spec.get("default", spec["min"])},
    }


def _op_row(cmd: str, spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "cmd": cmd,
        "mode": spec["mode"],
        "label": spec["label"],
        "does": spec["does"],
        "writes_reefer": bool(spec.get("writes_reefer")),
        "reefer": spec.get("reefer"),
        "ack": list(spec["ack"]),
        "example": f"MAD001_{cmd}",
        "api": {"cmd": cmd},
    }


def operating_mode(pget: dict[str, Any] | None = None) -> dict[str, Any]:
    state = pget or {}
    ripener = state.get("ppm_enable")
    humedad = state.get("hum_enable")
    planta = state.get("tk_state")
    return {
        "ripener": None if ripener is None else bool(int(float(ripener))),
        "humedad": None if humedad is None else bool(int(float(humedad))),
        "reefer": None if planta is None else bool(int(float(planta))),
        "ppm_enable": ripener,
        "hum_enable": humedad,
        "tk_state": planta,
        "s_humedad": state.get("s_humedad"),
        "rele1": state.get("rele1"),
        "rele2": state.get("rele2"),
        "rele3": state.get("rele3"),
    }


def catalog(pget: dict[str, Any] | None = None) -> dict[str, Any]:
    state = pget or {}
    sets = [_set_row(cmd, spec, state) for cmd, spec in SET_SPECS.items()]
    ops = [_op_row(cmd, spec) for cmd, spec in OP_SPECS.items()]
    modes = []
    for mode in MODES:
        row = dict(mode)
        if mode["id"] in {"etileno", "humedad"}:
            row["commands"] = [item for item in sets if item["mode"] == mode["id"]]
        elif mode["id"] in {"identificacion", "operacion"}:
            row["commands"] = [item for item in ops if item["mode"] == mode["id"]]
            if mode["id"] == "identificacion":
                row["commands"].append({
                    "cmd": "SET_DIR",
                    "mode": "identificacion",
                    "label": "Cambiar nombre del equipo",
                    "does": "Cambia el nombre y lo guarda en EEPROM. Máximo 29 caracteres: letras, números, _ o -.",
                    "example": "MAD001_SET_DIR>MAD002*",
                    "api": {"cmd": "SET_DIR", "value": "MAD002"},
                })
        elif mode["id"] == "rele":
            row["commands"] = [{
                "cmd": "RELE",
                "mode": "rele",
                "label": "Relé temporizado",
                "does": "Enciende el relé n durante t segundos. Relé 1 etileno, 2 aire, 3 agua.",
                "example": "MAD001_RELE(1,3)",
                "api": {"cmd": "RELE", "n": 1, "t": 3},
            }]
        elif mode["id"] == "reefer":
            row["commands"] = [{
                "cmd": "TW",
                "mode": "reefer",
                "label": "Lote de escrituras al reefer",
                "does": "Envía hasta 10 cambios al reefer, uno cada 2 s. El equipo pausa el ciclo mientras escribe.",
                "example": "MAD001_TW(0,18,100),TW(9,2,1),TW(3,5,100),TW(8,1,1),TW(4,90,100),",
                "api": {
                    "cmd": "TW",
                    "writes": [
                        {"idx": 0, "value": 18, "div": 100},
                        {"idx": 9, "value": 2, "div": 1},
                        {"idx": 3, "value": 5, "div": 100},
                        {"idx": 8, "value": 1, "div": 1},
                        {"idx": 4, "value": 90, "div": 100},
                    ],
                },
            }]
        elif mode["id"] == "trama_write":
            row["commands"] = [{
                "cmd": "Trama_Write",
                "mode": "trama_write",
                "label": "Un parámetro al reefer",
                "does": "Escribe un parámetro al reefer de inmediato y responde Comando_Aceptado.",
                "example": "MAD001_Trama_Write(0,8,100)",
                "api": {"cmd": "Trama_Write", "writes": [{"idx": 0, "value": 8, "div": 100}]},
            }]
        modes.append(row)
    return {
        "format": "<DIR_DEVICE>_<COMANDO>",
        "window": "Server_Get",
        "window_s": WINDOW_S,
        "gap_s": GAP_S,
        "modes": modes,
        "set": sets,
        "ops": ops,
        "rele": {
            "cmd": "RELE",
            "n": [1, 2, 3],
            "t": "0..65535",
            "does": "Relé 1 etileno, 2 aire del humidificador, 3 agua. RELE(3,t) abre solo el agua.",
        },
        "tw": {
            "cmd": "TW",
            "max": 10,
            "temp_first": True,
            "co2_needs_afam": True,
            "indexes": tw_index_rows(state),
            "example": "MAD001_TW(0,18,100),TW(9,2,1),TW(3,5,100),TW(8,1,1),TW(4,90,100),",
        },
        "trama_write": {"cmd": "Trama_Write", "example": "MAD001_Trama_Write(0,8,100)"},
        "set_dir": {"cmd": "SET_DIR", "example": "MAD001_SET_DIR>MAD002*"},
        "blocked": sorted(BLOCKED),
        "pget": state,
        "fields": pget_rows(state),
        "operating": operating_mode(state),
        "arrival": {
            "method": "POST",
            "path": "/api/madurador/command",
            "example": {
                "imei": "d4ad20dfdb0c",
                "cmd": "RELE",
                "n": 1,
                "t": 10,
            },
            "wire": "ASEPTIC002_RELE(1,10)",
            "does": "Con solo el IMEI, la API completa dir y addr detectados. Tras el Server_Get sale ASEPTIC002_RELE(1,10) y el relé 1 queda 10 s.",
        },
    }
