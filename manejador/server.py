#!/usr/bin/env python3
"""Manejador de proyecto_general.

docker compose up levanta solo Mongo y esta pantalla.
Cada TCP se copia, se comprueba y se activa aparte.
Un TCP nuevo usa el código genérico de USA 9921.
Escucha en 19690, publicado solo en 127.0.0.1.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROYECTO = Path(os.environ.get("PROYECTO", "/proyecto"))
MONGO_NUEVO = os.environ.get("MONGO_NUEVO", "proyecto_general-mongo-1")
HOST = "0.0.0.0"
PORT = 19690
GENERADOS = PROYECTO / "generados"
PLANTILLA = PROYECTO / "perfiles" / "usa_9921"

PUERTOS = [
    {"slug": "pollo", "tcp": 9910, "serial": 8089, "backend": 9081, "bridge": 8081, "ztrack": 8444, "db": "test_4g", "viejo": "test_4g-mongo-1"},
    {"slug": "saasa", "tcp": 9911, "serial": 8090, "backend": 9082, "bridge": 8082, "ztrack": 8445, "db": "test_4g_9911", "viejo": "test_4g_saasa-mongo-1"},
    {"slug": "carne", "tcp": 9912, "serial": 8091, "backend": 9083, "bridge": 8083, "ztrack": 8446, "db": "test_4g_9912", "viejo": "test_4g_carne-mongo-1"},
    {"slug": "usa", "tcp": 9913, "serial": 19601, "backend": 19701, "bridge": 19801, "ztrack": 8447, "db": "test_4g_9913", "viejo": "test_4g_usa-mongo-1"},
    {"slug": "starcool", "tcp": 9914, "serial": 8093, "backend": 9085, "bridge": 8085, "ztrack": 8448, "db": "test_4g_9914", "viejo": "test_4g_starcool-mongo-1"},
    {"slug": "tk", "tcp": 9915, "serial": 8094, "backend": 9086, "bridge": 8086, "ztrack": 8449, "db": "test_4g_9915", "viejo": "test_4g_tk-mongo-1"},
    {"slug": "gasificado", "tcp": 9916, "serial": 19600, "backend": 19700, "bridge": 19800, "ztrack": 8450, "db": "test_4g_9916", "viejo": "test_4g_gasificado-mongo-1"},
    {"slug": "madurador_miami_30_10_2026", "tcp": 9918, "serial": 19602, "backend": 19702, "bridge": 19802, "ztrack": 8451, "db": "test_4g_9917", "viejo": "test_4g_madurador_miami-mongo-1"},
    {"slug": "usa_9921", "tcp": 9921, "serial": 8100, "backend": 9092, "bridge": 8092, "ztrack": 8455, "db": "test_4g_9921", "viejo": "test_4g_usa_9921-mongo-1"},
]
POR_TCP = {row["tcp"]: row for row in PUERTOS}
LOCK = threading.Lock()
USUARIOS_LOCK = threading.Lock()
SESION_S = 12 * 3600
SUPER_INICIAL = "superadmin"
CLAVE_INICIAL = "superadmin2026"


def data_dir() -> Path:
    path = PROYECTO / "manejador" / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def secreto() -> bytes:
    path = data_dir() / "secreto"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip().encode()


def hash_clave(clave: str, sal: str | None = None) -> str:
    sal = sal or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", clave.encode(), sal.encode(), 200_000).hex()
    return f"{sal}${digest}"


def clave_ok(clave: str, guardada: str) -> bool:
    sal, _sep, _digest = guardada.partition("$")
    if not sal or not _sep:
        return False
    return hmac.compare_digest(hash_clave(clave, sal), guardada)


def cargar_usuarios() -> list[dict]:
    path = data_dir() / "usuarios.json"
    if not path.exists():
        return []
    return json.loads(path.read_text())


def guardar_usuarios(rows: list[dict]) -> None:
    path = data_dir() / "usuarios.json"
    path.write_text(json.dumps(rows, indent=2))


def asegurar_superadmin() -> None:
    with USUARIOS_LOCK:
        rows = cargar_usuarios()
        if any(row.get("usuario") == SUPER_INICIAL for row in rows):
            return
        rows.append({
            "usuario": SUPER_INICIAL,
            "rol": "superadmin",
            "clave": hash_clave(CLAVE_INICIAL),
            "activo": True,
        })
        guardar_usuarios(rows)


def usuario_de(nombre: str) -> dict | None:
    for row in cargar_usuarios():
        if row.get("usuario") == nombre:
            return row
    return None


def firmar(usuario: str, rol: str) -> str:
    exp = int(time.time()) + SESION_S
    msg = f"{usuario}|{rol}|{exp}"
    sig = hmac.new(secreto(), msg.encode(), hashlib.sha256).hexdigest()
    return f"{msg}|{sig}"


def leer_sesion(header: str | None) -> dict | None:
    if not header:
        return None
    token = ""
    for part in header.split(";"):
        name, _, value = part.strip().partition("=")
        if name == "sesion":
            token = value
            break
    bits = token.split("|")
    if len(bits) != 4:
        return None
    usuario, rol, exp, sig = bits
    msg = f"{usuario}|{rol}|{exp}"
    good = hmac.new(secreto(), msg.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good):
        return None
    try:
        if int(exp) < time.time():
            return None
    except ValueError:
        return None
    row = usuario_de(usuario)
    if not row or not row.get("activo") or row.get("rol") != rol:
        return None
    return {"usuario": usuario, "rol": rol}


def nombre_valido(nombre: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9_]{3,32}", nombre or ""))


def guardar_usuario(body: dict) -> dict:
    nombre = str(body.get("usuario") or "").strip()
    clave = str(body.get("clave") or "")
    rol = str(body.get("rol") or "admin")
    if not nombre_valido(nombre):
        raise RuntimeError("el usuario usa minúsculas, números o _, de 3 a 32")
    if len(clave) < 8:
        raise RuntimeError("la clave tiene al menos 8 caracteres")
    if rol not in {"admin", "superadmin"}:
        raise RuntimeError("rol no válido")
    with USUARIOS_LOCK:
        rows = cargar_usuarios()
        for row in rows:
            if row["usuario"] == nombre:
                row["clave"] = hash_clave(clave)
                row["rol"] = rol
                row["activo"] = True
                guardar_usuarios(rows)
                return {"ok": True, "usuario": nombre, "rol": rol}
        rows.append({"usuario": nombre, "rol": rol, "clave": hash_clave(clave), "activo": True})
        guardar_usuarios(rows)
    return {"ok": True, "usuario": nombre, "rol": rol}


def alternar_usuario(nombre: str) -> dict:
    if nombre == SUPER_INICIAL:
        raise RuntimeError("el superadmin inicial se queda")
    with USUARIOS_LOCK:
        rows = cargar_usuarios()
        found = None
        for row in rows:
            if row["usuario"] == nombre:
                found = row
                break
        if not found:
            raise RuntimeError("no existe")
        activos = [row for row in rows if row.get("rol") == "superadmin" and row.get("activo") and row["usuario"] != nombre]
        if found.get("rol") == "superadmin" and found.get("activo") and not activos:
            raise RuntimeError("tiene que quedar un superadmin")
        found["activo"] = not bool(found.get("activo"))
        guardar_usuarios(rows)
        return {"ok": True, "usuario": nombre, "activo": found["activo"]}


def run(args: list[str], timeout: int = 900) -> tuple[int, str, str]:
    proc = subprocess.run(
        args,
        cwd=str(PROYECTO),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout, proc.stderr


def containers() -> str:
    code, out, err = run(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Status}}\t{{.Ports}}"])
    if code != 0:
        raise RuntimeError(err.strip() or "docker ps falló")
    return out


def running_names() -> set[str]:
    names = set()
    for line in containers().splitlines():
        name, status, _ports = (line.split("\t") + ["", ""])[:3]
        if status.startswith("Up"):
            names.add(name)
    return names


def parse_ps(text: str) -> list[tuple[str, str, str]]:
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        name, status, ports = (line.split("\t") + ["", ""])[:3]
        rows.append((name, status, ports))
    return rows


def dueno_de(rows: list[tuple[str, str, str]], port: int) -> str | None:
    needle = f":{port}->"
    for name, status, ports in rows:
        if status.startswith("Up") and needle in ports:
            return name
    return None


def es_servicio(name: str | None, kind: str, tcp: int) -> bool:
    if not name:
        return False
    base = f"proyecto_general-{kind}_{tcp}"
    return name == base or name.startswith(base + "-")


def servicio_en(rows: list[tuple[str, str, str]], kind: str, tcp: int) -> str | None:
    for name, status, _ports in rows:
        if status.startswith("Up") and es_servicio(name, kind, tcp):
            return name
    return None


def port_owner(tcp: int) -> str | None:
    return dueno_de(parse_ps(containers()), tcp)


def counts(container: str, db: str) -> dict:
    if not re.fullmatch(r"test_4g(_[0-9]+)?", db):
        raise ValueError("base no válida")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", container):
        raise ValueError("contenedor no válido")
    script = f"""
