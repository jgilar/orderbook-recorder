# orderbook-recorder

[English](README.md) · [![tests](https://github.com/jgilar/orderbook-recorder/actions/workflows/tests.yml/badge.svg)](https://github.com/jgilar/orderbook-recorder/actions/workflows/tests.yml)

Graba en disco un feed WebSocket, mensaje a mensaje, en un fichero comprimido por día. Se hizo para datos de mercado L3, es decir, cada orden que entra o sale del libro de órdenes de un exchange. El ejemplo incluido graba BTC/EUR de Bitstamp.

Son menos de 800 líneas de C++20 con Boost.Beast, OpenSSL y zstd. La mayoría se ocupan de lo que sale mal: se corta la conexión, el servidor deja de responder, se llena el disco o alguien mata el proceso.

La primera versión grabó hasta 59 feeds a la vez en un servidor en mayo y junio de 2026. Sus pruebas pasaban, pero una auditoría encontró once fallos en el programa y vio que cinco de las seis pruebas no comprobaban lo que decían. En [docs/audit.md](docs/audit.md) (en inglés) está cómo se reprodujo y corrigió cada fallo. Esta versión conserva el diseño y la cola, con una escritura en disco nueva. Está probada, pero aún no ha funcionado durante semanas.

## Cómo funciona

```
servidor --wss--> hilo de red --> cola circular en memoria --> hilo de escritura --zstd--> disco
```

- **Ficheros.** Un mensaje por línea, con su hora de llegada, y un fichero nuevo a las 00:00 UTC. El fichero se llama `*.jsonl.zst.part` mientras se escribe y `*.jsonl.zst` cuando está completo. Si alguien mata el proceso, el último se queda como `*.part`.
- **Cada línea** es `{"received_us":1798581000123456,"message":{…}}`. `message` es lo que envió el servidor, sin más cambio que los saltos de línea, que pasan a ser espacios. `received_us` es la hora de llegada, en microsegundos desde 1970 (UTC). Si el servidor también pone su hora en el mensaje, la diferencia entre ambas es el retraso.
- **Alguien mata el proceso, o se va la luz.** Lo recibido se cierra y se fuerza su escritura en el disco cada 5 segundos, así que como mucho se pierde eso, siempre que el disco fuera al día y escriba de verdad cuando el sistema se lo pide. `zstd -dc` lee un `*.part` hasta la última escritura, aunque después dé un error sobre el final.
- **El disco va lento.** Los mensajes esperan en memoria. Cuando hay 64 MB esperando, deja de leer de la red en lugar de tirarlos, y TCP frena al servidor. Si eso dura más de 30 segundos, la conexión se cierra. Cuando vuelve a haber sitio, guarda lo que esperaba y se conecta de nuevo. Lo enviado entre medias se pierde, y el corte queda anotado en el registro.
- **El disco se llena.** El proceso termina con un error en lugar de seguir conectado sin guardar nada. Docker lo vuelve a arrancar, así que sigue grabando en cuanto hay sitio.
- **Se corta la conexión, o el servidor no responde durante 30 segundos.** Vuelve a conectarse. La espera se duplica de 0,2 a 30 segundos, para no insistir a un servidor que rechaza conexiones.
- **El servidor responde, pero no envía datos.** Tras 5 minutos sin mensajes, vuelve a conectarse. Para un feed que pueda callar más tiempo, sube `DATA_TIMEOUT_S`.
- **El feed solo envía cambios.** Para conocer el libro de órdenes entero hacen falta también las órdenes que ya estaban en él. Por eso se descarga el libro completo después de cada conexión y una vez por hora, y se guarda como una línea más.

## Por qué solo el grabador

El sistema original también tenía grabadores para fuentes que piden una cuenta, un conversor a Parquet y scripts de despliegue. No están aquí: dependen de cuentas y de un servidor privados, y el conversor no ha pasado la misma revisión. He preferido publicar una parte que se pueda ejecutar y comprobar entera.

## Requisitos

- Docker con Compose
- `zstd`, para leer los ficheros
- Python 3, solo para comprobar el libro de órdenes

## Primeros pasos

```bash
git clone https://github.com/jgilar/orderbook-recorder.git
cd orderbook-recorder
docker compose up --build -d
docker compose logs
```

Al cabo de unos segundos, en el registro aparece `connected to ws.bitstamp.net`. Cuando quieras parar, copia los ficheros y léelos:

```bash
docker compose stop
docker compose cp recorder:/data/. ./capture
zstd -dc capture/*.zst | head
```

`docker compose down -v` borra el contenedor y todo lo que grabó.

## Comprobar el libro de órdenes

Esto graba unos tres minutos, con un libro completo por minuto, y comprueba que el libro se puede reconstruir:

```bash
SNAPSHOT_INTERVAL_S=60 docker compose up --build -d
sleep 200
docker compose stop
docker compose cp recorder:/data/. ./capture
zstd -dc capture/*.zst | python3 tools/check_book.py
```

Parte de un libro completo, aplica los cambios grabados después y compara el resultado con el siguiente: cada orden, con su lado, precio y cantidad. Termina con un error si hay alguna diferencia.

## Grabar otro feed

Funciona con cualquier feed `wss://` que envíe mensajes de texto y no pida iniciar sesión. Escribe los mensajes de suscripción en `feeds/<nombre>.jsonl`, uno por línea. Si el feed solo envía cambios, escribe la dirección `https://` del libro completo en `feeds/<nombre>.snapshot`; sin ese fichero no se descarga nada. Arranca con:

```bash
WS_URL=wss://example.com/ruta FEED=<nombre> docker compose up --build -d
```

Esto detiene el feed que se estuviera grabando. Para grabar varios a la vez, escribe `docker compose -p <nombre>` en lugar de `docker compose`, en este comando y en todos los demás.

## Ajustes

Son variables de entorno del programa. Para cambiarlas, añádelas a `environment` en `compose.yaml`. `SNAPSHOT_INTERVAL_S` y `DATA_TIMEOUT_S` también se pueden escribir delante del comando, como en el ejemplo anterior.

| Variable | Valor inicial | Qué es |
|---|---|---|
| `WS_URL` | (obligatoria) | Dirección del feed. Solo `wss://` |
| `WS_SUBSCRIBE_FILE` | (ninguno) | Mensajes que se envían al conectar, uno por línea |
| `SNAPSHOT_URL_FILE` | (ninguno) | Fichero con la dirección `https://` del libro completo. Si no existe, no se descarga nada |
| `SNAPSHOT_INTERVAL_S` | `3600` | Segundos entre descargas del libro completo |
| `OUTPUT_DIR` | `/data` | Dónde se escriben los ficheros |
| `FILE_PREFIX` | `feed` | Comienzo del nombre de los ficheros. `compose.yaml` pone el nombre del feed |
| `FLUSH_INTERVAL_S` | `5` | Segundos entre escrituras en el disco |
| `IDLE_TIMEOUT_S` | `30` | Segundos sin respuesta antes de reconectar |
| `DATA_TIMEOUT_S` | `0` | Segundos sin mensajes antes de reconectar, aunque el servidor responda. `0` lo desactiva; `compose.yaml` pone `300` |
| `RECONNECT_INITIAL_MS` | `200` | Primera espera antes de reconectar |
| `RECONNECT_MAX_MS` | `30000` | Espera más larga antes de reconectar |
| `MAX_MESSAGE_BYTES` | `1048576` | Un mensaje mayor cierra la conexión. Un libro completo mayor no se guarda |
| `RING_BYTES` | `67108864` | Memoria entre la red y el disco. Potencia de dos |
| `ZSTD_LEVEL` | `3` | Nivel de compresión, de 1 a 19 |

## Pruebas

```bash
docker compose run --rm --build tests
```

Usan el programa real contra un servidor local que corta la conexión, deja de responder, responde sin enviar datos, envía mensajes demasiado grandes, no entrega el libro completo o presenta un certificado de otro nombre. También matan el proceso y llenan un disco pequeño.

Un segundo comando comprueba las propias pruebas. Quita las protecciones del programa de una en una, y cada vez tiene que fallar alguna prueba. Tarda alrededor de hora y media, y su resultado está en [docs/mutations.md](docs/mutations.md), que también lista las protecciones que aún no tienen prueba.

```bash
docker compose run --rm --build tests python3 tests/mutations.py
```

## Límites

- Lo que envía el servidor durante una desconexión se pierde. La respuesta a la nueva suscripción queda grabada, así que el corte se ve en el fichero.
- Los mensajes no se comprueban, ni su contenido ni sus números de secuencia.
- La hora de llegada es el momento en que el programa lee el mensaje, según el reloj del ordenador. Si ese reloj está mal, o el disco no da abasto, los retrasos que calcules también estarán mal.
- Tras una desconexión, el libro de órdenes se desconoce hasta el siguiente libro completo, que se pide 5 segundos después de que vuelvan a llegar mensajes.
- `tools/check_book.py` solo entiende el formato de Bitstamp.
- No envía avisos. Un proceso que falla y vuelve a arrancar solo se ve en `docker ps` y en el registro.

## Seguridad

- Siempre se comprueban el certificado y el nombre del servidor, tanto para el feed como para el libro completo. No hay opción para desactivarlo.
- No usa claves ni abre puertos. El contenedor funciona con un usuario sin privilegios sobre un sistema de ficheros de solo lectura, y graba en su volumen de datos.
- El tamaño de los mensajes está limitado, pero su contenido se guarda tal como llega. Trata los ficheros como datos no fiables cuando los leas.

## Datos y condiciones de uso

La licencia cubre el código, no los datos que grabes con él. El repositorio no contiene datos de mercado.

Lee las condiciones de un feed antes de grabarlo o de compartir lo que hayas grabado. Bitstamp, por ejemplo, [pide a las empresas que usan sus datos con fines comerciales que firmen un contrato de licencia](https://www.bitstamp.net/api/).

## Licencia

MIT. Ver [LICENSE](LICENSE).
