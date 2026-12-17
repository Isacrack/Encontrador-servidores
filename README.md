# mctracker — Encontrador de servidores y jugadores de Minecraft

**Versión 0.9.1** · Python 3.11+ · SQLite · CLI + API/Web local

**Novedades en 0.9.1**: **avisos claros cuando un servidor oculta la lista de jugadores** 🙈.
Si un servidor grande (Hypixel, CubeCraft…) responde al ping y publica cuánta gente hay pero
no sus nombres (`players.sample` vacío), mctracker ya no deja un «no encontrado» a medias:
`find` lo explica (con el aviso de qué servidores lo ocultan y por qué no es un fallo de la
herramienta), `scan`/`world` lo dicen en el resumen, `check` añade la nota al panel y la web
muestra el aviso completo. Si no hay ningún servidor con lista oculta, `find` recuerda que
Hypixel/CubeCraft lo hacen a propósito y sugiere `mctracker check mc.hypixel.net`. El JSON
`find --json` no cambia (el aviso va a stderr); `/api/players/search` añade
`hidden_sample_note` y `not_found_hint`, `/api/players/{nombre}` añade `hidden_servers`, y
`scan --json`/`check --json`/`world --json` incluyen `hidden_sample_note` y `sample_hidden`.
Se mantiene todo lo de 0.9.0 (Minehut, ServerBuddy, CCL, BreakBlocks, TLS caducado opt-in,
protocolo 778 y recuento online/offline del mundo).

🌐 **Página web (GitHub Pages)**: <https://isacrack.github.io/mctracker/> — incluye la explicación
fácil para alguien de 10 años, guía paso a paso, comandos, API y FAQ.

Herramienta local en **Python** que monitoriza una lista de servidores de **Minecraft Java Edition**
usando el protocolo **Server List Ping (SLP)**, guarda en **SQLite** qué jugadores están conectados
en cada momento y permite **buscar el historial de cualquier jugador** (por ejemplo `Bobycraft`)
desde la terminal o desde una pequeña web local.

- Ingesta de servidores desde `servers.txt` (puertos personalizados, etiquetas, comentarios, IPv6, SRV).
- Consulta **asíncrona en paralelo** con límite de concurrencia y timeout configurable.
- Extrae estado online/offline, `players.online/max`, `players.sample` (nombre + UUID), versión, MOTD y latencia.
- SQLite con tres tablas: `servers`, `players` y `sightings` (una fila por visita; si el jugador sigue
  en el servidor en el siguiente escaneo se actualiza `last_seen`, sin duplicar filas).
- CLI (`mctracker`) + API/Web local (FastAPI) para buscar jugadores y ver servidores.
- Gestión de errores: timeouts, DNS inexistente, conexiones rechazadas, servidores que ocultan la
  lista de jugadores (`sample` vacío o ausente), respuestas basura…

> **Nota honesta sobre `players.sample`**: los servidores grandes (Hypixel, CubeCraft…) suelen
> ocultar o falsear la lista de jugadores por privacidad/anti-bot. La herramienta registra
> `players_online` siempre, pero solo guarda nombres cuando el servidor los publica de verdad
> (servidores vanilla, comunidades pequeñas, servidores con plugins que dejan la muestra visible…).
> En `servers.txt` hay ejemplos; lo suyo es poner tus servidores habituales.
>
> **Caso Hypixel (comprobado en vivo)**: `mc.hypixel.net` responde online (~27 000/200 000,
> versión «Requires MC 1.8 / 1.21») pero envía `players.sample: []`, así que **ningún nombre
> aparece** en `mctracker find`, por mucho que estés conectado con tu cuenta premium. No es un
> fallo de mctracker ni del protocolo: Hypixel no publica quién está dentro en el Server List Ping.
> `mctracker check mc.hypixel.net` lo muestra como «el servidor oculta la lista de jugadores».
> Si tienes clave propia de la API de Hypixel (`developer.hypixel.net`), `GET
> https://api.hypixel.net/v2/status?uuid=<uuid>` con la cabecera `API-Key` indica si *tu* cuenta
> está online y en qué `gameType` (depende de tu ajuste de privacidad en `/settings`); mctracker no
> la usa porque necesita tu clave y no da la lista de un lobby.

---

## 1. Estructura del proyecto