const d = db.getSiblingDB("{db}");
const cols = ["messages","sessions","devices","saasa_envios","starcool_envios","client_users","tk_intervals","connect_tx"];
const out = {{}};
cols.forEach(c => {{ out[c] = d.getCollection(c).countDocuments(); }});
const last = d.messages.find({{}}, {{ts:1}}).sort({{ts:-1}}).limit(1).toArray()[0];
out.last = last ? last.ts : null;
print(JSON.stringify(out));
"""
    code, out, err = run(["docker", "exec", container, "mongosh", "--quiet", "--eval", script])
    if code != 0:
        raise RuntimeError(err.strip() or out.strip() or "mongosh falló")
    line = [ln for ln in out.splitlines() if ln.startswith("{")]
    if not line:
        raise RuntimeError(out.strip() or err.strip() or "sin conteo")
    return json.loads(line[-1])


def registro() -> list[dict]:
    path = GENERADOS / "registro.json"
    if not path.exists():
        return []
    return json.loads(path.read_text())


def guardar_registro(rows: list[dict]) -> None:
    GENERADOS.mkdir(parents=True, exist_ok=True)
    (GENERADOS / "registro.json").write_text(json.dumps(rows, indent=2))


def fila(tcp: int) -> dict:
    if tcp in POR_TCP:
        return POR_TCP[tcp]
    for row in registro():
        if row["tcp"] == tcp:
            return row
    raise KeyError(tcp)


def estado() -> dict:
    ps = parse_ps(containers())
    vivos = {name for name, status, _ports in ps if status.startswith("Up")}
    rows = []
    for row in PUERTOS + registro():
        tcp = row["tcp"]
        owner = dueno_de(ps, tcp)
        bridge = servicio_en(ps, "bridge", tcp)
        servicios = {
            kind: servicio_en(ps, kind, tcp)
            for kind in ("backend", "bridge", "serial", "ztrack")
        }
        if bridge or es_servicio(owner, "bridge", tcp):
            fase = "activo en este proyecto"
        elif owner:
            fase = "puerto ocupado por el stack viejo"
        else:
            fase = "apagado"
        rows.append({
            **row,
            "fase": fase,
            "ocupado_por": owner,
            "servicios": servicios,
            "nuestro": fase == "activo en este proyecto",
        })
    return {"mongo_nuevo": MONGO_NUEVO in vivos, "puertos": rows}


def _mongosh_json(container: str, script: str, timeout: int = 180) -> dict:
    code, out, err = run(
        ["docker", "exec", container, "mongosh", "--quiet", "--eval", script],
        timeout=timeout,
    )
    if code != 0:
        raise RuntimeError(err.strip() or out.strip() or "mongosh falló")
    line = [ln for ln in out.splitlines() if ln.startswith("{")]
    if not line:
        raise RuntimeError(out.strip() or err.strip() or "sin respuesta de mongosh")
    return json.loads(line[-1])


def medida(container: str, db: str) -> dict:
    """Tamaño y documentos de cada colección, antes de copiar."""
    if not re.fullmatch(r"test_4g(_[0-9]+)?", db):
        raise ValueError("base no válida")
    script = f"""
