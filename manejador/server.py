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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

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
    {"slug": "madurador", "tcp": 9917, "serial": 19602, "backend": 19702, "bridge": 19802, "ztrack": 8451, "db": "test_4g_9917", "viejo": "test_4g_madurador_miami-mongo-1"},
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


def port_owner(tcp: int) -> str | None:
    needle = f":{tcp}->"
    for line in containers().splitlines():
        name, status, ports = (line.split("\t") + ["", ""])[:3]
        if status.startswith("Up") and needle in ports:
            return name
    return None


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
    vivos = running_names()
    rows = []
    for row in PUERTOS + registro():
        tcp = row["tcp"]
        propio = f"proyecto_general-bridge_{tcp}"
        owner = port_owner(tcp)
        if propio in vivos:
            fase = "activo"
        elif owner:
            fase = "puerto ocupado por el stack viejo"
        else:
            fase = "apagado"
        rows.append({**row, "fase": fase, "ocupado_por": owner})
    return {"mongo_nuevo": MONGO_NUEVO in vivos, "puertos": rows}


def copiar(tcp: int) -> dict:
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
    archive = f"/tmp/{row['db']}.archive"
    code, _out, err = run(
        ["docker", "exec", viejo, "mongodump", "--db", row["db"], "--archive=" + archive]
    )
    if code != 0:
        raise RuntimeError(err.strip() or "mongodump falló")
    local = Path("/tmp") / f"{row['db']}.archive"
    code, _out, err = run(["docker", "cp", f"{viejo}:{archive}", str(local)])
    if code != 0:
        raise RuntimeError(err.strip() or "docker cp origen falló")
    code, _out, err = run(["docker", "cp", str(local), f"{MONGO_NUEVO}:{archive}"])
    if code != 0:
        raise RuntimeError(err.strip() or "docker cp destino falló")
    code, _out, err = run(
        ["docker", "exec", MONGO_NUEVO, "mongorestore", "--archive=" + archive]
    )
    if code != 0:
        raise RuntimeError(err.strip() or "mongorestore falló")
    return comparar(tcp)


def comparar(tcp: int) -> dict:
    row = fila(tcp)
    nuevo = counts(MONGO_NUEVO, row["db"])
    viejo = None
    error_viejo = None
    if row.get("viejo") and row["viejo"] in running_names():
        try:
            viejo = counts(row["viejo"], row["db"])
        except Exception as exc:
            error_viejo = str(exc)
    igual = None
    if viejo is not None:
        igual = viejo.get("messages") == nuevo.get("messages")
    return {"tcp": tcp, "db": row["db"], "viejo": viejo, "nuevo": nuevo, "igual": igual, "error_viejo": error_viejo}


def compose_args(row: dict) -> list[str]:
    args = ["docker", "compose", "-f", str(PROYECTO / "docker-compose.yml")]
    extra = row.get("compose")
    if extra:
        args += ["-f", str(PROYECTO / extra)]
    args += ["--profile", str(row["tcp"])]
    return args


