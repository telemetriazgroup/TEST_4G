# Plan de unificación — rama `proyecto_general`

Nueve Compose en producción (`test_pollo`, `test-saasa`, `test-carne`, `test-usa`, `test-starcool`, `test-tk`, `test-gasificado`, `test_usa_9921`, `madurador_miami_30_10_2026`) pasan a **un** `docker-compose.yml` en la rama `proyecto_general`.

Hoy esa rama apunta al mismo commit que madurador (`4ae70e4`). No se hace `git merge` de las nueve: `backend/main.py` no es el mismo programa.

## Qué gasta la memoria

La RAM la consumen **nueve procesos Mongo**. Cada `mongo:7` reserva su propia caché WiredTiger. Las nueve redes Docker gastan direcciones del pool (el error `all predefined address pools have been fully subnetted`), no cientos de megas cada una.

Destino:

- 1 contenedor `mongo`, caché acotada (`--wiredTigerCacheSizeGB 0.5`, subir solo si hace falta).
- 9 bases **con el mismo nombre** que hoy, para que el restore no reescriba código.
- 1 red, subnet fija `10.103.0.0/24`.
- Los TCP de campo no cambian.

Mongo del host solo en `127.0.0.1:29030:27017`. No volver a publicar `0.0.0.0:29017` ni ningún otro puerto de Mongo: la base de pollo en la nube ya apareció vacía con la base `READ_ME_TO_RECOVER_YOUR_DATA`.

## Perfiles (no son nueve copias del mismo código)

| Perfil | Rama | TCP | Base que se conserva | Código propio |
|--------|------|-----|----------------------|---------------|
| Pollo | `test_pollo` | 9910 | `test_4g` | Portal: `client_users`, zonas, relés, programas. Compose **sin** `name:` (el proyecto se llama `test_4g`). |
| SAASA | `test-saasa` | 9911 | `test_4g_9911` | Poller propio, colección `saasa_envios`. |
| Carne | `test-carne` | 9912 | `test_4g_9912` | POST `http://161.132.53.51:9051/TermoKing/` con `d1` `d2` `d3` `d4`. |
| USA | `test-usa` | 9913 | `test_4g_9913` | Shell genérico. HTTP K=1: serial 19601, backend 19701, bridge 19801. |
| Starcool | `test-starcool` | 9914 | `test_4g_9914` | Poller METRO, colección `starcool_envios`. |
| TK | `test-tk` | 9915 | `test_4g_9915` | Ciclo sensores+control, intervalo por IMEI (`tk_intervals`), POST `:9050/TermoKing/`. |
| Gasificado | `test-gasificado` | 9916 | `test_4g_9916` | Shell + comando al conectar (`connect_tx`). |
| Madurador | `madurador_miami_30_10_2026` | 9917 | `test_4g_9917` | Mismo código que gasificado, otros puertos. |
| USA 9921 | `test_usa_9921` | 9921 | `test_4g_9921` | Shell genérico. |

`main.py` va de 2119 líneas (USA) a 2841 (pollo). SAASA, Starcool, TK y pollo tienen bucles de consulta distintos. Un solo proceso que escuche los nueve TCP queda para una fase posterior, cuando esos cuatro pollers vivan como módulos y no como copias de `main.py`.

Los cuatro shells (USA, USA 9921, gasificado, madurador) sí pueden salir de **una imagen** y cuatro contenedores, porque el diff entre ellos es de puertos.

## Puertos que se quedan

| Rama | TCP | Serial | Backend | Bridge | Ztrack | Mongo host hoy |
|------|-----|--------|---------|--------|--------|----------------|
| pollo | 9910 | 8089 | 9081 | 8081 | 8444 | 29017 |
| saasa | 9911 | 8090 | 9082 | 8082 | 8445 | 29018 |
| carne | 9912 | 8091 | 9083 | 8083 | 8446 | 29019 |
| usa | 9913 | 19601 | 19701 | 19801 | 8447 | 29020 |
| starcool | 9914 | 8093 | 9085 | 8085 | 8448 | 29021 |
| tk | 9915 | 8094 | 9086 | 8086 | 8449 | 29022 |
| gasificado | 9916 | 19600 | 19700 | 19800 | 8450 | 29023 |
| madurador | 9917 | 19602 | 19702 | 19802 | 8451 | 29024 |
| usa 9921 | 9921 | 8100 | 9092 | 8092 | 8455 | 29028 |

No usar 8443. El 27017 interno de Mongo no se incrementa.

## Forma del Compose