```
mctracker/
├── mctracker/
│   ├── __init__.py          # versión del paquete
│   ├── __main__.py          # python -m mctracker
│   ├── cli.py               # CLI (Typer + Rich): scan, find, servers, players, stats, check, serve…
│   ├── config.py            # Settings (CLI > variables MCTRACKER_* > valores por defecto)
│   ├── models.py            # dataclasses compartidas (ServerTarget, StatusSnapshot, ScanResult…)
│   ├── servers_file.py      # parser de servers.txt (puertos, etiquetas, IPv6, errores por línea)
│   ├── normalize.py         # limpieza de nombres/UUID y filtrado de "muestras" publicitarias
│   ├── slp_raw.py           # cliente SLP propio (asyncio) + parser del JSON de estado
│   ├── checker.py           # consulta asíncrona: DNS/SRV, mcstatus + fallback, clasificación de errores
│   ├── database.py          # SQLite (aiosqlite): esquema, registro de escaneos, búsquedas
│   ├── scanner.py           # ciclo de escaneo, modo vigilancia (--watch) y resumen
│   ├── formatting.py        # fechas/duraciones legibles
│   ├── menu.py              # menú interactivo (el ejecutable lo abre sin argumentos)
│   ├── httpclient.py        # descargas HTTP(S) con urllib (catálogos, sin dependencias)
│   ├── catalog.py           # catálogos públicos: fuentes, normalización y paginación
│   ├── discovery.py         # descubrir servidores y escribir discovered.txt
│   └── web/
│       ├── __init__.py
│       ├── app.py           # API REST + sirve la web (FastAPI)
│       └── static/
│           └── index.html   # interfaz web local (HTML+JS sin dependencias)
├── tests/                   # suite de pytest (servidores SLP falsos locales, sin red)
│   ├── slp_fakes.py
│   ├── test_servers_file.py
│   ├── test_normalize.py
│   ├── test_slp_protocol.py
│   ├── test_database.py
│   ├── test_scanner.py
│   ├── test_world.py       # catálogos, discover y búsqueda en todo el mundo
│   └── test_cli.py
├── docs/
│   └── index.html           # página de GitHub Pages (autocontenida, sin dependencias)
├── scripts/
│   ├── sync_version.py      # sincroniza la versión: paquete ↔ pyproject.toml ↔ README ↔ docs
│   ├── check_docs.py        # valida docs/index.html (versión, secciones, sin recursos externos)
│   ├── build_exe.py         # construye el ejecutable con PyInstaller (Mctracker-<versión>-<SO>)
│   ├── exe_entry.py         # punto de entrada del ejecutable
│   ├── smoke_exe.py         # prueba de humo del ejecutable (servidor SLP falso)
│   ├── publish_release.sh   # crea la Release y sube los ejecutables
│   └── ci_run.py            # ejecuta comandos en CI y publica la salida como anotación si falla
├── .github/workflows/
│   ├── pages.yml            # publica docs/ en GitHub Pages al hacer push a main
│   └── release.yml          # construye y publica los ejecutables de Windows y macOS
├── .githooks/
│   └── pre-commit           # hook opcional que ejecuta sync_version.py y check_docs.py
├── servers.txt              # ejemplo de lista de servidores
├── requirements.txt         # dependencias de ejecución
├── pyproject.toml           # empaquetado + entrypoint `mctracker`
├── .gitignore               # ignora data/, .venv/, *.db…
└── README.md
```

La base de datos se crea en `data/mctracker.db` (ignorada por git).

---

## 2. Instalación paso a paso

### 2.1 Sin instalar Python: ejecutable para Windows y macOS (Releases)

Cada versión se publica como **Release de GitHub** con ejecutables autocontenidos (llevan Python
y todo lo necesario dentro; no hace falta instalar nada más):

**<https://github.com/Isacrack/mctracker/releases/latest>**

| Sistema | Archivo | Cómo usarlo |
| --- | --- | --- |
| Windows | `Mctracker-<versión>-Windows.exe` | Doble clic → menú interactivo (sin escribir comandos) |
| macOS (Apple Silicon: M1–M4) | `Mctracker-<versión>-Mac.zip` | Descomprimir, `chmod +x Mctracker-<versión>-Mac` y abrir (sin argumentos sale el menú) |
| macOS (Intel) | `Mctracker-<versión>-MacIntel.zip` | Descomprimir, `chmod +x Mctracker-<versión>-MacIntel` y abrir (sin argumentos sale el menú) |

Los nombres llevan las tres partes separadas por guiones: nombre, versión y sistema operativo
(p. ej. `Mctracker-0.9.0-Windows.exe`, `Mctracker-0.9.0-Mac.zip`). Se construyen en Windows y macOS
de verdad con PyInstaller mediante `.github/workflows/release.yml` (Actions → **Publicar
ejecutables (Release)** → *Run workflow*), que además prueba cada ejecutable con un servidor SLP
falso antes de publicarlo.

**Menú interactivo dentro del ejecutable** (`mctracker/menu.py`): al abrirlo sin argumentos aparece
una lista numerada; eliges un número, pulsas Enter y, al terminar, vuelve al menú. En Windows la
ventana espera a que pulses Enter antes de cerrarse.

| Opción | Qué hace |
| --- | --- |
| `1` Inicializar | Crea la base de datos y un `servers.txt` de ejemplo |
| `2` Escanear una vez | Consulta ahora los servidores de `servers.txt` |
| `3` Vigilar (cada 2 min) | Escanea cada 2 minutos hasta `Ctrl+C` |
| `4` Buscar jugador | Pide nombres (separados por comas o espacios) y busca con historial |
| `5` Ver servidores | Lista los servidores y su último estado |
| `6` Ver jugadores | Lista los jugadores conocidos |
| `7` Resumen | Estadísticas generales |
| `8` Abrir la web local | Levanta la web/API en `http://127.0.0.1:8000` y abre el navegador |
| `9` Consultar un servidor | Pide `host[:puerto]` y lo consulta |
| `10` Buscar en todo el mundo | Descarga los catálogos (hasta 100 000 servidores) y busca un jugador en todos |
| `0` Salir | Cierra el menú |

El menú también está disponible en la CLI: `mctracker menu` (y respeta `--db`/`--servers`).

> En macOS el ejecutable no está firmado: si Gatekeeper lo bloquea, clic derecho → **Abrir**, o
> `xattr -dr com.apple.quarantine Mctracker-0.9.0-Mac`.
>
> Todos los comandos siguen funcionando escribiéndolos (mismos subcomandos y opciones que
> `mctracker`). El archivo de datos se crea en el directorio donde lo lances (`data/mctracker.db` y
> `servers.txt`).

### 2.2 Con Python (todas las plataformas)

Requisitos: **Python 3.11 o superior** (mcstatus 15 y typer lo exigen) y conexión a internet
para instalar dependencias. En Linux/macOS:

```bash
# 1) Clonar (si no lo tienes ya) y entrar en la carpeta
git clone https://github.com/Isacrack/mctracker.git
cd mctracker

# 2) Crear y activar un entorno virtual
python3 -m venv .venv
source .venv/bin/activate            # Windows PowerShell: .venv\Scripts\Activate.ps1

# 3) Instalar dependencias
pip install -r requirements.txt
pip install -e .                     # registra el comando `mctracker`

# 4) (Opcional) preparar la carpeta data/ y un servers.txt de ejemplo
mctracker init
```