const d = db.getSiblingDB({json.dumps(db)});
const cols = d.getCollectionNames().filter(n => !n.startsWith("system."));
const out = [];
let documentos = 0, bytes = 0;
cols.forEach(n => {{
  let count = 0, size = 0;
  try {{
    const s = d.getCollection(n).stats();
    count = s.count || 0;
    size = s.size || 0;
  }} catch (e) {{}}
  documentos += count;
  bytes += size;
  out.push({{nombre: n, documentos: count, bytes: size, copiados: 0, estado: "pendiente"}});
}});
print(JSON.stringify({{colecciones: out, documentos: documentos, bytes: bytes}}));
"""
    data = _mongosh_json(container, script)
    data["colecciones"] = [
        col for col in data.get("colecciones", [])
        if re.fullmatch(r"[A-Za-z0-9_-]+", str(col.get("nombre") or ""))
    ]
    data["documentos"] = sum(col["documentos"] for col in data["colecciones"])
    data["bytes"] = sum(col["bytes"] for col in data["colecciones"])
    return data


def counts_rapido(container: str, db: str, nombres: list[str]) -> dict[str, int]:
    limpios = [n for n in nombres if re.fullmatch(r"[A-Za-z0-9_-]+", n)]
    if not limpios:
        return {}
    script = f"""
