# Plan de migración — `proyecto_general`

En producción queda una sola rama: `proyecto_general`. Las otras nueve se apagan. No vuelven a desplegarse.

Cada puerto, cada serial, cada backend y cada forma de armar el JSON se conservan, pero el código ya está dentro de esta rama, en `perfiles/`, y el único archivo que se levanta es el `docker-compose.yml` de la raíz. No hay un segundo Compose por rama.

No se hizo `git merge` de los nueve `main.py` en un solo archivo: cada perfil entra con el commit que ya está en producción, para que el poller y el JSON no se mezclen.

## 1. Cómo nació cada rama

Todas salen del mismo tronco. El punto común es `fa1fe55` (2026-09-09, «integracion pantalla interfaz ok»): ahí ya existían el puente TCP, el monitor serial, Mongo (`messages`, `sessions`, `devices`) y la cola de homologación.

```text
13db22e first commit
   … bases 9910, hex …
fa1fe55  integracion pantalla          ← tronco común
   │
   ├── test_pollo (9 commits propios)
   │     diseño pollo → login → relés → datos de pollitos
   │     no pasó por «base saasa»
   │
   └── 3745728 base saasa
         60129d5 base saasa ok
         f81b562 / 4256091 multiples rama
         2d9190e activar madurador de carne
            ├── test-carne      exportar data madurador (4 commits)
            ├── test-starcool   datos base de starcool (2 commits)
            └── 8036dc4 base de thermoking
                  ├── test-tk         Base de thermoking + depuración + intervalo (5 commits)
                  └── 9d673ab base de usa tcp 9921          ← punta de test_usa_9921
                        ├── test-gasificado   comando al conectar (3 commits)
                        │     └── madurador_miami_30_10_2026  (2 commits, solo puertos)
                        └── test-usa          «base que era para usa» (1 commit, puertos K=1)
```

Después de `fa1fe55` el trabajo nuevo es poco y está localizado:

| Rama | Commits propios después del tronco | Qué se le añadió |
|------|-------------------------------------|------------------|
| `test_pollo` | 9, solo de esa rama | Portal: usuarios, zonas, relés, consignas. `comandos.py` y el serial cambiaron. |
| `test-saasa` | 5 | Poller de las ocho unidades y colección `saasa_envios`. |
| `test-carne` | 6 encima de saasa | POST a `:9051/TermoKing/` con `d1` `d2` `d3` `d4`. |
| `test-starcool` | 2 encima de carne-base | Poller METRO y colección `starcool_envios`. |
| `test-tk` | 5 encima de thermoking | Ciclo sensores + control, intervalo por IMEI (`tk_intervals`), POST `:9050/TermoKing/`. `decode_tk.py` es el único decodificador distinto. |
| `test_usa_9921` | 0 propios: es la punta `9d673ab` | Shell. TCP 9921. |
| `test-gasificado` | 3 encima de 9921 | Comando dejado listo para cuando la IP conecta (`connect_tx`). |
| `madurador_miami_30_10_2026` | 6 encima de gasificado | TCP de campo **9918**. Control de nivel por `RELE(1,N)_` y homologación agrupada hacia `:9051/TermoKing/`. La base sigue siendo `test_4g_9917`. |
| `test-usa` | 1 encima de gasificado | Puertos K=1 (19601 / 19701 / 19801) y base `test_4g_9913`. |

`reglas.py` es el mismo blob en las nueve. `decode_tk.py` es el mismo en ocho; solo TK lo depuró. `ztrack/src/screens/Principal.tsx` es el mismo en ocho; solo pollo lo cambió. El `bridge.py` difiere casi solo en el puerto por defecto: la secuencia de accept, trama y POST al backend es la misma.

## 2. Secuencia que todas repiten

En las nueve el equipo entra igual:

1. El dispositivo abre TCP al puerto de su rama.
2. `tcp_bridge` registra el socket, arma la cabecera y hace `POST /api/internal/connect` (IP, addr, sesión).
3. Cada trama RX/TX va a `POST /api/internal/telemetry` y queda en `messages`, ligada a `sessions` por IP (el puerto efímero cambia en cada reconexión).
4. El backend avisa por WebSocket.
5. El monitor serial pinta HEX / ASCII de esa sesión, el histórico por hora y el archivo por día.

Ahí se acaba lo común. Lo que sigue es el perfil, y es lo que hay que conservar tal cual:

| Perfil | Después del paso 5 |
|--------|--------------------|
| Genérico (USA, USA 9921) | Nada más. Se ve la trama. |
| Gasificado y madurador | Si hay un comando armado para esa IP, sale una vez al conectar. |
| SAASA | El poller pregunta a las unidades y registra `saasa_envios`. |
| Starcool | El poller manda la trama fija y registra `starcool_envios`. |
| Carne | Clasifica la trama y hace POST `d1`–`d4` a `161.132.53.51:9051/TermoKing/`. |
| TK | Cada IMEI, al intervalo guardado (1 min si no tiene propio), pide sensores y control y hace POST `i`, `d01`, `d02`, `d03`, `d08` a `:9050/TermoKing/`. |
| Pollo | Login de cliente, zonas, relés y consignas. La homologación solo si hay URL. |

Colecciones que ya comparten el mismo significado: `messages`, `sessions`, `devices`, `homologate_log`, `homologate_queue`, `seguimiento`, `comandos`, `relay_labels`.

Colecciones que son de un perfil y se quedan en su base: `client_users`, `zone_ranges`, `control_rules` (pollo), `saasa_envios`, `starcool_envios`, `tk_intervals`, `connect_tx`.

## 3. Qué se comparte y qué no

El monitor serial (lista de dispositivos, HEX en vivo, histórico de 100 en 100, archivo por día, enviadas) es el mismo producto copiado nueve veces. Ese código pasa a una carpeta `nucleo/` y cada puerto lo sirve en **su** puerto de siempre.

La pantalla de cada interfaz añade solo su diferencia, y se entra a ella desde el serial de ese puerto:

- Pollo: usuarios, zonas, relés.
- SAASA: estado del poller y `saasa_envios`.
- Starcool: estado del poller y `starcool_envios`.
- Carne: último JSON `d1`–`d4`.
- TK: intervalo general y por IMEI, decodificador.
- Gasificado y madurador: modal «comando al conectar».
- USA y USA 9921: sin panel extra.

Un puerto nuevo, creado por el manejador, nace con el perfil genérico: puente TCP, backend de guardado, serial y Ztrack. No hereda el poller de TK ni el de SAASA.

## 4. Carpeta y manejador

El código de las nueve ramas ya está en esta rama. Cada carpeta guarda el árbol del commit de producción (`perfiles/<perfil>/ORIGEN`):

| Carpeta | Rama de origen | Commit |
|---------|----------------|--------|
| `perfiles/pollo` | `test_pollo` | `7c85459` |
| `perfiles/saasa` | `test-saasa` | `0529e87` |
| `perfiles/carne` | `test-carne` | `2be4a63` |
| `perfiles/usa` | `test-usa` | `7462ce0` |
| `perfiles/starcool` | `test-starcool` | `5a899dc` |
| `perfiles/tk` | `test-tk` | `7e41010` |
| `perfiles/gasificado` | `test-gasificado` | `8f5dc9a` |
| `perfiles/madurador` | `madurador_miami_30_10_2026` | `1b2fe0e` |
| `perfiles/usa_9921` | `test_usa_9921` | `9d673ab` |

El serial de cada perfil apunta a `backend_<tcp>` para poder compartir una sola red. El puerto de escucha no cambió.

El Compose de la raíz se llama `proyecto_general`. Una red, `10.103.0.0/24`. Ahí están la Mongo y los nueve grupos backend / bridge / serial / ztrack. Desplegar esta rama es `docker compose up -d --build` en esta carpeta, después de apagar el Compose viejo de cada puerto. No se levanta `test_4g`, `test_4g_tk` ni ningún otro nombre.

Estructura que sigue:

```text
proyecto_general/
  docker-compose.yml          # el único que se despliega
  perfiles/pollo/             # test_pollo 7c85459
  perfiles/saasa/
  perfiles/carne/
  perfiles/usa/
  perfiles/starcool/
  perfiles/tk/
  perfiles/gasificado/
  perfiles/madurador/
  perfiles/usa_9921/
```

`nucleo/` y el manejador de puertos nuevos siguen como paso siguiente, sobre este mismo árbol. Hoy cada perfil corre el código que ya tenía.

Servicios del Compose, con los puertos de hoy:

| Rama | TCP | Serial | Backend | Bridge | Ztrack | Base |
|------|-----|--------|---------|--------|--------|------|
| pollo | 9910 | 8089 | 9081 | 8081 | 8444 | `test_4g` |
| saasa | 9911 | 8090 | 9082 | 8082 | 8445 | `test_4g_9911` |
| carne | 9912 | 8091 | 9083 | 8083 | 8446 | `test_4g_9912` |
| usa | 9913 | 19601 | 19701 | 19801 | 8447 | `test_4g_9913` |
| starcool | 9914 | 8093 | 9085 | 8085 | 8448 | `test_4g_9914` |
| tk | 9915 | 8094 | 9086 | 8086 | 8449 | `test_4g_9915` |
| gasificado | 9916 | 19600 | 19700 | 19800 | 8450 | `test_4g_9916` |
| madurador | 9918 | 19602 | 19702 | 19802 | 8451 | `test_4g_9917` |
| usa 9921 | 9921 | 8100 | 9092 | 8092 | 8455 | `test_4g_9921` |

Cada backend sigue con su `MONGO_DB` y su `BRIDGE_URL`. Cada bridge sigue con su `BACKEND_URL`. El comportamiento programado no se reescribe para entrar al Compose.

El manejador es un servicio más, en un puerto HTTP propio (no un TCP de campo). Hace dos cosas:

1. Crear una conexión genérica: elige el siguiente TCP libre, el serial, el backend y el bridge, crea la base `test_4g_<tcp>` vacía y levanta el perfil genérico. El serial de ese puerto es el monitor común, sin panel de otro perfil.
2. Consultar el proyecto: por cada puerto, cuántas tramas, última hora, última IP, sesiones activas y si el perfil está posteando. Lee cada base por su nombre. No junta las tramas en una sola colección.

No usa `port_cleaner`. Ese script, en un solo Compose, pararía el bridge de otro puerto.

## 5. Mongo sin puerto 27017 en el host

La Mongo de pollo en la nube apareció vacía y con una base `READ_ME_TO_RECOVER_YOUR_DATA`. Ese es el rastro de un borrado desde fuera contra un Mongo publicado, sin usuario, en el puerto conocido.

En este Compose:

- El proceso Mongo, dentro de su contenedor, sigue escuchando 27017. Ese puerto no sale al host.
- No se publica `27017`, ni `29017`, ni `29030`, ni ningún otro mapeo del tipo `0.0.0.0:….→27017`.
- Los backends llegan por el nombre `mongo` de la red Docker, que no es enrutable desde internet.
- Un dump o un conteo se hace con `docker exec` en el servidor, no abriendo el puerto.
- Caché limitada: `--wiredTigerCacheSizeGB 0.5`.

Hay una sola Mongo y nueve bases, con el mismo nombre que hoy. La RAM baja porque deja de haber nueve procesos `mongod`. Las nueve redes dejan de hacer falta; el pool de subredes fue el error `all predefined address pools have been fully subnetted`.

## 6. Asimilar lo que ya está en producción

`docker compose up -d` en esta rama levanta **solo** la Mongo (sin puerto en el host) y el manejador en el puerto `19690` de la máquina. Los nueve TCP quedan en un profile de Compose y no arrancan. La pantalla del manejador es el administrador: copiar, comprobar, activar, o crear un TCP genérico nuevo con el código de USA 9921.

No se reenvía el histórico a las API. El stack viejo de ese puerto sigue arriba durante la copia, para que el conteo se pueda comparar. Se apaga recién cuando los números coinciden, y solo ese Compose.

Pasos, por rama:

1. Abrir `http://<ip-del-servidor>:19690` y entrar. La primera cuenta es `superadmin` / `superadmin2026`. El superadmin crea o desactiva otros usuarios desde la misma pantalla. Un admin opera los puertos y no administra cuentas. Las claves quedan hasheadas en `manejador/data/` y no se versionan.
2. **Copiar.** El manejador hace `mongodump` del contenedor viejo y `mongorestore` en la Mongo nueva, con el mismo nombre de base. Si esa base ya tiene tramas, no la pisa.
3. **Comprobar.** Abre el conteo de la Mongo vieja y el de este proyecto, colección por colección, y dice quién publica el TCP. Está en este proyecto solo si el contenedor empieza por `proyecto_general-` (el nombre real termina en `-1`, por ejemplo `proyecto_general-bridge_9921-1`) y `/api/health` del backend responde la base de esa rama.
4. Apagar **solo** el Compose viejo de ese TCP (`docker compose down` en la carpeta vieja). Los otros ocho siguen. **Desactivar** en el manejador no toca ese Compose: apaga solo backend, puente, serial y Ztrack de ese TCP dentro de `proyecto_general`.
5. **Activar.** El manejador no enciende el profile si el TCP, el serial, el backend o el bridge los publica un contenedor que no es `proyecto_general-<servicio>_<tcp>-1`. Si están libres, o si ya son de este proyecto, hace `docker compose --profile <tcp> up -d` de ese backend, puente, serial y Ztrack.
6. Entrar al serial de ese puerto y ver una trama conocida. `curl` a su backend tiene que decir la base de esa rama.

