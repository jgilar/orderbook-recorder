# orderbook-recorder

[Español](README.es.md) · [![tests](https://github.com/jgilar/orderbook-recorder/actions/workflows/tests.yml/badge.svg)](https://github.com/jgilar/orderbook-recorder/actions/workflows/tests.yml)

Records a WebSocket feed to disk, message by message, in one compressed file per day. It was made for L3 market data, the stream of every order that enters or leaves the order book of an exchange. The example included records BTC/EUR from Bitstamp.

It is less than 800 lines of C++20 with Boost.Beast, OpenSSL and zstd. Most of them deal with what goes wrong: the connection drops, the server goes silent, the disk fills up or the process is killed.

The first version recorded up to 59 feeds at once on a server in May and June 2026. Its tests passed, but an audit found eleven problems in the program, and that five of the six tests did not check what they said. [docs/audit.md](docs/audit.md) explains how each problem was reproduced and fixed. This version keeps the design and the queue, with a new file writer. It is tested, but has not yet run for weeks.

## How it works

```
server --wss--> network thread --> ring buffer in memory --> writer thread --zstd--> disk
```

- **Files.** One message per line, with the time it arrived, and a new file at 00:00 UTC. A file is called `*.jsonl.zst.part` while it is being written and `*.jsonl.zst` when it is complete. If the process is killed, the last file stays as `*.part`.
- **Each line** is `{"received_us":1798581000123456,"message":{…}}`. `message` is what the server sent, unchanged except that line breaks become spaces. `received_us` is the time of arrival, in microseconds since 1970 (UTC). If the server also puts its own time in the message, the difference between both is the delay.
- **The process is killed, or the power goes.** What has arrived is closed and forced to the disk every 5 seconds, so you lose that at most, provided that the disk was keeping up and really writes when the system asks it to. `zstd -dc` reads a `*.part` file up to the last write, even if it then reports an error about the end.
- **The disk is slow.** Messages wait in memory. When 64 MB are waiting, it stops reading from the network instead of dropping them, and TCP slows the server down. If that lasts more than 30 seconds the connection is closed. When there is room again, it saves what was waiting and connects again. What was sent in between is lost, and the cut is recorded in the log.
- **The disk is full.** The process ends with an error instead of staying connected without saving anything. Docker starts it again, so it goes on recording as soon as there is room.
- **The connection drops, or the server does not answer for 30 seconds.** It connects again. The wait doubles from 0.2 to 30 seconds, so that a server that is refusing connections is not hammered.
- **The server answers, but sends no data.** After 5 minutes without messages, it connects again. For a feed that can be quiet for longer, raise `DATA_TIMEOUT_S`.
- **The feed only sends changes.** To know the whole order book you also need the orders that were already in it. So the full book is downloaded after every connection and once an hour, and saved as one more line.

## Why only the recorder

The original system also had recorders for feeds that need an account, a converter to Parquet and deployment scripts. They are not here: they depend on private accounts and a private server, and the converter has not been through the same review. I preferred to publish one part that can be run and checked in full.

## Prerequisites

- Docker with Compose
- `zstd`, to read the files
- Python 3, only to check the order book

## Quick start

```bash
git clone https://github.com/jgilar/orderbook-recorder.git
cd orderbook-recorder
docker compose up --build -d
docker compose logs
```

After a few seconds, the log says `connected to ws.bitstamp.net`. When you want to stop, copy the files out and read them:

```bash
docker compose stop
docker compose cp recorder:/data/. ./capture
zstd -dc capture/*.zst | head
```

`docker compose down -v` deletes the container and everything it recorded.

## Checking the order book

This records for about three minutes, with one full book per minute, and checks that the order book can be rebuilt:

```bash
SNAPSHOT_INTERVAL_S=60 docker compose up --build -d
sleep 200
docker compose stop
docker compose cp recorder:/data/. ./capture
zstd -dc capture/*.zst | python3 tools/check_book.py
```

It starts from one full book, applies the changes recorded after it and compares the result with the next one: every order, with its side, price and amount. It ends with an error if anything is different.

## Recording another feed

It works with any `wss://` feed that sends text messages and needs no login. Write the subscription messages in `feeds/<name>.jsonl`, one per line. If the feed only sends changes, write the `https://` address of the full book in `feeds/<name>.snapshot`; without that file, nothing is downloaded. Start it with:

```bash
WS_URL=wss://example.com/path FEED=<name> docker compose up --build -d
```

This stops the feed that was being recorded. To record several at once, write `docker compose -p <name>` instead of `docker compose`, in this command and in all the others.

## Settings

Environment variables of the program. To change them, add them to `environment` in `compose.yaml`. `SNAPSHOT_INTERVAL_S` and `DATA_TIMEOUT_S` can also be written before the command, as in the example above.

| Variable | Default | Meaning |
|---|---|---|
| `WS_URL` | (required) | Address of the feed. Only `wss://` |
| `WS_SUBSCRIBE_FILE` | (none) | Messages to send after connecting, one per line |
| `SNAPSHOT_URL_FILE` | (none) | File with the `https://` address of the full book. If it does not exist, nothing is downloaded |
| `SNAPSHOT_INTERVAL_S` | `3600` | Seconds between downloads of the full book |
| `OUTPUT_DIR` | `/data` | Where the files are written |
| `FILE_PREFIX` | `feed` | Start of the file names. `compose.yaml` sets the name of the feed |
| `FLUSH_INTERVAL_S` | `5` | Seconds between writes to the disk |
| `IDLE_TIMEOUT_S` | `30` | Seconds without an answer before reconnecting |
| `DATA_TIMEOUT_S` | `0` | Seconds without messages before reconnecting, even if the server answers. `0` turns it off; `compose.yaml` sets `300` |
| `RECONNECT_INITIAL_MS` | `200` | First wait before reconnecting |
| `RECONNECT_MAX_MS` | `30000` | Longest wait before reconnecting |
| `MAX_MESSAGE_BYTES` | `1048576` | A larger message closes the connection. A larger full book is not saved |
| `RING_BYTES` | `67108864` | Memory between the network and the disk. Power of two |
| `ZSTD_LEVEL` | `3` | Compression level, from 1 to 19 |

## Tests

```bash
docker compose run --rm --build tests
```

They run the real program against a local server that cuts the connection, goes silent, answers without sending data, sends oversized messages, fails to give the full book or shows a certificate for another name. They also kill the process and fill a small disk.

A second command checks the tests themselves. It removes the protections of the program one at a time, and each time a test has to fail. It takes about an hour and a half, and its result is in [docs/mutations.md](docs/mutations.md), which also lists the protections that have no test yet.

```bash
docker compose run --rm --build tests python3 tests/mutations.py
```

## Limits

- What the server sends during a disconnection is lost. The answer to the new subscription is recorded, so the cut can be seen in the file.
- Messages are not checked, neither their content nor their sequence numbers.
- The time of arrival is when the program reads the message, using the clock of the computer. If that clock is wrong, or the disk cannot keep up, the delays you calculate are wrong too.
- After a disconnection the order book is unknown until the next full book, which is asked for 5 seconds after messages arrive again.
- `tools/check_book.py` only understands the format of Bitstamp.
- It sends no alerts. A process that fails and starts again can only be seen in `docker ps` and in the log.

## Security

- The certificate and the name of the server are always checked, for the feed and for the full book. There is no option to turn this off.
- It uses no keys and opens no ports. The container runs as an unprivileged user on a read-only file system, and records to its data volume.
- The size of the messages is limited, but their content is saved as it comes. Treat the files as untrusted input when you read them.

## Data and terms of use

The license covers the code, not the data you record with it. The repository contains no market data.

Read the terms of a feed before you record it or share what you recorded. Bitstamp, for example, [asks companies that use its data commercially to sign a license agreement](https://www.bitstamp.net/api/).

## License

MIT. See [LICENSE](LICENSE).