const d = db.getSiblingDB({json.dumps(db)});
const cols = {json.dumps(limpios)};
const out = {{}};
cols.forEach(c => {{
  try {{ out[c] = d.getCollection(c).estimatedDocumentCount(); }}
  catch (e) {{ out[c] = 0; }}
}});
print(JSON.stringify(out));
"""
    try:
        data = _mongosh_json(container, script, timeout=60)
    except Exception:
        return {}
    return {name: int(data.get(name) or 0) for name in limpios}


def _bytes_en(container: str, path: str) -> int:
    code, out, _err = run(["docker", "exec", container, "stat", "-c", "%s", path], timeout=20)
    if code != 0:
        return 0
    try:
        return int(out.strip())
    except ValueError:
        return 0


def _poner(job: dict | None, **kwargs) -> None:
    if job is None:
        return
    with JOBS_LOCK:
        job.update(kwargs)


def _avance(med: dict, *, copiados: int = 0, bytes_hechos: int = 0, porcentaje: int = 0, fase: str = "") -> dict:
    total = int(med.get("documentos") or 0)
    hechos = min(copiados, total) if total else copiados
    cols = []
    for col in med.get("colecciones") or []:
        cols.append({
            "nombre": col["nombre"],
            "documentos": col["documentos"],
            "bytes": col["bytes"],
            "copiados": col.get("copiados") or 0,
            "estado": col.get("estado") or "pendiente",
        })
    return {
        "fase": fase,
        "documentos": total,
        "bytes": int(med.get("bytes") or 0),
        "copiados": hechos,
        "bytes_hechos": bytes_hechos,
        "faltan": max(0, total - hechos),
        "porcentaje": max(0, min(100, int(porcentaje))),
        "colecciones": cols,
    }


def _esperar_proceso(proc: subprocess.Popen, pulso) -> int:
    while proc.poll() is None:
        pulso()
        time.sleep(2)
    return proc.returncode or 0


def copiar(tcp: int, job: dict | None = None) -> dict:
    row = fila(tcp)
    viejo = row.get("viejo")
    if not viejo:
        raise RuntimeError("este TCP no tiene Mongo vieja: se crea vacío")
    vivos = running_names()
    if viejo not in vivos:
        raise RuntimeError(f"no está arriba {viejo}")
    if MONGO_NUEVO not in vivos:
        raise RuntimeError("la Mongo nueva no está arriba")
    antes = counts(MONGO_NUEVO, row["db"])
    if antes.get("messages"):
        raise RuntimeError(
            f"la base {row['db']} ya tiene {antes['messages']} tramas; no se pisa"
        )
    _poner(job, fase="midiendo", avance=_avance({}, fase="midiendo"))
    med = medida(viejo, row["db"])
    nombres = [col["nombre"] for col in med["colecciones"]]
    _poner(job, fase="medido", avance=_avance(med, fase="medido"))
    archive = f"/tmp/{row['db']}.archive"
    err_path = Path("/tmp") / f"{row['db']}.dump.err"
    with err_path.open("w") as err_file:
        proc = subprocess.Popen(
            ["docker", "exec", viejo, "mongodump", "--db", row["db"], "--archive=" + archive],
            cwd=str(PROYECTO),
            stdout=subprocess.DEVNULL,
            stderr=err_file,
        )

        def pulso_dump() -> None:
            got = _bytes_en(viejo, archive)
            total = med["bytes"] or 1
            pct = 5 + int(55 * min(got, total) / total)
            _poner(job, fase="volcando", avance=_avance(med, bytes_hechos=got, porcentaje=min(60, pct), fase="volcando"))

        code = _esperar_proceso(proc, pulso_dump)
    if code != 0:
        detalle = err_path.read_text()[-500:] if err_path.exists() else ""
        raise RuntimeError(detalle.strip() or "mongodump falló")
    volcado = _bytes_en(viejo, archive)
    _poner(job, fase="pasando el archivo", avance=_avance(med, bytes_hechos=volcado, porcentaje=65, fase="pasando el archivo"))
    local = Path("/tmp") / f"{row['db']}.archive"
    code, _out, err = run(["docker", "cp", f"{viejo}:{archive}", str(local)], timeout=1800)
    if code != 0:
        raise RuntimeError(err.strip() or "docker cp origen falló")
    code, _out, err = run(["docker", "cp", str(local), f"{MONGO_NUEVO}:{archive}"], timeout=1800)
    if code != 0:
        raise RuntimeError(err.strip() or "docker cp destino falló")
    err_restore = Path("/tmp") / f"{row['db']}.restore.err"
    with err_restore.open("w") as err_file:
        proc = subprocess.Popen(
            ["docker", "exec", MONGO_NUEVO, "mongorestore", "--archive=" + archive],
            cwd=str(PROYECTO),
            stdout=subprocess.DEVNULL,
            stderr=err_file,
        )

        def pulso_restore() -> None:
            ahora = counts_rapido(MONGO_NUEVO, row["db"], nombres)
            copiados = 0
            for col in med["colecciones"]:
                hecho = min(int(ahora.get(col["nombre"]) or 0), int(col["documentos"]))
                col["copiados"] = hecho
                col["estado"] = "lista" if col["documentos"] and hecho >= col["documentos"] else "restaurando"
                copiados += hecho
            total = med["documentos"] or 1
            pct = 70 + int(29 * min(copiados, total) / total)
            _poner(
                job,
                fase="restaurando",
                avance=_avance(med, copiados=copiados, bytes_hechos=volcado, porcentaje=min(99, pct), fase="restaurando"),
            )

        code = _esperar_proceso(proc, pulso_restore)
    if code != 0:
        detalle = err_restore.read_text()[-500:] if err_restore.exists() else ""
        raise RuntimeError(detalle.strip() or "mongorestore falló")
    for col in med["colecciones"]:
        col["copiados"] = col["documentos"]
        col["estado"] = "lista"
    _poner(job, fase="comprobando", avance=_avance(med, copiados=med["documentos"], bytes_hechos=volcado, porcentaje=100, fase="comprobando"))
    return comparar(tcp)


def env_del_contenedor(name: str, clave: str) -> str | None:
    code, out, _err = run(
        ["docker", "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", name],
        timeout=30,
    )
    if code != 0:
        return None
    prefix = clave + "="
    for line in out.splitlines():
        if line.startswith(prefix):
            return line[len(prefix):]
    return None


def salud_backend(row: dict) -> dict:
    url = f"http://backend_{row['tcp']}:{row['backend']}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=4) as resp:
            data = json.loads(resp.read().decode())
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return data


def comparar(tcp: int) -> dict:
    row = fila(tcp)
    ps = parse_ps(containers())
    vivos = {name for name, status, _ports in ps if status.startswith("Up")}
    nuevo = counts(MONGO_NUEVO, row["db"]) if MONGO_NUEVO in vivos else None
    viejo = None
    error_viejo = None
    if row.get("viejo") and row["viejo"] in vivos:
        try:
            viejo = counts(row["viejo"], row["db"])
        except Exception as exc:
            error_viejo = str(exc)
    igual = None
    if viejo is not None and nuevo is not None:
        igual = viejo.get("messages") == nuevo.get("messages")
    puertos = {
        "tcp": dueno_de(ps, row["tcp"]),
        "serial": dueno_de(ps, row["serial"]),
        "backend": dueno_de(ps, row["backend"]),
        "bridge": dueno_de(ps, row["bridge"]),
        "ztrack": dueno_de(ps, row["ztrack"]),
    }
    servicios = {
        kind: servicio_en(ps, kind, tcp)
        for kind in ("backend", "bridge", "serial", "ztrack")
    }
    salud = salud_backend(row) if servicios.get("backend") else {"ok": False, "error": "backend apagado"}
    db_env = env_del_contenedor(servicios["backend"], "MONGO_DB") if servicios.get("backend") else None
    db_health = salud.get("db")
    # Pollo responde /api/health sin el campo db. La base se confirma por MONGO_DB del contenedor.
    if salud.get("ok") and db_health == row["db"]:
        base_ok = True
    elif salud.get("ok") and not db_health and db_env in (None, row["db"]):
        base_ok = db_env == row["db"]
    else:
        base_ok = False
    ajenos = [
        f"{clave} lo publica {nombre}"
        for clave, nombre in puertos.items()
        if nombre and not nombre.startswith("proyecto_general-")
    ]
    if not puertos["tcp"]:
        veredicto = "apagado: nadie publica este TCP"
    elif ajenos:
        veredicto = "sigue el stack viejo: " + "; ".join(ajenos)
    elif base_ok:
        veredicto = (
            f"funcionando en este proyecto, base {db_health or db_env or row['db']}, "
            f"{salud.get('messages')} tramas, {salud.get('active_sessions')} sesiones"
        )
    elif servicios.get("bridge"):
        if salud.get("error"):
            motivo = salud["error"]
        elif db_health and db_health != row["db"]:
            motivo = f"el health dice {db_health}"
        elif db_env and db_env != row["db"]:
            motivo = f"el contenedor usa {db_env}"
        else:
            motivo = "sin el nombre de la base"
        veredicto = f"el TCP lo tiene {servicios['bridge']}, pero el backend no confirmó la base ({motivo})"
    else:
        veredicto = f"el TCP lo publica {puertos['tcp']}"
    return {
        "tcp": tcp,
        "db": row["db"],
        "viejo": viejo,
        "nuevo": nuevo,
        "igual": igual,
        "error_viejo": error_viejo,
        "puertos": puertos,
        "servicios": servicios,
        "salud": salud,
        "db_env": db_env,
        "veredicto": veredicto,
    }


def compose_args(row: dict) -> list[str]:
    args = ["docker", "compose", "-f", str(PROYECTO / "docker-compose.yml")]
    extra = row.get("compose")
    if extra:
        args += ["-f", str(PROYECTO / extra)]
    args += ["--profile", str(row["tcp"])]
    return args


SERVICIOS = ("backend", "bridge", "serial", "ztrack")


def servicios_compose(tcp: int) -> list[str]:
    return [f"{kind}_{tcp}" for kind in SERVICIOS]


def activar(tcp: int) -> dict:
    row = fila(tcp)
    ps = parse_ps(containers())
    owner = dueno_de(ps, row["tcp"])
    if owner and not es_servicio(owner, "bridge", tcp):
        raise RuntimeError(
            f"el TCP {tcp} lo tiene {owner}. Apaga solo ese Compose viejo y vuelve a activar."
        )
    for key in SERVICIOS:
        other = dueno_de(ps, row[key])
        if other and not es_servicio(other, key, tcp):
            raise RuntimeError(f"el puerto {row[key]} lo tiene {other}")
    code, out, err = run(
        compose_args(row) + ["up", "-d", "--build", *servicios_compose(tcp)],
        timeout=1800,
    )
    if code != 0:
        raise RuntimeError((err or out).strip() or "compose up falló")
    return {"ok": True, "tcp": tcp, "accion": "activar"}


def desactivar(tcp: int) -> dict:
    """Apaga solo los cuatro servicios de este TCP en proyecto_general."""
    row = fila(tcp)
    ps = parse_ps(containers())
    nuestros = [servicio_en(ps, kind, tcp) for kind in SERVICIOS]
    if not any(nuestros):
        raise RuntimeError("este TCP no está activo en este proyecto")
    code, out, err = run(
        compose_args(row) + ["stop", *servicios_compose(tcp)],
        timeout=180,
    )
    if code != 0:
        raise RuntimeError((err or out).strip() or "compose stop falló")
    return {"ok": True, "tcp": tcp, "accion": "desactivar", "contenedores": [n for n in nuestros if n]}


HIST_LOCK = threading.Lock()
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def anotar(usuario: str, accion: str, tcp: int | None, ok: bool, detalle: str) -> None:
    path = data_dir() / "historial.json"
    with HIST_LOCK:
        rows = json.loads(path.read_text()) if path.exists() else []
        rows.append({
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "usuario": usuario,
            "accion": accion,
            "tcp": tcp,
            "ok": ok,
            "detalle": (detalle or "")[:400],
        })
        path.write_text(json.dumps(rows[-300:], indent=2))


def historial() -> dict:
    path = data_dir() / "historial.json"
    rows = json.loads(path.read_text()) if path.exists() else []
    return {"historial": list(reversed(rows[-40:]))}


def foto_job(job: dict) -> dict:
    with JOBS_LOCK:
        return json.loads(json.dumps(job, default=str))


def tarea_activa() -> dict | None:
    with JOBS_LOCK:
        for job in JOBS.values():
            if job.get("estado") == "corriendo":
                return json.loads(json.dumps(job, default=str))
    return None


def lanzar(usuario: str, accion: str, tcp: int, fn) -> dict:
    with JOBS_LOCK:
        for job in JOBS.values():
            if job.get("estado") == "corriendo":
                if job.get("accion") == accion and job.get("tcp") == tcp:
                    return json.loads(json.dumps(job, default=str))
                raise RuntimeError(
                    f"ya corre {job.get('accion')} TCP {job.get('tcp')}: {job.get('fase') or 'en curso'}"
                )
        job_id = secrets.token_hex(8)
        job = {
            "id": job_id,
            "accion": accion,
            "tcp": tcp,
            "usuario": usuario,
            "estado": "corriendo",
            "fase": "en cola",
            "avance": _avance({}, fase="en cola"),
            "ts": time.strftime("%H:%M:%S"),
        }
        JOBS[job_id] = job
        if len(JOBS) > 30:
            for key in list(JOBS)[:-30]:
                JOBS.pop(key, None)

    def work() -> None:
        with LOCK:
            try:
                result = fn(job)
                _poner(job, estado="listo", fase="listo", resultado=result)
                anotar(usuario, accion, tcp, True, json.dumps(result, default=str)[:400])
            except Exception as exc:
                _poner(job, estado="error", fase="error", error=str(exc))
                anotar(usuario, accion, tcp, False, str(exc))

    threading.Thread(target=work, daemon=True).start()
    return foto_job(job)


def usados() -> dict[str, set[int]]:
    rows = PUERTOS + registro()
    return {
        "tcp": {r["tcp"] for r in rows},
        "serial": {r["serial"] for r in rows},
        "backend": {r["backend"] for r in rows},
        "bridge": {r["bridge"] for r in rows},
        "ztrack": {r["ztrack"] for r in rows},
    }


def crear() -> dict:
    """Nuevo TCP genérico, el mismo código que USA 9921, con puertos libres."""
    take = usados()
    tcp = 9922
    while tcp in take["tcp"] or tcp in (8443, 27017):
        tcp += 1
    k = 3
    while (19600 + k) in take["serial"] or (19700 + k) in take["backend"] or (19800 + k) in take["bridge"]:
        k += 1
    serial, backend, bridge = 19600 + k, 19700 + k, 19800 + k
    ztrack = 8456
    while ztrack in take["ztrack"] or ztrack == 8443:
        ztrack += 1
    dest = GENERADOS / str(tcp)
    if dest.exists():
        raise RuntimeError(f"{dest} ya existe")
    for name in ("backend", "frontend", "tcp_bridge", "ztrack"):
        shutil.copytree(PLANTILLA / name, dest / name, ignore=shutil.ignore_patterns("__pycache__"))
    reemplazos = [
        ("test_4g_9921", f"test_4g_{tcp}"),
        ("backend_9921", f"backend_{tcp}"),
        ("bridge_9921", f"bridge_{tcp}"),
        ("9921", str(tcp)),
        ("9092", str(backend)),
        ("8455", str(ztrack)),
        ("8100", str(serial)),
        ("8092", str(bridge)),
    ]
    for path in dest.rglob("*"):
        if not path.is_file() or path.suffix.lower() in {".png", ".jpg", ".woff", ".woff2"}:
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        nuevo = text
        for old, new in reemplazos:
            nuevo = nuevo.replace(old, new)
        if nuevo != text:
            path.write_text(nuevo)
    yml_rel = f"generados/{tcp}.yml"
    (PROYECTO / yml_rel).write_text(
        f"""services:
  backend_{tcp}:
    profiles: ["{tcp}"]
    build: ./generados/{tcp}/backend
    environment:
      MONGO_URL: mongodb://mongo:27017
      MONGO_DB: test_4g_{tcp}
      BRIDGE_URL: http://bridge_{tcp}:{bridge}
    ports:
      - "{backend}:{backend}"
    depends_on: [mongo]
    networks: [interna]
    restart: unless-stopped
  bridge_{tcp}:
    profiles: ["{tcp}"]
    build: ./generados/{tcp}/tcp_bridge
    environment:
      TCP_PORT: "{tcp}"
      HTTP_PORT: "{bridge}"
      BACKEND_URL: http://backend_{tcp}:{backend}
      IDLE_TIMEOUT_S: "300"
      ORPHAN_SWEEP_S: "30"
      FORWARD_LEGACY: "0"
    ports:
      - "{tcp}:{tcp}"
      - "{bridge}:{bridge}"
    depends_on: [backend_{tcp}]
    networks: [interna]
    restart: unless-stopped
  serial_{tcp}:
    profiles: ["{tcp}"]
    build: ./generados/{tcp}/frontend
    ports:
      - "{serial}:{serial}"
    depends_on: [backend_{tcp}]
    networks: [interna]
    restart: unless-stopped
  ztrack_{tcp}:
    profiles: ["{tcp}"]
    build:
      context: ./generados/{tcp}/ztrack
      dockerfile: Dockerfile
      args:
        VITE_API_URL: ""
        VITE_SERIAL_URL: http://localhost:{serial}
    ports:
      - "{ztrack}:{ztrack}"
    depends_on: [backend_{tcp}]
    networks: [interna]
    restart: unless-stopped
