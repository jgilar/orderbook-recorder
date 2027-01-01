"""End-to-end tests: the real program against a local server that misbehaves on purpose.

Every message carries a sequence number, so a lost, repeated or reordered message shows
up as a wrong list. Run them with `docker compose run --rm --build tests`.
"""
import asyncio
import datetime as dt
import http
import json
import logging
import os
import re
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import websockets

RECORDER = os.environ.get("RECORDER", "/src/build/recorder")
FAULTS = os.environ.get("FAULTS", "/src/build/faults.so")  # tests/faults.cpp
CHECK_BOOK = Path(__file__).parent.parent / "tools" / "check_book.py"
SMALL_DISK = Path(os.environ.get("SMALL_DISK", "/small"))  # 8 MB, see compose.yaml
logging.getLogger("asyncio").setLevel(logging.CRITICAL)  # sends after a hang-up are expected


# --- Tools -----------------------------------------------------------------------------


@pytest.fixture(scope="session")
def certs(tmp_path_factory):
    """A private CA, a certificate for the test server and a valid one for another name."""
    folder = tmp_path_factory.mktemp("certs")

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30",
            "-subj", "/CN=Test CA", "-keyout", "ca.key", "-out", "ca.pem")
    for name, names in (("localhost", "DNS:localhost,DNS:two-addresses.test"),
                        ("other.example", "DNS:other.example")):
        (folder / "san").write_text(f"subjectAltName={names}")
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={name}",
                "-keyout", f"{name}.key", "-out", f"{name}.csr")
        openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-days", "30", "-extfile", "san", "-out", f"{name}.pem")
    return folder


