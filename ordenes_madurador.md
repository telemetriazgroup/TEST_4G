# Órdenes del madurador · API del perfil 9918

Esta API recibe órdenes de otro programa, las arma como comandos RS485 del madurador y las envía al equipo cuando ese equipo publica `Server_Get`.

El monitor serial del perfil 9918 está en el puerto **19602**. El backend está en el puerto **19702**. Los dos aceptan las mismas rutas `/api/madurador/…`.

| Destino | URL base |
|---------|----------|
| Backend | `http://HOST:19702` |
| Monitor serial (proxy) | `http://HOST:19602` |

En producción el host es `161.132.53.51`. En local, use el host donde corre el perfil 9918.

No hace falta usuario ni contraseña para estas rutas. El JSON va con `Content-Type: application/json`.

---

## 1. Identificar el equipo

Hay dos nombres distintos:

| Campo | Qué es | Ejemplo |
|-------|--------|---------|
| `imei` | Identificador de la conexión. En equipos MAC se deja tal cual, en minúsculas. | `d4ad20e01194` |
| `dir` | Nombre del equipo en el bus RS485. Es el prefijo de la trama. | `ASEPTIC003` |
| `addr` | Socket `ip:puerto` de la sesión TCP. | `38.43.146.241:61727` |

La trama que sale al equipo usa **siempre** `dir`, no la MAC:

```text
ASEPTIC002_RELE(1,10)
```

El programa externo puede enviar **solo el IMEI**. El control busca el equipo detectado y completa `dir` y `addr`. El puerto puede cambiar; el IMEI se mantiene.

```json
{
  "imei": "d4ad20dfdb0c",
  "cmd": "RELE",
  "n": 1,
  "t": 10
}
```

Si también llegan `dir` y `addr`, se usan. Si faltan, se toman del último estado visto de ese IMEI. Si el equipo aún no publicó su nombre de bus, la orden queda en cola con `waiting_dir` y se arma cuando aparece el `dir`.

Liste los equipos antes de mandar una orden:

```bash
curl -s http://HOST:19702/api/madurador/devices
```

---

## 2. Cómo llega una orden

```http
POST /api/madurador/command
```

Ejemplo mínimo: el programa externo solo conoce el IMEI.

```bash
curl -s -X POST http://HOST:19702/api/madurador/command \
  -H 'Content-Type: application/json' \
  -d '{
    "imei": "d4ad20dfdb0c",
    "cmd": "RELE",
    "n": 1,
    "t": 10
  }'
```

La API responde con el `dir` y el `addr` que completó. La estructura completa también se acepta:

```json
{
  "imei": "d4ad20dfdb0c",
  "dir": "ASEPTIC002",
  "addr": "38.43.146.241:63070",
  "cmd": "RELE",
  "n": 1,
  "t": 10
}
```

Respuesta típica:

```json
{
  "ok": true,
  "count": 1,
  "dir": "ASEPTIC002",
  "imei": "d4ad20dfdb0c",
  "addr": "38.43.146.241:63070",
  "items": [
    {
      "queue_id": "…",
      "status": "queued",
      "cmd": "RELE",
      "wire": "ASEPTIC002_RELE(1,10)",
      "label": "Relé 1 durante 10 s",
      "n": 1,
      "t": 10
    }
  ]
}
```

Qué hace esa orden:

1. La API arma `ASEPTIC003_SET_PPM_SP>150*`.
2. La deja en la cola de `ASEPTIC003`.
3. Cuando ese equipo envía `Server_Get`, la trama sale por TX como **string**, por ejemplo `ASEPTIC003_SET_PPM_SP>150*\r\n`.
4. El equipo guarda 150 ppm. No responde al `SET_…`.
5. El siguiente PGet debe mostrar el campo 13 (`PPM_SP`) en 150. Entonces la orden pasa a `confirmed`.
6. Si el comando sí responde, como `SET_RELE 1 -> 10 OK`, esa trama queda en `replies` y confirma la orden.

Si el equipo está fuera de línea, el estado queda `reference` y no viaja hasta que haya sesión. Una orden pendiente que pasa de 3 minutos se cancela y no se envía.

Para ver la trama sin encolar:

```bash
curl -s -X POST http://HOST:19702/api/madurador/preview \
  -H 'Content-Type: application/json' \
  -d '{"imei":"d4ad20e01194","dir":"ASEPTIC003","cmd":"SET_PPM_SP","value":150}'
```