"""
    )
    row = {
        "slug": f"generico_{tcp}",
        "tcp": tcp,
        "serial": serial,
        "backend": backend,
        "bridge": bridge,
        "ztrack": ztrack,
        "db": f"test_4g_{tcp}",
        "viejo": "",
        "compose": yml_rel,
    }
    rows = registro()
    rows.append(row)
    guardar_registro(rows)
    return row


PAGE = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <title>Manejador proyecto_general</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 1.5rem; color: #1a2332; background: #f4f7fa; }
    h1 { font-size: 1.35rem; margin: 0 0 0.3rem; }
    p { color: #5a6a7d; max-width: 46rem; }
    table { border-collapse: collapse; width: 100%; background: #fff; }
    th, td { border-bottom: 1px solid #c5d0dc; padding: 0.45rem 0.5rem; text-align: left; font-size: 0.88rem; }
    button { margin-right: 0.3rem; }
    .activo { color: #0d7a6f; font-weight: 650; }
    .ocupado { color: #c45c26; }
    .detalle { background: #eef4f8; font-size: 0.82rem; }
    .mono { font-family: ui-monospace, monospace; }
    #msg { min-height: 1.2rem; font-family: ui-monospace, monospace; font-size: 0.82rem; }
    #avance { max-width: 46rem; background: #fff; border: 1px solid #c5d0dc; padding: 0.6rem 0.8rem; margin: 0.4rem 0 0.8rem; }
    #avance[hidden] { display: none; }
    .barra { height: 12px; background: #d5dee8; border-radius: 6px; overflow: hidden; margin: 0.35rem 0; }
    .barra > div { height: 100%; width: 0; background: #0d7a6f; }
    form { display: flex; gap: 0.4rem; align-items: center; flex-wrap: wrap; margin: 0.6rem 0; }
    input, select { padding: 0.3rem 0.4rem; }
    #app[hidden], #login[hidden], #admins[hidden] { display: none; }
  </style>
</head>
<body>
  <h1>Manejador</h1>
  <section id="login">
    <p>Entra con un usuario del manejador.</p>
    <form id="loginForm">
      <input id="loginUser" autocomplete="username" placeholder="usuario" required />
      <input id="loginPass" type="password" autocomplete="current-password" placeholder="clave" required />
      <button type="submit">Entrar</button>
    </form>
    <p id="loginMsg"></p>
  </section>
  <section id="app" hidden>
  <p id="who"></p>
  <p>Cada TCP se copia, se comprueba y se enciende o se apaga desde aquí. Desactivar apaga solo los cuatro servicios de ese puerto en este proyecto.</p>
  <p id="msg"></p>
  <div id="avance" hidden>
    <div id="avanceTexto"></div>
    <div class="barra"><div id="avanceRelleno"></div></div>
    <div id="avanceCols" class="mono"></div>
  </div>
  <table>
    <thead>
      <tr><th>Perfil</th><th>TCP</th><th>Serial</th><th>Base</th><th>Estado</th><th>Quién publica el TCP</th><th></th></tr>
    </thead>
    <tbody id="rows"></tbody>
  </table>
  <p>
    <button id="nuevo" type="button">Crear TCP genérico (como 9921)</button>
    <button id="salir" type="button">Salir</button>
  </p>
  <h2>Historial</h2>
  <table>
    <thead><tr><th>Hora</th><th>Usuario</th><th>Acción</th><th>TCP</th><th>Resultado</th></tr></thead>
    <tbody id="hist"></tbody>
  </table>
  <section id="admins" hidden>
    <h2>Usuarios</h2>
    <p>El superadmin designa otros usuarios. Un admin opera los puertos y no administra cuentas.</p>
    <form id="userForm">
      <input id="newUser" placeholder="usuario" required />
      <input id="newPass" type="password" placeholder="clave" required />
      <select id="newRol"><option value="admin">admin</option><option value="superadmin">superadmin</option></select>
      <button type="submit">Guardar usuario</button>
    </form>
    <table><thead><tr><th>Usuario</th><th>Rol</th><th>Estado</th><th></th></tr></thead><tbody id="userRows"></tbody></table>
  </section>
  </section>
  <script>
    const msg = document.getElementById("msg");
    async function api(path, method) {
      msg.textContent = path + " …";
      const r = await fetch(path, { method: method || "GET" });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || r.statusText);
      return data;
    }
    let yo = null;
    let abierto = null;
    let ocupado = false;
    function esc(value) {
      return String(value == null ? "" : value).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    }
    function paintDetalle(res) {
      const prev = document.getElementById("det-" + res.tcp);
      if (prev) prev.remove();
      const host = document.getElementById("row-" + res.tcp);
      if (!host) return;
      const tr = document.createElement("tr");
      tr.id = "det-" + res.tcp;
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "detalle";
      const cols = ["messages", "sessions", "devices", "saasa_envios", "starcool_envios", "client_users", "tk_intervals", "connect_tx", "last"];
      const bien = (res.veredicto || "").startsWith("funcionando");
      let html = `<div class="${bien ? "activo" : "ocupado"}">${esc(res.veredicto)}</div>`;
      html += "<table><tr><th>Colección</th><th>Mongo vieja</th><th>Este proyecto</th></tr>";
      for (const col of cols) {
        const left = res.viejo ? res.viejo[col] : (res.error_viejo || "apagada");
        const right = res.nuevo ? res.nuevo[col] : "sin mongo";
        html += `<tr><td>${col}</td><td>${esc(left == null ? "—" : left)}</td><td>${esc(right == null ? "—" : right)}</td></tr>`;
      }
      html += "</table><div class='mono'>";
      for (const [clave, nombre] of Object.entries(res.puertos || {})) {
        html += esc(clave) + ": " + esc(nombre || "libre") + "<br>";
      }
      html += "</div>";
      td.innerHTML = html;
      tr.appendChild(td);
      host.after(tr);
    }
    function paintHist(data) {
      const body = document.getElementById("hist");
      body.innerHTML = "";
      for (const row of data.historial || []) {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td>${esc(row.ts)}</td><td>${esc(row.usuario)}</td><td>${esc(row.accion)}</td><td>${esc(row.tcp == null ? "" : row.tcp)}</td><td class="${row.ok ? "activo" : "ocupado"}">${esc(row.detalle)}</td>`;
        body.appendChild(tr);
      }
    }
    function paint(data) {
      const body = document.getElementById("rows");
      body.innerHTML = "";
      if (!ocupado) msg.textContent = data.mongo_nuevo ? "Mongo nueva: arriba" : "Mongo nueva: no está arriba";
      for (const row of data.puertos) {
        const tr = document.createElement("tr");
        tr.id = "row-" + row.tcp;
        const cls = row.nuestro ? "activo" : (row.fase.startsWith("puerto") ? "ocupado" : "");
        tr.innerHTML = `<td>${esc(row.slug)}</td><td>${row.tcp}</td><td>${row.serial}</td><td>${esc(row.db)}</td><td class="${cls}">${esc(row.fase)}</td><td class="mono">${esc(row.ocupado_por || "libre")}</td><td></td>`;
        const cell = tr.lastElementChild;
        const add = (label, action) => {
          const b = document.createElement("button");
          b.type = "button";
          b.textContent = label;
          b.onclick = action;
          cell.appendChild(b);
        };
        if (row.viejo) add("Copiar", () => intervenir("copiar", row, true));
        add("Comprobar", async () => {
          abierto = row.tcp;
          try { paintDetalle(await api("/api/puertos/" + row.tcp + "/comprobar?registrar=1")); }
          catch (err) { msg.textContent = err.message; }
        });
        add("Activar", () => intervenir("activar", row, true));
        if (row.nuestro) add("Desactivar", () => intervenir("desactivar", row, true));
        body.appendChild(tr);
      }
    }
    function fmtBytes(n) {
      n = Number(n) || 0;
      if (n < 1024) return n + " B";
      if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
      if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
      return (n / 1073741824).toFixed(2) + " GB";
    }
    function pintarAvance(j) {
      const box = document.getElementById("avance");
      const a = j.avance || {};
      const pct = Number(a.porcentaje) || 0;
      box.hidden = false;
      document.getElementById("avanceRelleno").style.width = pct + "%";
      const fase = j.fase || j.estado || "";
      document.getElementById("avanceTexto").textContent =
        j.accion + " TCP " + j.tcp + " · " + fase + " · " + pct + "% · " +
        (a.copiados || 0) + " / " + (a.documentos || 0) + " documentos · faltan " + (a.faltan == null ? "—" : a.faltan) +
        " · " + fmtBytes(a.bytes_hechos) + " / " + fmtBytes(a.bytes);
      const cols = document.getElementById("avanceCols");
      cols.innerHTML = "";
      for (const col of a.colecciones || []) {
        const line = document.createElement("div");
        line.textContent = col.nombre + ": " + (col.copiados || 0) + " / " + (col.documentos || 0) + " · " + fmtBytes(col.bytes) + " · " + (col.estado || "");
        cols.appendChild(line);
      }
      msg.textContent = j.accion + " TCP " + j.tcp + ": " + fase + " " + pct + "%";
    }
    async function seguir(job) {
      ocupado = true;
      try {
        let actual = job;
        for (;;) {
          actual = await api("/api/tareas/" + actual.id);
          pintarAvance(actual);
          if (actual.estado === "error") throw new Error(actual.error || "falló");
          if (actual.estado === "listo") break;
          await new Promise((r) => setTimeout(r, 2000));
        }
        abierto = actual.tcp;
        msg.textContent = actual.accion + " TCP " + actual.tcp + " listo";
        await refrescar();
        paintDetalle(await api("/api/puertos/" + actual.tcp + "/comprobar"));
      } catch (err) {
        msg.textContent = err.message;
      } finally {
        ocupado = false;
      }
    }
    async function intervenir(accion, row, confirmar) {
      if (ocupado) {
        msg.textContent = "Ya hay un proceso en curso. No se lanza otro.";
        return;
      }
      const texto = accion + " TCP " + row.tcp + " en este proyecto";
      if (confirmar && !confirm(texto + "? Si ya hay una copia de este puerto, se retoma y no empieza otra.")) return;
      try {
        const job = await api("/api/puertos/" + row.tcp + "/" + accion, "POST");
        await seguir(job);
      } catch (err) {
        msg.textContent = err.message;
        try {
          const activa = await api("/api/tareas/activa");
          if (activa && activa.id && activa.estado === "corriendo") await seguir(activa);
        } catch (e) { /* sigue el mensaje de error */ }
      }
    }
    function showLogin(text) {
      document.getElementById("login").hidden = false;
      document.getElementById("app").hidden = true;
      document.getElementById("loginMsg").textContent = text || "";
    }
    async function loadUsers() {
      const box = document.getElementById("admins");
      if (!yo || yo.rol !== "superadmin") { box.hidden = true; return; }
      box.hidden = false;
      const data = await api("/api/usuarios");
      const body = document.getElementById("userRows");
      body.innerHTML = "";
      for (const row of data.usuarios) {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td>${row.usuario}</td><td>${row.rol}</td><td>${row.activo ? "activo" : "inactivo"}</td><td></td>`;
        if (row.usuario !== "superadmin") {
          const b = document.createElement("button");
          b.type = "button";
          b.textContent = row.activo ? "Desactivar" : "Activar";
          b.onclick = async () => {
            try { await api("/api/usuarios/" + row.usuario + "/activo", "POST"); loadUsers(); }
            catch (err) { msg.textContent = err.message; }
          };
          tr.lastElementChild.appendChild(b);
        }
        body.appendChild(tr);
      }
    }
    async function refrescar() {
      paint(await api("/api/estado"));
      paintHist(await api("/api/historial"));
      if (abierto) paintDetalle(await api("/api/puertos/" + abierto + "/comprobar"));
    }
    async function load() {
      try {
        yo = await api("/api/yo");
        document.getElementById("login").hidden = true;
        document.getElementById("app").hidden = false;
        document.getElementById("who").textContent = yo.usuario + " · " + yo.rol;
        await refrescar();
        await loadUsers();
        const activa = await api("/api/tareas/activa");
        if (activa && activa.id && activa.estado === "corriendo") seguir(activa);
      } catch (err) {
        showLogin(err.message === "entra primero" ? "" : err.message);
      }
    }
    document.getElementById("loginForm").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api("/api/login", "POST");
        load();
      } catch (err) { document.getElementById("loginMsg").textContent = err.message; }
    };
    document.getElementById("salir").onclick = async () => { await api("/api/salir", "POST"); showLogin(""); };
    document.getElementById("userForm").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api("/api/usuarios", "POST");
        document.getElementById("newPass").value = "";
        msg.textContent = "Usuario guardado";
        loadUsers();
      } catch (err) { msg.textContent = err.message; }
    };
    const _api = api;
    api = async function (path, method) {
      const opts = { method: method || "GET", headers: {} };
      if (path === "/api/login") {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify({
          usuario: document.getElementById("loginUser").value,
          clave: document.getElementById("loginPass").value,
        });
      }
      if (path === "/api/usuarios" && method === "POST") {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify({
          usuario: document.getElementById("newUser").value,
          clave: document.getElementById("newPass").value,
          rol: document.getElementById("newRol").value,
        });
      }
      const callado = path === "/api/yo" || path === "/api/usuarios" || path === "/api/estado" || path === "/api/historial" || path.startsWith("/api/tareas/") || (path.indexOf("/comprobar") !== -1 && path.indexOf("registrar=1") === -1);
      if (!callado) msg.textContent = path.indexOf("/copiar") !== -1 ? "Iniciando copia…" : path + " …";
      const r = await fetch(path, opts);
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || r.statusText);
      return data;
    };
    document.getElementById("nuevo").onclick = async () => {
      try { const row = await api("/api/nuevo", "POST"); msg.textContent = "Creado TCP " + row.tcp + " serial " + row.serial + ". Actívalo cuando el puerto esté libre."; load(); }
      catch (err) { msg.textContent = err.message; }
    };
    setInterval(() => {
      if (!yo || ocupado || window.__refrescando) return;
      window.__refrescando = true;
      refrescar().catch(() => {}).finally(() => { window.__refrescando = false; });
    }, 5000);
    load();
  </script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        print(fmt % args)

    def send_json(self, payload: dict, status: int = 200, cookie: str | None = None) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def cuerpo(self) -> dict:
        size = int(self.headers.get("Content-Length") or 0)
        if size <= 0 or size > 20_000:
            return {}
        try:
            return json.loads(self.rfile.read(size).decode())
        except json.JSONDecodeError:
            return {}

    def sesion(self) -> dict | None:
        return leer_sesion(self.headers.get("Cookie"))

    def exigir(self, superadmin: bool = False) -> dict | None:
        row = self.sesion()
        if not row:
            self.send_json({"error": "entra primero"}, 401)
            return None
        if superadmin and row["rol"] != "superadmin":
            self.send_json({"error": "solo el superadmin"}, 403)
            return None
        return row

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            raw = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        quien = self.exigir()
        if quien is None:
            return
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/yo":
                self.send_json(quien)
                return
            if path == "/api/usuarios":
                if self.exigir(superadmin=True) is None:
                    return
                self.send_json({
                    "usuarios": [
                        {"usuario": row["usuario"], "rol": row["rol"], "activo": bool(row.get("activo"))}
                        for row in cargar_usuarios()
                    ]
                })
                return
            if path == "/api/estado":
                self.send_json(estado())
                return
            if path == "/api/historial":
                self.send_json(historial())
                return
            if path == "/api/tareas/activa":
                self.send_json(tarea_activa() or {"estado": "ninguna"})
                return
            match = re.fullmatch(r"/api/tareas/([0-9a-f]{16})", path)
            if match:
                with JOBS_LOCK:
                    job = JOBS.get(match.group(1))
                    payload = json.loads(json.dumps(job, default=str)) if job else None
                if not payload:
                    self.send_json({"error": "no existe"}, 404)
                    return
                self.send_json(payload)
                return
            match = re.fullmatch(r"/api/puertos/(\d+)/comprobar", path)
            if match:
                data = comparar(int(match.group(1)))
                if "1" in parse_qs(parsed.query).get("registrar", []):
                    marca = data.get("veredicto") or ""
                    if data.get("igual") is True:
                        marca += " · conteos iguales"
                    elif data.get("igual") is False:
                        marca += " · conteos distintos"
                    anotar(quien["usuario"], "comprobar", int(match.group(1)), True, marca)
                self.send_json(data)
                return
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        self.send_json({"error": "no existe"}, 404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/login":
            body = self.cuerpo()
            row = usuario_de(str(body.get("usuario") or ""))
            if not row or not row.get("activo") or not clave_ok(str(body.get("clave") or ""), row.get("clave") or ""):
                self.send_json({"error": "usuario o clave incorrectos"}, 401)
                return
            token = firmar(row["usuario"], row["rol"])
            self.send_json(
                {"ok": True, "usuario": row["usuario"], "rol": row["rol"]},
                cookie=f"sesion={token}; HttpOnly; Path=/; SameSite=Lax; Max-Age={SESION_S}",
            )
            return
        if path == "/api/salir":
            self.send_json({"ok": True}, cookie="sesion=; HttpOnly; Path=/; Max-Age=0")
            return
        quien = self.exigir()
        if quien is None:
            return
        try:
            if path == "/api/usuarios":
                if self.exigir(superadmin=True) is None:
                    return
                self.send_json(guardar_usuario(self.cuerpo()))
                return
            match = re.fullmatch(r"/api/usuarios/([a-z0-9_]{3,32})/activo", path)
            if match:
                if self.exigir(superadmin=True) is None:
                    return
                self.send_json(alternar_usuario(match.group(1)))
                return
            if path == "/api/nuevo":
                with LOCK:
                    creado = crear()
                    anotar(quien["usuario"], "nuevo", creado.get("tcp"), True, json.dumps(creado, default=str)[:400])
                    self.send_json(creado)
                    return
            match = re.fullmatch(r"/api/puertos/(\d+)/(copiar|activar|desactivar)", path)
            if not match:
                self.send_json({"error": "no existe"}, 404)
                return
            tcp = int(match.group(1))
            accion = match.group(2)

            def _tarea(job, tcp=tcp, accion=accion):
                if accion == "copiar":
                    return copiar(tcp, job)
                if accion == "activar":
                    return activar(tcp)
                return desactivar(tcp)

            self.send_json(lanzar(quien["usuario"], accion, tcp, _tarea))
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)


def main() -> None:
    asegurar_superadmin()
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"manejador en {HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