Si prefieres no instalar el paquete, todos los comandos funcionan igual con
`python -m mctracker ...` (desde la raíz del proyecto).

Comprobar que todo está bien:

```bash
mctracker --version                  # mctracker 0.9.1
mctracker --help
```

> En Windows, si `python3` no existe usa `python` / `py -3.11` para crear el entorno.

---

## 3. Uso: escanear y buscar

### 3.1 Configurar `servers.txt`

Un servidor por línea. Formatos admitidos:

```text
mc.hypixel.net                      # dominio, puerto 25565 (usa registro SRV si existe)
play.ejemplo.net:25570              # puerto personalizado
Mi Servidor | 10.0.0.20:25570       # etiqueta | dirección   (o "dirección | etiqueta")
[::1]:25565                         # IPv6 con puerto
play.pika-network.net # comentario  # comentario al final
# las líneas que empiezan por # se ignoran
```

Las líneas inválidas no abortan el escaneo: se avisa por stderr con su número de línea.

### 3.2 Escanear

```bash
# Un único escaneo
mctracker scan

# Modo vigilancia: repite cada 2 minutos (120 s) hasta Ctrl+C
mctracker scan --watch
mctracker scan --watch --interval 120
mctracker scan --watch --interval 120 --cycles 10     # 10 ciclos y termina

# Opciones útiles (van antes o después del subcomando)
mctracker --db data/mctracker.db --servers servers.txt --timeout 5 --concurrency 5 scan
mctracker scan --once --json                          # salida JSON (para scripts)
mctracker scan --once --quiet                         # solo la línea de resumen
```

`servers.txt` se relee en cada ciclo: puedes añadir o quitar servidores sin reiniciar el proceso.

### 3.3 Buscar jugadores (uno o varios)

```bash
mctracker find Bobycraft                       # un jugador: nombre exacto (sin distinguir mayúsculas) o UUID
mctracker find Bobycraft --history             # añade el desglose de cada visita (sesiones)
mctracker find bob --partial                   # coincidencias parciales del nombre
mctracker find Bobycraft --json                # salida JSON
mctracker find 069a79f4-44e9-4726-a5be-fca90e38aaf5   # búsqueda por UUID

# Varios jugadores a la vez (por espacios o por comas)
mctracker find Bobycraft OtroJugador
mctracker find Bobycraft,OtroJugador
mctracker find Bobycraft,OtroJugador,Nadie --partial --history
mctracker find Bobycraft,OtroJugador --json    # una entrada por término buscado
```

La salida indica para cada jugador si está **conectado ahora** (y en qué servidor), sus servidores
con primera/última vez, duración total, número de visitas y sesiones (`--history`). Los términos no
encontrados se listan al final; si algún servidor monitorizado oculta la lista de jugadores
(`sample_hidden`) se avisa de cuáles son y de que ahí no se puede confirmar quién está conectado
(Hypixel, CubeCraft… lo hacen a propósito; no es un fallo de mctracker). Si ninguno la oculta, se
recuerda igualmente el caso de los servidores grandes y se sugiere
`mctracker check mc.hypixel.net`. Con `--json`, el aviso va a stderr para no ensuciar el JSON.
Código de salida: `0` si al menos un término se encontró, `1` si ninguno.

Salida típica:

```
╭─ Jugador ─────────────────────────────────────────────────────────────────────────────────╮
│ Bobycraft  uuid: 069a79f4-44e9-4726-a5be-fca90e38aaf5  ● conectado ahora en 2 servidor(es) │
╰───────────────────────────────────────────────────────────────────────────────────────────╯
Conectado ahora en: Servidor B (127.0.0.1:34141) · Servidor A (127.0.0.1:46813)
Primera vez visto: 2026-12-16 21:12 (hace 2 min) · Última vez: 2026-12-16 21:12 (hace 1 min)
  · Duración total: 4 min · Visitas: 2 · Servidores: 2
Servidores donde ha sido visto
 Servidor    Primera vez       Última vez        Duración total  Visitas  Estado
 Servidor B  2026-12-16 21:12  2026-12-16 21:12  2 s                   1  conectado ahora
 Servidor A  2026-12-16 20:50  2026-12-16 21:12  4 min                 1  —
```

Formato JSON:

- Un solo término: lista plana de jugadores (compatible con versiones anteriores).
- Varios términos: lista de entradas `{"query", "found", "online_now", "players": [...]}` en el orden
  de búsqueda, incluidas las no encontradas. Cada jugador incluye `online_now`, `online_servers`,
  `servers_count`, `visits`, `total_seconds` y `sightings` (cada uno con `total_seconds` y `sessions`).

Ejemplo de lo que se ve cuando el servidor oculta la lista (p. ej. Hypixel):

```
No se ha encontrado a MiCuenta en la base de datos.
Prueba con --partial para buscar nombres que contengan ese texto.
Aviso: 1 servidor(es) ocultan la lista de jugadores (Hypixel (mc.hypixel.net:25565)):
en ellos no se puede confirmar si alguien está conectado. Los servidores grandes
(Hypixel, CubeCraft…) ocultan la lista de jugadores a propósito: responden al ping y
dicen cuánta gente hay, pero no quién está dentro. Ahí no se pueden ver nombres por
Server List Ping (no es un fallo de mctracker); para encontrar a alguien por nombre
hace falta un servidor que publique la lista (vanilla, comunidad pequeña o mediana,
Minehut o uno propio).
```

### 3.4 Otros comandos

```bash
mctracker servers                     # servidores registrados y su último estado
mctracker players --search bob        # jugadores conocidos (filtro parcial opcional)
mctracker server 127.0.0.1:44201      # jugadores vistos en un servidor concreto
mctracker stats                       # resumen: servidores, jugadores, avistamientos
mctracker check play.ejemplo.net      # consulta puntual de un servidor (sin tocar servers.txt)
mctracker check play.ejemplo.net --save   # …y lo guarda en la BD
mctracker menu                         # menú interactivo (lo mismo que el ejecutable sin argumentos)
mctracker sources                      # catálogos públicos de servidores disponibles
mctracker discover                     # descarga TODOS los servidores de los catálogos → discovered.txt
mctracker world Bobycraft              # busca a Bobycraft en todo el mundo (hasta 100 000 servidores)
```