---

## 3. Varias órdenes en un POST

```json
{
  "imei": "d4ad20e01194",
  "dir": "ASEPTIC003",
  "commands": [
    {"cmd": "SET_PPM_SP", "value": 150},
    {"cmd": "SET_PPM_HDURATION", "value": 48},
    {"cmd": "SET_PPM_MDURATION", "value": 0},
    {"cmd": "SET_HUM_SP", "value": 90},
    {
      "cmd": "TW",
      "writes": [
        {"idx": 0, "value": 18, "div": 100},
        {"idx": 9, "value": 2, "div": 1},
        {"idx": 3, "value": 5, "div": 100},
        {"idx": 8, "value": 1, "div": 1},
        {"idx": 4, "value": 90, "div": 100}
      ]
    },
    {"cmd": "RIPENER_RUN"}
  ]
}
```

La API encola cada una por separado. Sale **un comando por mensaje**, después de cada `Server_Get`. Entre mensajes hay al menos 200 ms. Si el equipo entra en `PASOS EN PAUSA`, la cola espera a `PASOS REANUDADOS`.

No junte dos `SET_…>valor*` en un mismo mensaje. El equipo toma el primer `>` y el primer `*` y mezcla los valores. La única excepción es el lote `TW(…),`.

---

## 4. Modos de armado

El catálogo vivo está en:

```bash
curl -s 'http://HOST:19702/api/madurador/catalog?imei=d4ad20e01194&dir=ASEPTIC003'
```

Devuelve `modes`, el valor actual de cada `SET_…` y el modo de funcionamiento (`operating`: ripener, humedad, reefer).

### 4.1 Identificación y consulta

| `cmd` | JSON | Trama | Qué hace |
|-------|------|-------|----------|
| `GET_DATA` | `{"cmd":"GET_DATA"}` | `ASEPTIC003_GET_DATA` | Publica el PGet. Responde `SOLICITANDO DATOS`. |
| `GET_MP5000` | `{"cmd":"GET_MP5000"}` | `ASEPTIC003_GET_MP5000` | Lee el reefer. Responde `INIANDO LECTURA MP5000`. |
| `SET_DIR` | `{"cmd":"SET_DIR","value":"ASEPTIC004"}` | `ASEPTIC003_SET_DIR>ASEPTIC004*` | Cambia el nombre y lo guarda en EEPROM. Desde entonces responde al nombre nuevo. |

`RESET` y `CONFIG?` reinician el equipo. La API los rechaza.

### 4.2 Etileno · `SET_PPM_…`

Forma: `<DIR>_SET_PPM_…>entero*`

| `cmd` | Unidad | Rango | Campo PGet | Qué hace |
|-------|--------|-------|------------|----------|
| `SET_PPM_SP` | ppm | 0–1000 | 13 | Setpoint de etileno |
| `SET_PPM_EMAX` | ppm | 0–1000 | 14 | Desde este error se inyecta el tiempo máximo |
| `SET_PPM_EMIN` | ppm | 0–1000 | 15 | Por debajo no se inyecta |
| `SET_PPM_TMAX` | s | 0–60000 | 22 | Tiempo de inyección con error máximo |
| `SET_PPM_TMIN` | s | 0–60000 | 23 | Tiempo de inyección con error mínimo |
| `SET_PPM_TINYECCION` | s | 0–254 | 25 | Ciclo entre inyecciones |
| `SET_PPM_TMUESTRAS` | — | 0–100 | 39 | Muestras del sensor |
| `SET_PPM_HDURATION` | h | 0–254 | 17 | Duración de la maduración, horas |
| `SET_PPM_MDURATION` | min | 0–59 | 18 | Duración de la maduración, minutos |

```json
{"imei": "d4ad20e01194", "dir": "ASEPTIC003", "cmd": "SET_PPM_SP", "value": 150}
```

Trama: `ASEPTIC003_SET_PPM_SP>150*`

Los tiempos van en **segundos**. El equipo no valida `EMIN < EMAX` ni `TMIN < TMAX ≤ TINYECCION`; el programa que llama debe respetarlo.

### 4.3 Humedad · `SET_HUM_…`

Forma: `<DIR>_SET_HUM_…>entero*`