`name: proyecto_general` en esta rama. Carpeta propia en el servidor, no la de gasificado ni la de madurador.

```text
proyecto_general/
  docker-compose.yml          # un solo archivo
  nginx/serial.conf           # un nginx, nueve listen
  nginx/ztrack.conf           # un nginx, nueve listen de Ztrack
  perfiles/pollo/             # árbol de test_pollo en su commit de producción
  perfiles/saasa/
  perfiles/carne/
  perfiles/starcool/
  perfiles/tk/
  perfiles/generico/          # imagen única: usa, usa_9921, gasificado, madurador
```

Servicios:

- `mongo` — una vez. `MONGO_URL=mongodb://mongo:27017` en todos los backends. Cada uno sigue con su `MONGO_DB`.
- `backend_<perfil>` — imagen del perfil. `BRIDGE_URL` apunta al bridge de ese puerto (`http://bridge_9915:8086`, etc.). El código ya lee esa variable.
- `bridge_<tcp>` — el `bridge.py` de ese perfil. `BACKEND_URL=http://backend_<perfil>:<puerto>`.
- `serial` — un nginx con un `server` por puerto de serial, cada uno hace proxy a su backend.
- `ztrack` — un nginx con un `server` por puerto de Ztrack. La imagen de pollo es la que trae usuarios; las otras ramas solo cambian el enlace al serial. Hasta unificar la UI, cada `server` sirve el `dist` de su rama (nueve roots, un proceso).

Se quita `port_cleaner` de este Compose. En los stacks viejos ese script para cualquier contenedor del TCP, y en un solo proyecto se mataría a sí mismo. El puerto se libera al bajar **solo** el Compose viejo de ese TCP.

## Migración de datos

Los stacks viejos siguen arriba durante el dump. No se reenvía el histórico a las API.

En el servidor, por cada contenedor mongo viejo:

```bash
# ejemplo TK; repetir con el contenedor y la base de cada rama
docker exec test_4g_tk-mongo-1 mongodump --db test_4g_9915 --archive=/tmp/test_4g_9915.archive
docker cp test_4g_tk-mongo-1:/tmp/test_4g_9915.archive ./dump/
```

Bases a copiar: `test_4g`, `test_4g_9911`, `test_4g_9912`, `test_4g_9913`, `test_4g_9914`, `test_4g_9915`, `test_4g_9916`, `test_4g_9917`, `test_4g_9921`.

Antes del dump, anotar conteos (el inventario de octubre 2026 ya no sirve; pollo en la nube estaba en cero):

```bash
docker exec <mongo> mongosh --quiet --eval '
  db.getSiblingDB("test_4g_9915").messages.countDocuments()
'
```

Restaurar en la Mongo nueva, mismo nombre:

```bash
docker cp ./dump/test_4g_9915.archive proyecto_general-mongo-1:/tmp/
docker exec proyecto_general-mongo-1 mongorestore --archive=/tmp/test_4g_9915.archive
```

El corte de un puerto solo empieza si `countDocuments` de `messages` (y de `saasa_envios` / `starcool_envios` / `client_users` / `tk_intervals` cuando existan) coincide con el origen.

## Orden de corte

Un TCP por vez. `docker compose down` **en la carpeta vieja de ese puerto**, nunca un down global.

1. USA 9913, gasificado 9916, madurador 9917 — shell, sin poller de API.
2. USA 9921.
3. TK 9915 — conserva `tk_intervals` para no volver a consultar cada minuto a quien tenía 2, 3 o 4.
4. Starcool 9914 y carne 9912.
5. SAASA 9911.
6. Pollo 9910 al final — usuarios, zonas y relés.

Después de encender el servicio nuevo:

```bash
curl -sS http://127.0.0.1:<backend>/api/health
# "db" tiene que ser la base de ESA rama
ss -lnt | grep <tcp>
```

Un equipo ya conectado a ese TCP debe volver a verse en el serial del mismo puerto. Si el health muestra la base de otra rama, se apaga ese servicio y se deja el stack viejo.

Los volúmenes `mongo_data*` viejos no se borran en esa semana. Son la vuelta atrás: se baja el servicio nuevo de ese TCP y se vuelve a levantar el Compose viejo.

## Qué no entra en este corte

- Un solo proceso Python para los nueve protocolos.
- Renombrar colecciones o unificar `d02`/`d03` de TK con `d1`/`d2` de carne.
- Reenviar tramas ya guardadas.
- Borrar las ramas Git. Siguen como historial; producción pasa a ser el Compose de `proyecto_general`.