class Feed:
    """A TLS WebSocket server in its own thread; `script(feed, ws)` is its behaviour."""

    def __init__(self, certs, script, name="localhost", address=("127.0.0.1", 0)):
        self.script = script
        self.connections = 0
        self.received = []  # what the client sent, one list per connection
        self.sent = 0  # also the next sequence number
        self.snapshot = (200, "{}")  # answer to a normal HTTPS request
        self.snapshots = 0  # how many times it was asked for
        self.done = threading.Event()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certs / f"{name}.pem", certs / f"{name}.key")
        ready = threading.Event()

        async def serve():
            async with websockets.serve(self.handle, *address, ssl=context,
                                        process_request=self.download,
                                        ping_interval=None, max_size=None) as server:
                self.port = server.sockets[0].getsockname()[1]
                ready.set()
                await asyncio.Future()

        threading.Thread(target=lambda: asyncio.run(serve()), daemon=True).start()
        assert ready.wait(10)

    async def handle(self, ws):
        self.connections += 1
        try:
            await self.script(self, ws)
        except websockets.ConnectionClosed:
            pass

    async def download(self, path, headers):
        if path == "/snapshot":
            self.snapshots += 1
            status, body = self.snapshot
            return http.HTTPStatus(status), [], body.encode()

    async def send(self, ws, count, size=100, pause=0.0):
        for _ in range(count):
            await ws.send(json.dumps({"seq": self.sent, "ts": time.time(), "x": "x" * size}))
            self.sent += 1
            if pause:
                await asyncio.sleep(pause)

    async def send_random(self, ws, size):
        """One message that does not compress."""
        await ws.send(json.dumps({"seq": self.sent, "x": os.urandom(size // 2).hex()}))
        self.sent += 1

    async def confirm(self, ws):
        """Pings are answered in order: the pong proves everything before it was read."""
        await (await ws.ping())

    async def finish(self, ws):
        await self.confirm(ws)
        self.done.set()
        await ws.wait_closed()


class Recorder:
    def __init__(self, certs, folder, feed, fake_time=None, **env):
        self.folder = Path(folder)
        # Not next to the folder: that disk may be full.
        self.log_path = certs / (str(folder).replace("/", "_") + ".log")
        if fake_time:  # "@date": the clock starts there and advances; "date": it is stopped
            env |= {"LD_PRELOAD": "/usr/$LIB/faketime/libfaketime.so.1",
                    "FAKETIME": fake_time}
        settings = {
            "PATH": os.environ["PATH"], "TZ": "UTC", "SSL_CERT_FILE": certs / "ca.pem",
            "WS_URL": f"wss://localhost:{feed.port}/", "OUTPUT_DIR": self.folder,
            "RECONNECT_INITIAL_MS": 50, "FLUSH_INTERVAL_S": 1, **env,
        }
        with open(self.log_path, "ab") as log:
            self.process = subprocess.Popen(
                [RECORDER], stderr=log, env={k: str(v) for k, v in settings.items()})

    @property
    def log(self):
        return self.log_path.read_text()

    def stop(self, how=signal.SIGTERM):
        self.process.send_signal(how)
        return self.process.wait(30)


@pytest.fixture
def start(certs, tmp_path):
    """start(script, **settings) -> (feed, recorder). Kills what is left at the end."""
    started = []

    def _start(script, folder=tmp_path / "data", name="localhost", feed=None, **settings):
        feed = feed or Feed(certs, script, name)
        recorder = Recorder(certs, folder, feed, **settings)
        started.append(recorder)
        return feed, recorder

    yield _start
    for recorder in started:
        recorder.process.kill()
        recorder.process.wait()


def wait_for(condition, seconds=10):
    limit = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < limit, "timed out"
        time.sleep(0.01)


def read_lines(path):
    """Lines of one file. Only a *.part may end badly."""
    result = subprocess.run(["zstd", "-dcq", path], capture_output=True)
    if path.suffix == ".part":
        whole = result.stdout[:result.stdout.rfind(b"\n") + 1]
        return [json.loads(line) for line in whole.splitlines()]
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith(b"\n")
    return [json.loads(line) for line in result.stdout.splitlines()]


def read(path):
    return [line["message"] for line in read_lines(path)]


def saved(folder):
    return [m for path in sorted(Path(folder).iterdir()) for m in read(path)]


def sequence(folder):
    return [m["seq"] for m in saved(folder)]


# --- Normal operation ------------------------------------------------------------------


def test_every_message_is_saved_in_order(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 20_000)
        await feed.finish(ws)

    feed, recorder = start(script)
    assert feed.done.wait(30)
    assert recorder.stop() == 0
    assert sequence(tmp_path / "data") == list(range(20_000))


def test_one_line_per_message(start, tmp_path):
    async def script(feed, ws):
        await ws.send('{"seq": 0,\r\n "text": "line\\nbreak"}')
        await feed.finish(ws)

    feed, recorder = start(script)
    assert feed.done.wait(10)
    assert recorder.stop() == 0
    assert saved(tmp_path / "data") == [{"seq": 0, "text": "line\nbreak"}]


def test_every_line_has_the_time_of_arrival(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 10, pause=0.1)
        await feed.finish(ws)

    feed, recorder = start(script)
    assert feed.done.wait(10)
    assert recorder.stop() == 0
    (path,) = (tmp_path / "data").iterdir()
    lines = read_lines(path)
    assert len(lines) == 10
    for line in lines:
        assert list(line) == ["received_us", "message"]
        assert 0 <= line["received_us"] / 1e6 - line["message"]["ts"] < 0.09


def test_subscribes_again_after_every_connection(start, tmp_path):
    messages = ['{"subscribe": "orders"}', '{"subscribe": "trades"}']
    (tmp_path / "feed.jsonl").write_text("\n".join(messages) + "\n")

    async def script(feed, ws):
        feed.received.append([await ws.recv(), await ws.recv()])
        await feed.send(ws, 500)
        if feed.connections == 3:
            await feed.finish(ws)
        await feed.confirm(ws)

    feed, recorder = start(script, WS_SUBSCRIBE_FILE=tmp_path / "feed.jsonl")
    assert feed.done.wait(10)
    assert recorder.stop() == 0
    assert feed.received == [messages] * 3
    assert sequence(tmp_path / "data") == list(range(1500))


def test_new_file_every_utc_day(start, tmp_path):
    async def script(feed, ws):
        while True:
            await feed.send_random(ws, 3_500_000)

    # The writer takes 256 KB at a time, and at level 19 it is slower than the network:
    # midnight falls inside a message, and the next piece does not contain its end.
    tomorrow = dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)
    _, recorder = start(script, fake_time=f"@{tomorrow} 23:59:59", ZSTD_LEVEL=19,
                        RING_BYTES=8 << 20, MAX_MESSAGE_BYTES=4 << 20)
    time.sleep(3)
    assert recorder.stop() == 0
    files = sorted((tmp_path / "data").iterdir())
    days = [re.match(r"feed-(\d{8})T\d{6}\.\d{3}Z\.jsonl\.zst$", f.name)[1] for f in files]
    assert days == [f"{tomorrow:%Y%m%d}", f"{tomorrow + dt.timedelta(days=1):%Y%m%d}"]
    numbers = sequence(tmp_path / "data")
    assert numbers == list(range(len(numbers)))


def test_restart_at_the_same_instant_keeps_both_files(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 100)
        await feed.finish(ws)

    now = f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M:%S}"
    feed, first = start(script, fake_time=now)
    assert feed.done.wait(10)
    assert first.stop() == 0
    feed.done.clear()
    _, second = start(script, fake_time=now, feed=feed)
    assert feed.done.wait(10)
    assert second.stop() == 0
    assert len(list((tmp_path / "data").iterdir())) == 2
    assert sequence(tmp_path / "data") == list(range(200))


def test_a_quiet_feed_changes_file_at_midnight_too(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 5)
        await feed.finish(ws)

    today = dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)
    feed, _ = start(script, fake_time=f"@{today} 23:59:57")
    assert feed.done.wait(10)
    wait_for(lambda: list((tmp_path / "data").glob("*.zst")))  # nobody stopped the program
    assert sequence(tmp_path / "data") == list(range(5))


def test_two_processes_can_share_a_folder(certs, start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 100)
        await feed.finish(ws)

    now = f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M:%S}"  # the same, stopped clock
    both = [start(script, fake_time=now) for _ in range(2)]
    for feed, _ in both:
        assert feed.done.wait(10)
    assert [recorder.stop() for _, recorder in both] == [0, 0]
    assert sorted(sequence(tmp_path / "data")) == sorted([*range(100)] * 2)