| `cmd` | Unidad | Rango | Campo PGet | Qué hace |
|-------|--------|-------|------------|----------|
| `SET_HUM_SP` | % | 0–100 | 30 | Setpoint de humedad del madurador |
| `SET_HUM_EMAX` | % | 0–100 | 26 | Error máximo |
| `SET_HUM_EMIN` | % | 0–100 | 27 | Error mínimo |
| `SET_HUM_TMAX` | s | 0–254 | 31 | Tiempo de agua con error máximo |
| `SET_HUM_TMIN` | s | 0–254 | 32 | Tiempo de agua con error mínimo |
| `SET_HUM_REPOSO` | s | 0–254 | 29 | Espera entre ciclos |
| `SET_HUM_VENTANA` | s | 1–254 | 33 | Purga de aire tras cortar el agua |

`SET_HUM_SP` solo cambia el setpoint del madurador. El del reefer se escribe con `TW` índice 4.

### 4.4 Operación

Forma: `<DIR>_COMANDO` (sin valor).

| `cmd` | Trama | Qué hace | Escribe al reefer | Respuesta |
|-------|-------|----------|-------------------|-----------|
| `RIPENER_RUN` | `ASEPTIC003_RIPENER_RUN` | Inicia la maduración: ripener, humedad ON, AFAM+ y CO2 | TW 8=1, 4=Hum_SP, 9=2, 3=CO2_SP | `ACTIVANDO RIPENER (RIPENER RUN)` |
| `RIPENER_PAUSE` | `ASEPTIC003_RIPENER_PAUSE` | Pausa y conserva el contador | No | `PAUSANDO RIPENER (RIPENER PAUSE)` |
| `RIPENER_STOP` | `ASEPTIC003_RIPENER_STOP` | Detiene y pone el contador en 0 | No | `STOP RIPENER (RIPENER STOP)` |
| `HUMEDAD_RUN` | `ASEPTIC003_HUMEDAD_RUN` | Activa humidificación y modo humedad del reefer | TW 8=1, 4=Hum_SP | `ACTIVANDO HUMEDAD (HUMEDAD RUN)` |
| `HUMEDAD_STOP` | `ASEPTIC003_HUMEDAD_STOP` | Corta el agua y deja el aire la ventana | TW 8=0 | `DESACTIVANDO HUMEDAD (HUMEDAD STOP)` |
| `RUN_PLANT` | `ASEPTIC003_RUN_PLANT` | Enciende el reefer y detiene el ripener | TW 30=1 | `ENCENDIENDO PLANTA (RUN PLANT OK)` |
| `STOP_PLANT` | `ASEPTIC003_STOP_PLANT` | Apaga reefer, ripener y humidificación | TW 30=9999 | `PARANDO PLANTA (STOP PLANT OK)` |
| `VENTILACION` | `ASEPTIC003_VENTILACION` | AFAM a 220 cmh y detiene el ripener | TW 9=1, 5=220 | `MODO VENTILACION (VENTILACION OK)` |

Después de `RUN_PLANT`, `STOP_PLANT` o `VENTILACION` el ripener queda detenido (`PPM_Enable = 0`). Si la maduración debe seguir, envíe `RIPENER_RUN`.

Los comandos que escriben al reefer pausan el ciclo unos 30 s. La cola espera.

### 4.5 Relé · `RELE(n,t)`

```json
{"imei": "d4ad20e01194", "dir": "ASEPTIC003", "cmd": "RELE", "n": 1, "t": 3}
```

Trama: `ASEPTIC003_RELE(1,3)`

| Relé | Uso |
|------|-----|
| 1 | Inyección de etileno |
| 2 | Aire del humidificador |
| 3 | Agua del humidificador |

`t` va de 0 a 65535 segundos. `t = 0` da un pulso corto. `RELE(3,t)` abre solo el agua, sin aire. Respuesta: `SET_RELE n -> t OK`.

### 4.6 Reefer · lote `TW`

Forma: `<DIR>_TW(índice,valor,divisor),TW(…),`

```json
{
  "imei": "d4ad20e01194",
  "dir": "ASEPTIC003",
  "cmd": "TW",
  "writes": [
    {"idx": 0, "value": 18, "div": 100},
    {"idx": 9, "value": 2, "div": 1},
    {"idx": 3, "value": 5, "div": 100},
    {"idx": 8, "value": 1, "div": 1},
    {"idx": 4, "value": 90, "div": 100}
  ]
}
```