Todos aceptan `--json`. Las fechas salen en hora local; usa `--utc` para UTC.

### 3.5 Buscar en TODO el mundo (100 000 servidores)

El comando estrella: **`mctracker world JUGADOR`** descarga los catálogos públicos de servidores
Minecraft Java (listas de directorios y el catálogo agregado `ccl-server-catalog` de GitHub),
se queda con hasta **100 000 servidores** (el máximo por defecto) y los consulta todos con
Server List Ping, 100 a la vez, guardando los resultados en la base de datos.

```bash
mctracker world Bobycraft                    # ¿en qué servidores del mundo está o ha estado?
mctracker world Bobycraft --partial          # nombres que contengan «Bobycraft»
mctracker world --name Bobycraft,Otro        # varios jugadores a la vez
mctracker world Bobycraft --limit 100000     # tope de servidores a recorrer (por defecto 100 000)
mctracker world Bobycraft --source ccl       # solo un catálogo (mira `mctracker sources`)
mctracker world Bobycraft --watch            # repite cada 2 min (modo vigilancia mundial)
mctracker world Bobycraft --no-refresh       # reutiliza discovered.txt sin volver a descargar
mctracker world Bobycraft --concurrency 200 --query-timeout 2   # más rápido / menos espera
mctracker world Bobycraft --full --limit 100000   # + barrido de todo el espacio IPv4 público
mctracker world Bobycraft --json             # salida JSON
```

Cómo funciona, paso a paso:

1. **Descargar** (`mctracker discover`): recorre los catálogos públicos (ver tabla más abajo),
   normaliza las direcciones (descarta IPs privadas, puertos imposibles y nombres inválidos) y
   elimina repetidos. El resultado se guarda en `discovered.txt` (mismo formato que `servers.txt`,
   junto a tu `servers.txt`).
2. **Consultar** (`world` o `scan --servers discovered.txt`): Server List Ping a cada servidor con
   **100 consultas simultáneas** y 3 s de espera por servidor (los catálogos no incluyen la lista
   de jugadores: hay que preguntar a cada servidor). Se guarda **en lotes** (una transacción cada
   200 resultados), así que no acumula decenas de miles de resultados en memoria.
3. **Buscar**: al terminar, `world` busca los nombres en la base de datos y te dice en qué
   servidores han estado (con barra de progreso y cuántos van online).

#### Escáneres globales (estilo *slowstack*)

Los directorios solo tienen los servidores que alguien ha apuntado. Los **escáneres globales**
hacen otra cosa: barren todo el espacio IPv4 (puerto 25565 y otros) buscando servidores de
Minecraft, así que encuentran **también servidores privados** que no aparecen en ninguna lista
(es lo que hace *slowstack*, el proyecto del vídeo de Bobicraft). mctracker consulta sus APIs
públicas de descubrimiento:

| Fuente | Qué es | Id | Clave |
| --- | --- | --- | --- |
| Cornbread | Escáner IPv4 (masscan + SLP), API pública, servidores en puertos no habituales | `cornbread` | no |
| MineScan | Escáner IPv4, API pública de muestra aleatoria | `minescan` | no |
| Slowstack | Escáner IPv4 (el del vídeo), API REST paginada | `slowstack` | `MCTRACKER_SLOWSTACK_KEY` |
| BreakBlocks | Minecraft Server Seeker v2, escáner + REST | `breakblocks` | `MCTRACKER_BREAKBLOCKS_KEY` (opcional) |
| MCScans | Base de datos global (pausada; devuelve 521 a veces) | `mcscans` | no |
| Minehut | Red de servidores gratuitos modernos (1.21 / 26.x): `<nombre>.minehut.gg` | `minehut` | no |
| ServerBuddy | Directorio Java (~5 000 servidores) con estado y versión | `serverbuddy` | no |

```bash
mctracker discover --source scanners            # solo escáneres globales
mctracker discover --source hosting             # servidores de hosts gratuitos (Minehut)
mctracker world Bobycraft --source minehut      # buscar solo en los Minehut
mctracker discover --source scanners,ccl        # escáneres + directorios
MCTRACKER_SLOWSTACK_KEY=tu_clave mctracker world Bobycraft   # incluye slowstack
mctracker discover --full --limit 100000        # barrer tú mismo todo el espacio IPv4 público
```

**`--full` (barrido IPv4 propio)**: genera direcciones `ip:25565` para todo el espacio IPv4
público (excluye LAN, loopback, multicast, rangos reservados: quedan ~3 691 626 497 IPs) y las
añade a la lista mundial. Con `--limit 100000` coge las primeras 100 000; sin `--limit` serían
~3 700 millones (avisa y no es práctico: el propio *slowstack* usa servidores dedicados con
millones de paquetes SYN por segundo). Tú mismo puedes barrer un rango: `mctracker discover
--range 20.0.0.0/16 --limit 65536`.