# --- The process is stopped ------------------------------------------------------------


def test_sigterm_saves_what_is_still_in_memory(start, tmp_path):
    async def script(feed, ws):
        while True:
            await feed.send_random(ws, 10_000)

    # Compressing at level 19 is slower than receiving, so the ring is full at the end.
    feed, recorder = start(script, ZSTD_LEVEL=19, RING_BYTES=4 << 20)
    wait_for(lambda: feed.sent > 1000)
    assert recorder.stop() == 0
    accepted = int(re.findall(r"messages=(\d+)", recorder.log)[-1])
    assert sequence(tmp_path / "data") == list(range(accepted))
    assert not list((tmp_path / "data").glob("*.part"))


def test_sigkill_loses_at_most_one_flush_interval(start, tmp_path):
    # A slow feed on purpose. With a fast one zstd soon fills a block (128 KB) and writes
    # it on its own, so the test would pass without the periodic flush.
    async def script(feed, ws):
        await feed.send(ws, 10_000, pause=0.01)

    _, recorder = start(script)
    time.sleep(3.5)
    killed = time.time()
    recorder.stop(signal.SIGKILL)
    messages = saved(tmp_path / "data")
    assert [m["seq"] for m in messages] == list(range(len(messages)))
    assert killed - messages[-1]["ts"] < 1.5  # FLUSH_INTERVAL_S=1 and some margin
    assert not list((tmp_path / "data").glob("*.zst"))


def test_a_quiet_feed_is_flushed_too(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 50)
        await feed.finish(ws)

    feed, recorder = start(script)
    assert feed.done.wait(10)
    time.sleep(1.5)
    recorder.stop(signal.SIGKILL)
    assert sequence(tmp_path / "data") == list(range(50))


# --- The server misbehaves -------------------------------------------------------------


def test_reconnects_after_a_reset(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 500)
        await feed.confirm(ws)
        if feed.connections == 2:
            await feed.finish(ws)
        linger = struct.pack("ii", 1, 0)  # close with RST instead of FIN
        ws.transport.get_extra_info("socket").setsockopt(
            socket.SOL_SOCKET, socket.SO_LINGER, linger)
        ws.transport.abort()

    feed, recorder = start(script)
    assert feed.done.wait(10)
    assert recorder.stop() == 0
    assert "Connection reset by peer" in recorder.log
    assert sequence(tmp_path / "data") == list(range(1000))


def test_reconnects_when_the_server_goes_silent(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 10)
        await feed.confirm(ws)
        if feed.connections == 2:
            await feed.finish(ws)
        time.sleep(4)  # blocks the whole server: the connection is open, nobody answers
        await ws.wait_closed()  # it is the client who must have given up

    feed, recorder = start(script, IDLE_TIMEOUT_S=2)
    assert feed.done.wait(15)
    assert recorder.stop() == 0
    assert sequence(tmp_path / "data") == list(range(20))