Trama:

```text
ASEPTIC003_TW(0,18,100),TW(9,2,1),TW(3,5,100),TW(8,1,1),TW(4,90,100),
```

Eso pone 18 °C, AFAM+, CO2 5 %, humedad ON y humedad 90 %.

Reglas:

1. Hasta 10 escrituras por mensaje.
2. Si hay temperatura (índice 0), va primero.
3. El setpoint de CO2 (índice 3) exige `TW(9,2,1)` antes.
4. El valor va en unidad real, con 1 decimal como máximo. El divisor es la escala del reefer: 100 = fp100, 1 = fp1.
5. Índices menores a 44. Divisor de 1 a 100. Temperatura entre −50 y 60 °C.

Índices habituales:

| idx | Parámetro | div |
|-----|-----------|-----|
| 0 | Setpoint de temperatura | 100 |
| 3 | Setpoint de CO2 | 100 |
| 4 | Setpoint de humedad | 100 |
| 5 | Renovación de aire | 1 |
| 8 | Modo humedad (0/1) | 1 |
| 9 | Renovación (0 NONE, 1 AFAM, 2 AFAM+) | 1 |
| 30 | Pausa / detener maquinaria | 1 |

No se envían índices de texto (25, 31, 32, 33, 41, 42) ni internos (7, 27, 28, 34, 47, 48).

`SET_…` y `TW` no responden por RS485. Se confirman con el siguiente PGet.

### 4.7 Reefer · `Trama_Write`

```json
{
  "imei": "d4ad20e01194",
  "dir": "ASEPTIC003",
  "cmd": "Trama_Write",
  "writes": [{"idx": 0, "value": 8, "div": 100}]
}
```

Trama: `ASEPTIC003_Trama_Write(0,8,100)`

Escribe un solo parámetro de inmediato. Responde `{"i":"ASEPTIC003","rs":"Comando_Aceptado"}`. No aplica las reglas 2 y 3 del lote `TW`.

---

## 5. Consultar cola, ejecución, historial y respuesta serial

Guarde el `queue_id` que devuelve el POST. Con ese identificador se sabe si esa orden ya salió, si se confirmó y qué respondió el serial.

Las fechas se interpretan en `America/Lima`. Si llega `date` o `date_from`/`date_to`, esa búsqueda gana sobre `hours`.

### 5.1 Cuántos comandos se ejecutaron

```bash
# Últimas 12 horas (valor por defecto de stats)
curl -s 'http://HOST:19702/api/madurador/stats'

# De un IMEI, en las últimas 12 horas
curl -s 'http://HOST:19702/api/madurador/stats?imei=d4ad20dfdb0c&hours=12'

# De un comando concreto, en un día
curl -s 'http://HOST:19702/api/madurador/stats?imei=d4ad20dfdb0c&cmd=RELE&date=2026-12-23'
```

Respuesta típica:

```json
{
  "imei": "d4ad20dfdb0c",
  "hours": 12,
  "total": 5,
  "executed": 3,
  "confirmed": 2,
  "sent": 1,
  "unconfirmed": 0,
  "pending": 1,
  "queued": 1,
  "reference": 0,
  "canceled": 1,
  "error": 0,
  "by_status": {
    "confirmed": 2,
    "sent": 1,
    "queued": 1,
    "canceled": 1
  }
}
```

`executed` cuenta las órdenes que ya salieron por el socket: `sent` + `confirmed` + `unconfirmed`. `confirmed` es el subconjunto que el equipo confirmó con PGet o con la respuesta RS485.

### 5.2 Si un comando específico ya se ejecutó

```bash
curl -s 'http://HOST:19702/api/madurador/command/EL-QUEUE-ID'
```

También se puede filtrar el historial:

```bash
curl -s 'http://HOST:19702/api/madurador/sent?queue_id=EL-QUEUE-ID'
```

Campos útiles de la respuesta:

| Campo | Lectura |
|-------|---------|
| `executed` | `true` si ya salió (`sent`, `confirmed` o `unconfirmed`) |
| `confirmed` | `true` si el equipo confirmó |
| `status` | Estado actual de la orden |
| `sent_at` | Momento en que salió por el socket |
| `confirmed_at` | Momento de la confirmación |
| `replies` | Tramas RX capturadas después del envío: `ts`, `text`, `hex` |
| `last_reply` | Última respuesta serial, o el texto que confirmó |
| `reply_count` | Cuántas tramas se guardaron (máximo 30) |