> **Lo que dan las APIs**: las APIs públicas de los escáneres **no** entregan su base entera:
> Cornbread y MineScan dan muestras aleatorias (cada llamada trae servidores distintos; con
> `--limit` se piden las necesarias y se quitan repetidos), Slowstack y BreakBlocks páginas
> (con clave) y MCScans su catálogo paginado. Por eso `discover --source scanners --limit 100000`
> reúne todo lo que esas APIs permiten y `--full` permite ir más allá barriendo IPv4.
>
> **Certificados caducados**: a diciembre de 2026 varios directorios
> (`minecraft-java-servers.com`, `mcsrvlist.com`, `cloudclient.gg`) tienen el certificado
> HTTPS caducado. Para no quedarse sin ellos, `mctracker` reintenta la descarga aceptando el
> certificado **solo** en lecturas públicas (sin claves ni cabeceras propias) y avisa en la
> línea de esa fuente: `certificado HTTPS caducado (leído sin verificar)`. Si prefieres
> seguridad estricta, define `MCTRACKER_TLS_STRICT=1` y esas fuentes se omitirán con error.
> Al revés, `MCTRACKER_TLS_INSECURE=1` acepta el certificado desde el primer intento.
>
> **Aternos y otros hosts gratuitos**: Aternos **no** tiene ninguna API pública que liste sus
> servidores: cada servidor es `algo.aternos.me`, lo crea un usuario con un nombre cualquiera
> y solo existe mientras su dueño lo enciende. No hay forma de enumerarlos, así que no se
> pueden añadir automáticamente: si conoces alguno, ponlo en `servers.txt` o pásalo con
> `mctracker discover --from-file mis_aternos.txt`. Los hosts que **sí** publican su listado
> (Minehut) entran solos con `--source hosting` / `--source all`.
>
> **Privacidad y respeto**: los escáneres globales indexan servidores privados; mctracker solo
> lee la información pública del *Server List Ping* (nombre, MOTD, versión, jugadores online,
> muestra) y no entra a jugar ni intenta autenticarse. Usa `--concurrency` moderado (100 por
> defecto) y no lances barridos IPv4 grandes contra redes ajenas.

| Catálogo | Qué es | Id |
| --- | --- | --- |
| CCL Server Catalog | Agregado diario en GitHub de 7 directorios (~4 500 servidores) | `ccl` |
| ServerBuddy | Directorio Java (~5 000 servidores, 100 por página) | `serverbuddy` |
| minecraft-java-servers.com | Directorio grande (~4 000 servidores, 8 páginas de 500) | `minecraft-java-servers` |
| minecraftserve.rs | Directorio Java | `minecraftservers` |
| mcsrvlist.com | Directorio Java | `mcsrvlist` |
| minecraftserver.id | Directorio Java y cross-play | `msid` |
| anyserver.pro | Directorio Java | `anyserver` |
| cloudclient.gg | Lista de servidores | `cloudclient` |
| msl.appahouse.com | MC Server List | `msl` |

`--source` acepta `all` (todo, por defecto), `scanners` (solo escáneres globales), `hosting`
(servidores de hosts gratuitos: Minehut), `directorios` (solo directorios), un id o varios
separados por comas. También puedes añadir tus propios ficheros (`--from-file
mi_servers.txt`), generar direcciones de un rango (`mctracker discover --range 20.0.0.0/16
--limit 65536`) o barrer todo el espacio IPv4 (`mctracker discover --full --limit 100000`).

> **Límites reales**: los catálogos públicos que existen hoy suman unos **pocos miles** de
> servidores listados (no hay ninguna lista pública con "todos los servidores del mundo": nadie
> puede escanear los 3 700 millones de IPv4 enteros ni hay un registro oficial). Con `--limit
> 100000` el programa recorre **todo lo que encuentre** hasta ese tope: si hay 5 000, consulta
> 5 000. Ampliar la lista es tan fácil como añadir catálogos en `mctracker/catalog.py` o pasar
> tus ficheros con `--from-file`.
>
> **Tiempo orientativo**: 5 000 servidores a 3 s y 100 a la vez ≈ 2–4 minutos; 100 000 (si
> llegaran a existir) ≈ 1 hora. Los servidores que no responden se agotan por timeout; los que
> rechazan la conexión terminan al instante.
>
> **Respeto**: usa valores razonables de `--concurrency` (100 por defecto) y no lances `--watch`
> en bucle contra miles de servidores constantemente; los catálogos tienen límites de peticiones
> (por eso `discover` descarga cada catálogo una vez y reutiliza `discovered.txt` con
> `--no-refresh`).
>
> **Varios jugadores**: `world` acepta nombres y UUID. Igual que `find`, los servidores grandes
> suelen **ocultar la lista de jugadores** (solo dicen cuántos hay), así que un jugador puede
> estar conectado en uno de ellos sin que se pueda ver su nombre.

### 3.6 Web / API local

```bash
# Solo consulta (la BD debe tener datos de algún `scan`)
mctracker serve --port 8000
# …y además escanea en segundo plano cada --interval segundos
mctracker serve --port 8000 --scan --interval 120
```

Abre <http://127.0.0.1:8000>: tiene buscador de jugadores (escribe uno o varios separados por comas,
p. ej. `Bobycraft, Jugador2`; con coincidencia parcial y sesiones), lista de servidores con su estado
y lista de jugadores. Con varios términos muestra un resumen (buscados / encontrados / conectados
ahora / no encontrados), los resultados agrupados por jugador y servidor, y un aviso si hay
servidores con la lista de jugadores oculta. La API REST está en `/docs` (Swagger).

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/api/players/search?names=a,b&partial=&history=` | Varios jugadores a la vez (separados por comas) |
| GET | `/api/players/{nombre}?partial=&history=` | Historial de un jugador (nombre o UUID) |
| GET | `/api/players?search=&limit=&offset=` | Lista de jugadores conocidos |
| GET | `/api/servers` | Servidores y último estado |
| GET | `/api/servers/{address}/players` | Jugadores vistos en un servidor |
| GET | `/api/stats` | Resumen global |
| POST | `/api/scan` | Lanza un ciclo de escaneo bajo demanda |
| GET | `/api/health` | Estado del servicio |

`/api/players/search` devuelve `queries`, `found`, `found_players`, `not_found`, `online_players`
(jugadores conectados ahora y en qué servidores), `hidden_servers` (servidores que ocultan la lista),
`hidden_sample_note` (explicación si los hay), `not_found_hint` (recordatorio Hypixel/CubeCraft si
hay términos no encontrados y nadie oculta la lista) y `results` (una entrada
`{query, found, online_now, players}` por término, en el orden pedido).
`/api/players/{nombre}` incluye además `hidden_servers` para que la web pueda avisar; `scan --json`,
`check --json` y `world --json` añaden `sample_hidden`/`hidden_sample_note`.

> Para exponerlo fuera de tu máquina usa `--host 0.0.0.0` con cuidado (no hay autenticación).

---

## 4. Base de datos

SQLite en `data/mctracker.db` (WAL). Fechas como enteros Unix (segundos, UTC).

```sql
-- Servidores (uno por dirección única)
CREATE TABLE servers (
    id INTEGER PRIMARY KEY, address TEXT UNIQUE, host TEXT, port INTEGER, label TEXT,
    first_seen_at INTEGER, last_scan_at INTEGER, last_online INTEGER, last_error TEXT,
    players_online INTEGER, players_max INTEGER, version TEXT, motd TEXT, latency_ms REAL,
    last_sample_at INTEGER, sample_hidden INTEGER
);