def test_reconnects_when_the_server_answers_but_sends_no_data(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 10)
        if feed.connections == 2:
            await feed.finish(ws)
        await ws.wait_closed()  # the pings are still answered

    feed, recorder = start(script, IDLE_TIMEOUT_S=2, DATA_TIMEOUT_S=3)
    assert feed.done.wait(15)
    assert "no messages for 3 s" in recorder.log
    assert recorder.stop() == 0
    assert sequence(tmp_path / "data") == list(range(20))


def test_a_slow_feed_is_not_taken_for_a_dead_one(start):
    async def script(feed, ws):
        await feed.send(ws, 6, pause=1)
        await feed.finish(ws)

    feed, _ = start(script, DATA_TIMEOUT_S=3)
    assert feed.done.wait(15)
    assert feed.connections == 1


def test_a_quiet_but_healthy_server_keeps_its_connection(start):
    async def script(feed, ws):
        await ws.wait_closed()

    feed, _ = start(script, IDLE_TIMEOUT_S=2)
    time.sleep(5)
    assert feed.connections == 1


def test_a_connection_that_lasted_resets_the_wait(start):
    async def script(feed, ws):
        if feed.connections == 4:
            await asyncio.sleep(1)
        if feed.connections == 5:
            await feed.finish(ws)

    feed, recorder = start(script, RECONNECT_MAX_MS=400)
    assert feed.done.wait(10)
    waits = [int(ms) for ms in re.findall(r"next attempt in (\d+) ms", recorder.log)]
    assert waits[2] >= 200  # it had grown: 50, 100, 200
    assert waits[3] <= 60  # back to 50, plus up to a fifth


def test_tries_the_next_address_when_the_first_does_not_answer(certs, start):
    async def script(feed, ws):
        await feed.finish(ws)

    # two-addresses.test is 127.0.0.1 and 127.0.0.2 (see compose.yaml). In the first one,
    # a socket with its queue full: new connections get no answer at all.
    dead = socket.create_server(("127.0.0.1", 0), backlog=0)
    port = dead.getsockname()[1]
    waiting = [socket.socket() for _ in range(3)]
    for client in waiting:
        client.setblocking(False)
        client.connect_ex(("127.0.0.1", port))

    feed = Feed(certs, script, address=("127.0.0.2", port))
    start(script, feed=feed, WS_URL=f"wss://two-addresses.test:{port}/")
    assert feed.done.wait(15)


def test_does_not_hammer_a_server_that_hangs_up(start):
    async def script(feed, ws):
        pass

    feed, _ = start(script)
    time.sleep(3)
    assert 3 <= feed.connections <= 7  # doubling from 50 ms; without backoff it is 50


def test_too_large_or_binary_message_drops_the_connection(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 10)
        if feed.connections == 1:
            await ws.send("x" * 5000)
        elif feed.connections == 2:
            await ws.send(b"binary")
        else:
            await feed.finish(ws)
        await ws.wait_closed()

    feed, recorder = start(script, MAX_MESSAGE_BYTES=4000)
    assert feed.done.wait(10)
    assert recorder.stop() == 0
    assert "message larger than MAX_MESSAGE_BYTES" in recorder.log
    assert "binary messages are not supported" in recorder.log
    assert sequence(tmp_path / "data") == list(range(30))


def test_slow_writer_slows_the_server_down_without_losses(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 3_000, size=1500)
        await feed.finish(ws)

    # Two messages fill the ring, and the writer looks at it once per millisecond.
    feed, recorder = start(script, RING_BYTES=4096, MAX_MESSAGE_BYTES=2000)
    assert feed.done.wait(30)
    assert recorder.stop() == 0
    assert int(re.findall(r"stalled_ms=(\d+)", recorder.log)[-1]) > 0
    assert sequence(tmp_path / "data") == list(range(3_000))


# --- Snapshots -------------------------------------------------------------------------


@pytest.fixture
def snapshot_feed(certs, tmp_path):
    """snapshot_feed(script) -> (feed, settings), with a snapshot to download."""
    def _feed(script):
        feed = Feed(certs, script)
        feed.snapshot = (200, '{"bids": [],\n "asks": []}\n')
        url = tmp_path / "url"
        url.write_text(f"https://localhost:{feed.port}/snapshot\n")
        return feed, {"feed": feed, "SNAPSHOT_URL_FILE": url}
    return _feed