Ejemplo:

```json
{
  "queue_id": "EL-QUEUE-ID",
  "imei": "d4ad20dfdb0c",
  "dir": "ASEPTIC002",
  "cmd": "RELE",
  "wire": "ASEPTIC002_RELE(1,10)",
  "status": "confirmed",
  "executed": true,
  "confirmed": true,
  "sent_at": "2026-12-23T20:10:01.000000+00:00",
  "confirmed_at": "2026-12-23T20:10:03.000000+00:00",
  "ack_text": "SET_RELE 1 -> 10 OK",
  "last_reply": "SET_RELE 1 -> 10 OK",
  "reply_count": 2,
  "replies": [
    {"ts": "…", "text": "SET_RELE 1 -> 10 OK", "hex": "…", "addr": "38.43.146.241:63070"},
    {"ts": "…", "text": "ASEPTIC002 Server_Get", "hex": "…", "addr": "38.43.146.241:63070"}
  ]
}
```

Si el `queue_id` no existe, la API responde 404.

### 5.3 Historial de las últimas 12 horas

```bash
curl -s 'http://HOST:19702/api/madurador/sent?imei=d4ad20dfdb0c&hours=12&limit=200'
```

Solo las que ya se ejecutaron:

```bash
curl -s 'http://HOST:19702/api/madurador/sent?imei=d4ad20dfdb0c&hours=12&executed=true'
```

### 5.4 Búsqueda por fecha

Un día:

```bash
curl -s 'http://HOST:19702/api/madurador/sent?imei=d4ad20dfdb0c&date=2026-12-23'
```

Un rango, inclusive:

```bash
curl -s 'http://HOST:19702/api/madurador/sent?imei=d4ad20dfdb0c&date_from=2026-12-20&date_to=2026-12-23'
```

Filtros que se pueden combinar: `imei`, `dir`, `cmd`, `status`, `queue_id`, `executed`, `hours`, `date`, `date_from`, `date_to`, `limit` (máximo 1000).

### 5.5 Lo que responde el serial

Cada orden en `sent` guarda en `replies` las tramas RX que llegaron de ese equipo después de enviar el comando, hasta confirmar o hasta 30 tramas.

Para el historial serial crudo del equipo, independiente de una orden:

```bash
# Últimas 12 horas, RX y TX
curl -s 'http://HOST:19702/api/madurador/serial?imei=d4ad20dfdb0c&hours=12'

# Solo lo que respondió el equipo
curl -s 'http://HOST:19702/api/madurador/serial?imei=d4ad20dfdb0c&hours=12&direction=rx'

# Un día
curl -s 'http://HOST:19702/api/madurador/serial?imei=d4ad20dfdb0c&date=2026-12-23&direction=rx'
```

Cada ítem trae `ts`, `direction`, `imei`, `addr`, `text` y `hex`. Hace falta `imei` o `dir`.

### 5.6 Cola y cancelación

```bash
# Pendientes y recién enviadas
curl -s 'http://HOST:19702/api/madurador/queue?imei=d4ad20e01194'

# Historial reciente, sin filtro de tiempo
curl -s 'http://HOST:19702/api/madurador/sent?imei=d4ad20e01194&limit=80'

# Cancelar solo si sigue queued o reference
curl -s -X POST http://HOST:19702/api/madurador/cancel \
  -H 'Content-Type: application/json' \
  -d '{"queue_id":"EL-QUEUE-ID"}'

# Cancelar todas las pendientes de un IMEI. Sin imei ni dir, cancela las de todos.
curl -s -X POST http://HOST:19702/api/madurador/cancel-pending \
  -H 'Content-Type: application/json' \
  -d '{"imei":"d4ad20e01194"}'

# Ver o pausar el envío TX
curl -s http://HOST:19702/api/madurador/tx
curl -s -X PUT http://HOST:19702/api/madurador/tx \
  -H 'Content-Type: application/json' \
  -d '{"orders_tx_enabled":false}'
```