-- Jugadores (identidad por UUID; si el servidor no lo da, por nombre en minúsculas)
CREATE TABLE players (
    id INTEGER PRIMARY KEY, name TEXT, name_key TEXT UNIQUE, uuid TEXT,
    first_seen INTEGER, last_seen INTEGER
);

-- Avistamientos: una fila por visita (player_id, server_id, first_seen, last_seen)
CREATE TABLE sightings (
    id INTEGER PRIMARY KEY,
    player_id INTEGER REFERENCES players(id),
    server_id INTEGER REFERENCES servers(id),
    first_seen INTEGER, last_seen INTEGER
);
```

Reglas de actualización:

- Si un jugador aparece en escaneos consecutivos del mismo servidor, se **actualiza `last_seen`**
  de la misma fila de `sightings` (no se duplica).
- Si desaparece y vuelve más tarde (o entre medias hubo un escaneo fallido, una lista oculta, o un
  hueco de más de 1 h / 5 intervalos), se **abre una fila nueva** = nueva visita. Así el historial
  distingue visitas y `mctracker find --history` muestra cada sesión con su duración.
- `mctracker find A,B` busca en la base de datos local (los jugadores que ya haya visto en tus
  servidores monitorizados); no consulta servidores nuevos en ese momento: para eso está `scan`.
- Los servidores que ocultan la lista (`sample` ausente/vacío con `players.online > 0`) se marcan
  con `sample_hidden = 1` y **no tocan** los avistamientos; sí actualizan `players_online/max`.
- Un `sample` con nombres con códigos de color `§`, UUID nulo/inválido o entradas raras se filtra
  (es publicidad que algunos servidores meten en la lista).

Consultar a mano:

```bash
sqlite3 data/mctracker.db "SELECT name, uuid FROM players ORDER BY last_seen DESC LIMIT 10;"
sqlite3 data/mctracker.db "SELECT p.name, s.address, s.first_seen, s.last_seen FROM sightings s JOIN players p ON p.id=s.player_id JOIN servers s ON s.id=s.server_id;"
```

---

## 5. Configuración y límites

Opciones globales (o variables de entorno):

| Opción CLI | Variable | Defecto | Uso |
|---|---|---|---|
| `--db PATH` | `MCTRACKER_DB` | `data/mctracker.db` | Base de datos SQLite |
| `--servers PATH` | `MCTRACKER_SERVERS` | `servers.txt` | Lista de servidores |
| `--timeout SEG` | `MCTRACKER_TIMEOUT` | `5` | Presupuesto total por consulta (DNS + conexión + respuesta) |
| `--concurrency N` | `MCTRACKER_CONCURRENCY` | `5` | Máximo de consultas simultáneas (bájalo si tu red es doméstica) |
| `--interval SEG` | `MCTRACKER_INTERVAL` | `120` | Periodicidad de `scan --watch` / `serve --scan` |
| `--utc` | — | hora local | Mostrar fechas en UTC |
| — | `MCTRACKER_SRV` | `1` | `0` desactiva la consulta de registros SRV (`_minecraft._tcp`) |

Detalles de robustez:

- **Concurrencia**: semáforo `asyncio` con `--concurrency` workers; nunca se abren más conexiones que ese límite.
- **Timeout**: un único `deadline` por servidor; la resolución DNS también va con `dnspython` asíncrono y
  acotada (un dominio inexistente falla como `dns` en décimas de segundo, sin colgarse en `getaddrinfo`).
- **SRV**: si el host no lleva puerto explícito y existe `_minecraft._tcp.<host>`, se conecta al destino
  del SRV enviando el nombre original en el handshake (como el cliente de Minecraft).
- **Dos clientes**: `mcstatus` (principal) y un cliente SLP propio en `slp_raw.py` como alternativa si
  `mcstatus` no entiende una respuesta rara o hay redirección SRV/DNS; si el `sample` viene con basura,
  se sanea en `normalize.py`.
- **Errores clasificados**: `timeout`, `refused`, `reset`, `closed` (cerró sin responder al SLP),
  `dns`, `protocol` (respuesta inválida), `unknown`. Un fallo nunca detiene el escaneo ni la web.
- **Búsquedas**: sin distinguir mayúsculas, por nombre exacto, parcial (`--partial`) o UUID; los
  comodines `%`/`_` se escapan. El "conectado ahora" caduca a los 30 min sin escaneo.

---

## 6. Tests

```bash
pip install pytest pytest-asyncio httpx
pytest -q
```

Los tests levantan servidores SLP falsos en `127.0.0.1` (no necesitan internet) y cubren: parser de
`servers.txt`, normalización, protocolo SLP (VarInt, JSON, timeouts, basura, lista oculta), base de
datos (actualización sin duplicar, nuevas visitas, huecos, UUID/nombre, concurrencia), escáner
(concurrencia, relectura de `servers.txt`, ciclos), CLI/API (comandos `scan`, `find`, `servers`,
`players`, `stats`, `check` y endpoints REST) y la sincronización de la versión entre paquete,
`pyproject.toml` y este README.

### 6.1 Actualizar la versión (siempre sincronizada)

La fuente de verdad es `__version__` en `mctracker/__init__.py`; el README (línea **Versión** y
**Novedades en**), `pyproject.toml` y la página de `docs/index.html` se actualizan con un solo comando
(el hook de `.githooks/pre-commit` también ejecuta `scripts/check_docs.py --fix`):

```bash
python scripts/sync_version.py --bump patch    # sube el último número de la versión (o minor / major)
python scripts/sync_version.py --set 1.0.0     # fija una versión concreta
python scripts/sync_version.py                 # solo sincroniza README y pyproject con el paquete
python scripts/sync_version.py --check         # comprueba que todo coincide (sale con 1 si no)
```

Para que se aplique **automáticamente en cada commit**, activa el hook una vez por clon:

```bash
git config core.hooksPath .githooks
```

(El test `tests/test_version.py` falla si el README y `pyproject.toml` no muestran la misma versión
que el paquete, así que un despiste se detecta al pasar los tests.)

---

## 7. Problemas frecuentes

- **`mcstatus` no está instalado / quiero ejecutar sin él**: la herramienta usa su cliente SLP propio
  igualmente, pero instala `requirements.txt` para tener SRV/DNS y el camino principal.
- **Un servidor sale "sin respuesta SLP"**: aceptó el TCP pero cerró sin contestar (firewall o
  anti-bot delante). No es un fallo tuyo; ese servidor no permite SLP desde tu red.
- **No aparecen jugadores de Hypixel/CubeCraft** (aunque estés conectado con tu cuenta premium):
  ocultan `players.sample`; verás `players_online` y el aviso «lista oculta», pero no nombres.
  Compruébalo con `mctracker check mc.hypixel.net` (sale «el servidor oculta la lista de
  jugadores»). `find` ahora te lo explica en vez de un «no encontrado» seco. Para que `find`
  encuentre nombres hace falta un servidor que publique la lista (vanilla, comunidad pequeña o
  mediana, Minehut o uno propio); si tienes clave de `developer.hypixel.net`,
  `GET https://api.hypixel.net/v2/status?uuid=<uuid>` con `API-Key` dice si tu cuenta está online.