def test_a_snapshot_after_every_connection_once_the_changes_arrive(
        snapshot_feed, start, tmp_path):
    async def script(feed, ws):
        await asyncio.sleep(6)  # connected, but nothing has arrived yet
        assert feed.snapshots == feed.connections - 1
        await feed.send(ws, 10)
        while feed.snapshots < feed.connections:
            await asyncio.sleep(0.05)
        await asyncio.sleep(1)
        await feed.send(ws, 10)
        if feed.connections == 2:
            await feed.finish(ws)

    feed, settings = snapshot_feed(script)
    _, recorder = start(script, **settings)
    assert feed.done.wait(40)
    assert recorder.stop() == 0
    kinds = ["snapshot" if "bids" in m else "change" for m in saved(tmp_path / "data")]
    assert kinds == (["change"] * 10 + ["snapshot"] + ["change"] * 10) * 2


def test_the_snapshot_is_repeated(snapshot_feed, start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 10)
        await ws.wait_closed()

    feed, settings = snapshot_feed(script)
    _, recorder = start(script, SNAPSHOT_INTERVAL_S=2, **settings)
    wait_for(lambda: recorder.log.count("[snapshot] saved") == 3, 20)
    assert recorder.stop() == 0
    assert feed.connections == 1
    assert sum("bids" in m for m in saved(tmp_path / "data")) == 3


@pytest.mark.parametrize("answer, message", [
    ((500, "{}"), "HTTP status 500"),
    ((200, "x" * 5000), "body limit exceeded"),
])
def test_a_failed_snapshot_does_not_stop_the_recording(
        snapshot_feed, start, tmp_path, answer, message):
    async def script(feed, ws):
        await feed.send(ws, 10)
        while feed.snapshots == 0:
            await asyncio.sleep(0.05)
        await asyncio.sleep(1)
        await feed.send(ws, 10)
        await feed.finish(ws)

    feed, settings = snapshot_feed(script)
    feed.snapshot = answer
    _, recorder = start(script, MAX_MESSAGE_BYTES=4096, **settings)
    assert feed.done.wait(20)
    assert recorder.stop() == 0
    assert message in recorder.log
    assert sequence(tmp_path / "data") == list(range(20))
    assert feed.connections == feed.snapshots == 1


def check_book(*messages):
    lines = "".join(json.dumps({"received_us": 0, "message": m}) + "\n" for m in messages)
    return subprocess.run([sys.executable, CHECK_BOOK], input=lines, capture_output=True,
                          text=True)


def test_check_book_finds_a_missing_change():
    def change(event, time, order, amount):
        return {"event": event, "data": {"id_str": order, "order_type": 0, "price": 10.0,
                                         "amount": amount, "microtimestamp": str(time)}}

    def snapshot(time, **orders):
        return {"timestamp": "0", "microtimestamp": str(time), "asks": [],
                "bids": [["10.00", str(amount), order] for order, amount in orders.items()]}

    connected = {"event": "bts:subscription_succeeded"}
    recording = [
        connected,
        change("order_created", 90, "a", 1),  # already in the snapshot
        change("order_deleted", 110, "b", 2),  # newer than the snapshot, recorded before it
        snapshot(100, a=1, b=2, c=3),
        change("order_created", 120, "d", 4),
        change("order_changed", 130, "c", 2.5),
        change("order_deleted", 210, "a", 1),  # newer than the next snapshot
        snapshot(200, a=1, c=2.5, d=4),
        snapshot(300, c=2.5, d=4),
    ]
    good = check_book(*recording)
    assert (good.returncode, good.stdout.splitlines()[-1]) == (
        0, "2 snapshots compared, 0 with differences")
    for missing in (2, 4, 5, 6):
        assert check_book(*recording[:missing], *recording[missing + 1:]).returncode == 1
    # After a cut it does not compare: it starts again from the next snapshot.
    cut = check_book(*recording[:4], connected, recording[8], snapshot(400, c=2.5, d=4))
    assert cut.stdout.splitlines()[-1] == "1 snapshots compared, 0 with differences"


# --- The server is not who it says -----------------------------------------------------