def activar(tcp: int) -> dict:
    row = fila(tcp)
    owner = port_owner(row["tcp"])
    propio = f"proyecto_general-bridge_{tcp}"
    if owner and owner != propio:
        raise RuntimeError(
            f"el TCP {tcp} lo tiene {owner}. Apaga solo ese Compose viejo y vuelve a activar."
        )
    for key in ("serial", "backend", "bridge", "ztrack"):
        other = port_owner(row[key])
        if other and not other.startswith("proyecto_general-"):
            raise RuntimeError(f"el puerto {row[key]} lo tiene {other}")
    code, out, err = run(
        compose_args(row)
        + [
            "up",
            "-d",
            "--build",
            f"backend_{tcp}",
            f"bridge_{tcp}",
            f"serial_{tcp}",
            f"ztrack_{tcp}",
        ],
        timeout=1800,
    )
    if code != 0:
        raise RuntimeError((err or out).strip() or "compose up falló")
    return {"ok": True, "tcp": tcp, "log": (out or err)[-2000:]}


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
    #msg { min-height: 1.2rem; font-family: ui-monospace, monospace; font-size: 0.82rem; }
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
  <p>Mongo nueva arriba, puertos de campo apagados. Por cada rama: copiar, comprobar que el conteo coincide, apagar solo el Compose viejo de ese TCP y activar.</p>
  <p id="msg"></p>
  <table>
    <thead>
      <tr><th>Perfil</th><th>TCP</th><th>Serial</th><th>Base</th><th>Estado</th><th></th></tr>
    </thead>
    <tbody id="rows"></tbody>
  </table>
  <p>
    <button id="nuevo" type="button">Crear TCP genérico (como 9921)</button>
    <button id="salir" type="button">Salir</button>
  </p>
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
    function paint(data) {
      const body = document.getElementById("rows");
      body.innerHTML = "";
      msg.textContent = data.mongo_nuevo ? "Mongo nueva: arriba" : "Mongo nueva: no está arriba";
      for (const row of data.puertos) {
        const tr = document.createElement("tr");
        const cls = row.fase === "activo" ? "activo" : (row.fase.startsWith("puerto") ? "ocupado" : "");
        tr.innerHTML = `<td>${row.slug}</td><td>${row.tcp}</td><td>${row.serial}</td><td>${row.db}</td><td class="${cls}">${row.fase}</td><td></td>`;
        const cell = tr.lastElementChild;
        const add = (label, path, method) => {
          const b = document.createElement("button");
          b.type = "button";
          b.textContent = label;
          b.onclick = async () => {
            try {
              const res = await api(path, method);
              if (res.igual === true) msg.textContent = row.db + ": conteos iguales (" + res.nuevo.messages + " tramas)";
              else if (res.igual === false) msg.textContent = row.db + ": no coinciden. viejo " + (res.viejo && res.viejo.messages) + " / nuevo " + res.nuevo.messages;
              else if (res.nuevo) msg.textContent = row.db + " en el sistema nuevo: " + res.nuevo.messages + " tramas";
              else msg.textContent = label + " " + row.tcp + " listo";
              load();
            } catch (err) { msg.textContent = err.message; }
          };
          cell.appendChild(b);
        };
        if (row.viejo) add("Copiar", "/api/puertos/" + row.tcp + "/copiar", "POST");
        add("Comprobar", "/api/puertos/" + row.tcp + "/comprobar", "GET");
        add("Activar", "/api/puertos/" + row.tcp + "/activar", "POST");
        body.appendChild(tr);
      }
    }
    let yo = null;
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
    async function load() {
      try {
        yo = await api("/api/yo");
        document.getElementById("login").hidden = true;
        document.getElementById("app").hidden = false;
        document.getElementById("who").textContent = yo.usuario + " · " + yo.rol;
        paint(await api("/api/estado"));
        await loadUsers();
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
      if (path !== "/api/yo" && path !== "/api/usuarios") msg.textContent = path + " …";
      const r = await fetch(path, opts);
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || r.statusText);
      return data;
    };
    document.getElementById("nuevo").onclick = async () => {
      try { const row = await api("/api/nuevo", "POST"); msg.textContent = "Creado TCP " + row.tcp + " serial " + row.serial + ". Actívalo cuando el puerto esté libre."; load(); }
      catch (err) { msg.textContent = err.message; }
    };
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
        if self.exigir() is None:
            return
        try:
            if path == "/api/yo":
                self.send_json(self.sesion())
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
            match = re.fullmatch(r"/api/puertos/(\d+)/comprobar", path)
            if match:
                self.send_json(comparar(int(match.group(1))))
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
            with LOCK:
                if path == "/api/nuevo":
                    self.send_json(crear())
                    return
                match = re.fullmatch(r"/api/puertos/(\d+)/(copiar|activar)", path)
                if not match:
                    self.send_json({"error": "no existe"}, 404)
                    return
                tcp = int(match.group(1))
                if match.group(2) == "copiar":
                    self.send_json(copiar(tcp))
                else:
                    self.send_json(activar(tcp))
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