- **"No existe la base de datos"**: ejecuta antes `mctracker scan` (o `mctracker init`).
- **Windows**: si `python3` no existe usa `py -3.11`; el resto de comandos es igual.
- **Quiero empezar de cero**: borra `data/mctracker.db*` (y vuelve a escanear).

---

### «`discover` no encuentra servidores» o «no se pudo conectar»

- Comprueba que tienes Internet y que no hay un proxy bloqueando: el programa respeta los proxies
  del sistema (`HTTPS_PROXY`); si el tuyo es especial, expórtalo antes de ejecutar.
- Prueba un solo catálogo: `mctracker discover --source ccl --json` (el agregado de GitHub es el
  más fiable). Si ese va y otro falla, es que el otro sitio está caído o limitando peticiones:
  `discover` sigue con los demás y lo avisa en pantalla.
- Si ya tienes `discovered.txt`, `mctracker world Nombre --no-refresh` no vuelve a descargar nada.
- La lista mundial puede crecer con tus propios ficheros: `mctracker discover --from-file mi.txt`.
- ¿Slowstack aparece como «omitida»? Necesita clave: `export MCTRACKER_SLOWSTACK_KEY=...` (y
  `MCTRACKER_BREAKBLOCKS_KEY` para BreakBlocks). Sin clave se usan los demás.
- ¿Quieres más servidores que los que dan las APIs? Añade `--full`: `mctracker world Nombre
  --full --limit 100000` barre además todo el espacio IPv4 público.
- ¿Y servidores de Aternos? No se pueden sacar solos: Aternos no publica ninguna lista (cada
  servidor es `nombre.aternos.me` y solo existe cuando su dueño lo enciende). Añádelos a mano
  en `servers.txt` o con `mctracker discover --from-file mis_aternos.txt`. Los de Minehut
  (también gratuitos y modernos, 1.21 / 26.x) sí salen solos: `--source hosting` o `--source all`.
- ¿Por qué antes decía «0 online» aunque hubiera servidores en línea? Era un fallo del recuento
  del modo mundial (se contaba solo lo que se guardaba en memoria); en 0.9.0 el resumen muestra
  los servidores online y offline reales: `Mundo: 3 000 servidores consultados · 900 online ·
  2 100 offline`.
- ¿Salen servidores modernos (1.21, 26.x)? Sí: el *ping* usa el protocolo 778 (Minecraft 26.4)
  y da igual la versión del servidor (para el status cualquier versión vale; los servidores con
  ViaVersion responden a todas). En Minehut la mayoría son 1.21 / 26.x.

## 8. Página web (GitHub Pages)

La documentación también está como página web autocontenida (un solo `docs/index.html`, sin
dependencias externas) publicada con GitHub Pages:

**<https://isacrack.github.io/mctracker/>**

Incluye: portada con ejemplo de uso, **explicación fácil para alguien de 10 años**, cómo funciona,
guía «empezar en 5 pasos», referencia de comandos y opciones, web/API, sección técnica (estructura,
esquema SQLite, robustez, versiones, tests), FAQ y el consejo práctico.

- Fuente: `docs/index.html`. Para verla en local: abre el archivo en el navegador o
  `python -m http.server -d docs 8000`.
- Se publica sola al hacer push a `main` con `.github/workflows/pages.yml`, y `index.html` en la
  raíz redirige a `docs/index.html` (así funciona tanto con *Source: GitHub Actions* como con el
  modo clásico «Deploy from a branch: main / (root)»).