@pytest.mark.parametrize("name, trusted", [("other.example", True), ("localhost", False)])
def test_rejects_a_wrong_certificate(start, tmp_path, name, trusted):
    async def script(feed, ws):
        await feed.send(ws, 10)

    settings = {} if trusted else {"SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt"}
    feed, recorder = start(script, name=name, **settings)
    wait_for(lambda: "certificate verify failed" in recorder.log)
    assert recorder.stop() == 0
    assert feed.connections == 0
    assert list((tmp_path / "data").iterdir()) == []


# --- The machine misbehaves ------------------------------------------------------------


@pytest.fixture
def small_disk():
    yield SMALL_DISK / "data"
    for path in SMALL_DISK.iterdir():
        shutil.rmtree(path) if path.is_dir() else path.unlink()


def test_full_disk_ends_the_process_and_keeps_what_was_saved(start, small_disk):
    async def script(feed, ws):
        while True:
            await feed.send_random(ws, 100_000)

    _, recorder = start(script, folder=small_disk)
    assert recorder.process.wait(30) == 1
    assert "No space left on device" in recorder.log
    (part,) = small_disk.iterdir()
    assert part.suffix == ".part"
    numbers = [m["seq"] for m in read(part)]
    assert len(numbers) > 50
    assert numbers == list(range(len(numbers)))


def test_a_full_disk_does_not_fill_up_with_empty_files(start, small_disk):
    async def script(feed, ws):
        await feed.send(ws, 10)
        await ws.wait_closed()

    small_disk.mkdir()
    filler = SMALL_DISK / "filler"
    with pytest.raises(OSError), open(filler, "wb", buffering=0) as file:
        while True:
            file.write(bytes(4096))
    for _ in range(2):
        _, recorder = start(script, folder=small_disk)
        assert recorder.process.wait(10) == 1
        assert list(small_disk.iterdir()) == []

    filler.unlink()  # there is room again
    _, recorder = start(script, folder=small_disk)
    wait_for(lambda: any(p.stat().st_size for p in small_disk.iterdir()))
    assert recorder.stop() == 0
    assert len(saved(small_disk)) == 10


def test_the_data_is_forced_to_the_disk_on_every_flush(start):
    async def script(feed, ws):
        await feed.send(ws, 35, pause=0.1)
        await feed.finish(ws)

    feed, recorder = start(script, LD_PRELOAD=FAULTS)  # one flush per second
    assert feed.done.wait(10)
    assert recorder.stop() == 0
    asked = re.findall(r"\[disk\] (\w+) forced", recorder.log)
    # The folder keeps the names: first the one of the *.part, at the end the final one.
    assert asked[0] == asked[-1] == "folder"
    assert asked[1:-1] == ["data"] * len(asked[1:-1])
    assert 3 <= len(asked[1:-1]) <= 5


def test_an_error_when_closing_a_file_ends_the_process(start, tmp_path):
    async def script(feed, ws):
        await feed.send(ws, 10)
        await feed.finish(ws)

    feed, recorder = start(script, LD_PRELOAD=FAULTS, FAIL_CLOSE=1)
    assert feed.done.wait(10)
    assert recorder.stop() == 1
    assert "close: Input/output error" in recorder.log
    (part,) = (tmp_path / "data").iterdir()
    assert part.suffix == ".part"  # not announced as complete
    assert [m["seq"] for m in read(part)] == list(range(10))


# --- Settings --------------------------------------------------------------------------


@pytest.mark.parametrize("settings, message", [
    ({"WS_URL": "ws://localhost/"}, "wss://"),
    ({"WS_URL": "wss:///path"}, "wss://host"),
    ({"RING_BYTES": "5000"}, "power of two"),
    ({"MAX_MESSAGE_BYTES": "4033", "RING_BYTES": "4096"}, "smaller than RING_BYTES"),
    ({"FLUSH_INTERVAL_S": "-1"}, "FLUSH_INTERVAL_S must be a number"),
    ({"FLUSH_INTERVAL_S": "5s"}, "FLUSH_INTERVAL_S must be a number"),
    ({"FILE_PREFIX": "../x"}, "FILE_PREFIX"),
    ({"WS_SUBSCRIBE_FILE": "/missing"}, "cannot open"),
    ({"SNAPSHOT_URL_FILE": "/etc/hostname"}, "https://"),
])
def test_wrong_settings_stop_the_program(start, settings, message):
    async def script(feed, ws):
        pass

    feed, recorder = start(script, **settings)
    assert recorder.process.wait(5) == 1
    assert message in recorder.log
    assert feed.connections == 0