Orden: USA 9913, gasificado 9916, madurador 9918, USA 9921, TK 9915, Starcool 9914, carne 9912, SAASA 9911, pollo 9910.

Un TCP nuevo, del mismo tipo que 9921, se crea con **Crear TCP genérico**. Toma el código de `perfiles/usa_9921`, le asigna el siguiente TCP libre (desde 9922), serial/backend/bridge desde K=3 (19603 / 19703 / 19803) y un Ztrack libre. Queda apagado hasta **Activar**. Su base `test_4g_<tcp>` nace vacía: no hay Mongo vieja que copiar.

Los volúmenes viejos no se borran esa semana. Si el serial nuevo no cuadra, se baja ese profile y se vuelve a levantar el Compose viejo.

Detalle de un dump a mano, el mismo que usa el manejador:

En el servidor, por cada Mongo vieja, anotar el conteo y sacar el archivo. El inventario de octubre 2026 no se usa: hay que medirlo el día del corte.

```bash
docker exec <contenedor-mongo-viejo> mongosh --quiet --eval '
  const n = "test_4g_9915";
  const d = db.getSiblingDB(n);
  print(n, "messages", d.messages.countDocuments(),
        "sessions", d.sessions.countDocuments());
'
docker exec <contenedor-mongo-viejo> mongodump \
  --db test_4g_9915 --archive=/tmp/test_4g_9915.archive
docker cp <contenedor-mongo-viejo>:/tmp/test_4g_9915.archive ./dump/
```

Bases: `test_4g`, `test_4g_9911`, `test_4g_9912`, `test_4g_9913`, `test_4g_9914`, `test_4g_9915`, `test_4g_9916`, `test_4g_9917`, `test_4g_9921`.

Restaurar en la Mongo nueva, mismo nombre, por `docker cp` y `docker exec … mongorestore`. El servicio de ese puerto solo se enciende si el conteo de `messages` coincide, y también el de `saasa_envios`, `starcool_envios`, `client_users` o `tk_intervals` cuando esa base los tenga.

Corte de un TCP cada vez. `docker compose down` en la carpeta vieja de ese puerto, nunca un down de todos.

1. USA 9913, gasificado 9916, madurador 9918.
2. USA 9921.
3. TK 9915, para no perder los intervalos por IMEI.
4. Starcool 9914 y carne 9912.
5. SAASA 9911.
6. Pollo 9910 al final.

Comprobación de ese puerto:

```bash
curl -sS http://127.0.0.1:<backend>/api/health
ss -lnt | grep <tcp>
```

`health.db` tiene que ser la base de esa rama. Un equipo que ya hablaba por ese TCP tiene que volver a verse en el mismo serial. Si la base no coincide, se apaga el servicio nuevo y se levanta otra vez el Compose viejo.

Los volúmenes `mongo_data*` viejos no se borran esa semana. Son la vuelta atrás.

Cuando los nueve ya leen de la Mongo única, el manejador puede listar los nueve puertos con su conteo y su última trama. Esa es la consulta del proyecto. Cada trama se sigue leyendo en el serial de su puerto, no en una mezcla.

## 7. Qué queda fuera de este corte

- Un solo proceso Python escuchando los nueve TCP. Los pollers de SAASA, Starcool, TK y el portal de pollo siguen en el backend de su perfil, dentro de este Compose.
- Juntar `d02`/`d03` de TK con `d1`/`d2` de carne.
- Reenviar tramas ya guardadas.
- Volver a desplegar las nueve ramas. Después del corte sus Compose quedan apagados. El código que corren ya está en `perfiles/`.
- Publicar Mongo en 27017 o en cualquier puerto del host.