| `status` | Significado |
|----------|-------------|
| `queued` | En cola. Sale en el próximo `Server_Get` de ese equipo. |
| `reference` | El equipo no tiene sesión. No viaja todavía. |
| `sent` | Ya salió por el socket. Falta confirmar. |
| `confirmed` | El PGet o la respuesta coinciden con lo pedido. |
| `unconfirmed` | Salió, pero el PGet no coincidió. |
| `canceled` | Cancelada a mano, en bloque, o caducada a los 3 minutos. |
| `error` | No se pudo enviar por el socket. |

Las órdenes pendientes caducan a los 3 minutos. Si el envío está pausado, no salen por TX y también caducan a los 3 minutos.

---

## 6. Leer el estado y el modo de funcionamiento

```bash
curl -s 'http://HOST:19702/api/madurador/pget?imei=d4ad20e01194'
curl -s 'http://HOST:19702/api/madurador/series?imei=d4ad20e01194&hours=6'
```

`pget` devuelve los 44 campos. Para el modo:

| Campo | Nombre | Lectura |
|-------|--------|---------|
| 12 | `PPM_Now` | Etileno medido. `-1.0` = sin lectura del sensor |
| 16 | `PPM_Enable` | Ripener activo (1) o detenido (0) |
| 28 | `Hum_Enable` | Humidificación activa (1) o no (0) |
| 35 | `Tk_State` | Reefer encendido (1) o apagado (0) |
| 11 | `P_Co2` | CO2 medido |
| 2 | `T_Suministro` | Temperatura de suministro |
| 3 | `T_Retorno` | Temperatura de retorno |

---

## 7. Ejemplo en Python

```python
import requests

BASE = "http://HOST:19702"
# El programa externo solo necesita el IMEI.
r = requests.post(
    f"{BASE}/api/madurador/command",
    json={"imei": "d4ad20dfdb0c", "cmd": "RELE", "n": 1, "t": 10},
    timeout=10,
)
r.raise_for_status()
data = r.json()
queue_id = data["items"][0]["queue_id"]
print(data["dir"], data["addr"], data["items"][0]["wire"], queue_id)
# ASEPTIC002  38.43.146.241:63070  ASEPTIC002_RELE(1,10)  …

# ¿Ya se ejecutó esa orden? ¿Qué respondió el serial?
estado = requests.get(f"{BASE}/api/madurador/command/{queue_id}", timeout=10).json()
print(estado["executed"], estado["confirmed"], estado["status"], estado.get("last_reply"))

# Cuántas se ejecutaron en las últimas 12 horas
print(requests.get(f"{BASE}/api/madurador/stats", params={"imei": "d4ad20dfdb0c", "hours": 12}, timeout=10).json())

# Historial de un día y lo que respondió el serial
print(requests.get(f"{BASE}/api/madurador/sent", params={"imei": "d4ad20dfdb0c", "date": "2026-12-23"}, timeout=10).json())
print(requests.get(f"{BASE}/api/madurador/serial", params={"imei": "d4ad20dfdb0c", "hours": 12, "direction": "rx"}, timeout=10).json())

requests.post(
    f"{BASE}/api/madurador/command",
    json={"imei": "d4ad20dfdb0c", "cmd": "RIPENER_RUN"},
    timeout=10,
).raise_for_status()
```

El programa externo solo encola. El perfil 9918 espera el `Server_Get` de ese equipo y envía la trama.

---

## 8. Errores frecuentes

| Situación | Qué responde la API |
|-----------|---------------------|
| IMEI nunca visto | 400 `no hay un equipo detectado con imei …` |
| IMEI visto, aún sin nombre de bus | La orden queda `waiting_dir` hasta detectar el `dir` |
| Valor SET con decimal o fuera de rango | 400 |
| `queue_id` desconocido | 404 `comando no encontrado` |
| Serial sin `imei` ni `dir` | 400 `indique imei o dir` |
| Fecha distinta de `YYYY-MM-DD` | 400 `la fecha debe ser YYYY-MM-DD` |
| `RESET` / `CONFIG?` | 400 `RESET y CONFIG? no se envían` |
| CO2 sin AFAM+ | 400 `el setpoint de CO2 exige TW(9,2,1) antes` |
| Temperatura TW que no va primero | 400 `si hay cambio de temperatura, TW(0,…) va primero` |
| Nombre contenido en otro del mismo bus (`MAD1` y `MAD10`) | 400 |

El nombre del equipo debe ser único y no estar contenido en otro: el madurador ejecuta cualquier mensaje que contenga su nombre.