- La versión de la página se mantiene sincronizada con `scripts/sync_version.py` y se valida con
  `python scripts/check_docs.py`.

---

## 9. Ejecutables (Releases de Windows y macOS)

Cada versión se publica como **Release** con ejecutables autocontenidos:

- **Windows**: `Mctracker-<versión>-Windows.exe`
- **macOS (Apple Silicon)**: `Mctracker-<versión>-Mac.zip` (dentro va `Mctracker-<versión>-Mac`)
- **macOS (Intel)**: `Mctracker-<versión>-MacIntel.zip` (dentro va `Mctracker-<versión>-MacIntel`)

Todas las partes van separadas con guiones y usan la versión del proyecto (`__version__`):
`Mctracker-0.9.0-Windows.exe`, `Mctracker-0.9.0-Mac.zip`…

**Menú interactivo**: al lanzar el ejecutable sin argumentos (doble clic) se abre un menú numerado
dentro del propio ejecutable (`mctracker/menu.py`): Inicializar, Escanear, Vigilar, Buscar jugador,
Ver servidores, Ver jugadores, Resumen, Abrir la web local, Consultar un servidor y Salir. Evita
tener que escribir comandos en la consola; la prueba de humo (`scripts/smoke_exe.py`) comprueba que
el menú aparece y sale con `0`.

Cómo funciona:

1. `.github/workflows/release.yml` se lanza a mano (**Actions → Publicar ejecutables (Release) →
   Run workflow**) o al subir una etiqueta `vX.Y.Z`.
2. En un runner de Windows y en dos de macOS (arm64 e Intel) instala las dependencias y PyInstaller,
   ejecuta `python scripts/build_exe.py --label <SO>` (genera un solo archivo con Python, las
   librerías y la web local dentro) y lo prueba con `python scripts/smoke_exe.py` usando un servidor
   SLP falso en `127.0.0.1` (sin red externa).
3. El job final descarga los tres archivos y crea (o actualiza) la Release con `gh release create`
   (`scripts/publish_release.sh`), con notas que explican cómo usar cada archivo.

Para construir uno en tu máquina (mismo sistema operativo que el destino, PyInstaller no compila
cruzado):

```bash
pip install -r requirements.txt pyinstaller
python scripts/build_exe.py --check          # muestra el nombre del archivo que saldría
python scripts/build_exe.py                  # crea dist/Mctracker-<versión>-Windows.exe o .zip
python scripts/smoke_exe.py dist/Mctracker-0.9.0-Windows.exe   # prueba rápida (Linux/macOS/Windows)
```

Notas: el ejecutable se comporta igual que `mctracker` (en la ayuda siempre pone `mctracker` aunque
el archivo se llame `Mctracker-0.9.0-Windows.exe`); `serve --reload` se ignora en modo ejecutable;
la base de datos y `servers.txt` se crean en el directorio desde donde lo lances.

---

## 10. Explicación fácil (para alguien de 10 años)

Imagina que **Minecraft** es un montón de **parques** (servidores) donde la gente entra a jugar.
Tú no puedes estar mirando todos los parques a la vez… pero **mctracker** sí: es como un robot
que cada 2 minutos se asoma a todos los parques de tu lista y apunta en una libreta quién hay dentro.

- 📋 **`servers.txt`** = tu lista de parques. Escribes ahí las direcciones de los servidores que
  quieres vigilar (como si apuntaras las direcciones de tus amigos).
- 🤖 **`mctracker scan --watch`** = el robot. Cada 2 minutos mira cada parque y apunta en la libreta
  (la base de datos `data/mctracker.db`): quién está, a qué hora llegó y cuándo se le vio por última vez.
- 🔎 **`mctracker find Bobycraft`** = preguntarle al robot: «¿en qué parques has visto a Bobycraft
  y cuándo?». Te responde con los sitios, la primera vez, la última vez y si está ahí ahora mismo.
- 👥 **`mctracker find Bobycraft, OtroJugador`** = preguntar por varios amigos de una vez.
- 🌍 **`mctracker world Bobycraft`** = buscar a Bobycraft en **todos los parques del mundo** (hasta
  100 000): primero descarga la lista mundial (`mctracker discover` → `discovered.txt`) de los
  catálogos y de los **escáneres globales** (robots que recorren internet buscando parques, hasta
  los privados de dos amigos) y luego se asoma a cada uno. Con `--full` además va llamando puerta
  a puerta por las direcciones de internet.
- 🌐 **`mctracker serve --port 8000`** = abrir una página web (en tu propio ordenador) con un buscador
  para no tener que escribir comandos.
- 💾 **La libreta (SQLite)** = un archivo en tu ordenador. Nadie más lo ve: no se sube a internet ni
  manda tus datos a ningún sitio. Si borras la libreta, empiezas de cero.

Cosas que conviene saber, explicadas fácil:

- Algunos parques **no dejan ver la lista de quién está dentro** (ponen un cartel que lo tapa). Esos
  salen como «lista oculta»: el robot sabe cuánta gente hay, pero no sus nombres. No es un fallo.
- Si un parque está **cerrado** cuando el robot mira, lo apunta como «offline» y lo vuelve a intentar
  en la siguiente ronda.
- El robot **no entra a jugar**: solo llama a la puerta y lee el cartel de información del parque
  (eso se llama *Server List Ping*).
- Cuantos más parques pongas en `servers.txt`, más sitios encontrará… pero no pongas 500 de golpe:
  con `--concurrency 5` va de 5 en 5 para no poner tu internet lento.
- Para que sirva de verdad, deja el robot trabajando un rato (`mctracker serve --port 8000 --scan
  --interval 120`): cuanto más tiempo lleve mirando, más historial tendrá la libreta.

Y si te pierdes, pide ayuda con:

```bash
mctracker --help
mctracker find --help
mctracker scan --help
```
