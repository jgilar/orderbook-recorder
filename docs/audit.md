# What was wrong although the tests passed

The first version of this program was written by a coding agent, and so were its tests: six scenarios that cut the connection, saturate the program or kill it. All six passed.

In production, though, some of the results were wrong. For example, reading the data in June 2026 I found finished files that could not be read to the end: the process had died and left them filled with zeros up to a multiple of 256 MB. There were 81.

After noticing that, and before publishing the program, I audited all of it with an agent. A suspicion only counted when it had been reproduced by running the program, not just by looking at the code. These are the ones that were confirmed.

## Problems in the tests

The six scenarios were run again, looking at what really happened in each one. Five did not test what they said:

| Scenario | What it said | What happened |
|---|---|---|
| N1 | It reconnects after a normal close and loses nothing | The fake server sent nothing after the reconnection |
| N2 | The same after a TCP reset | There was no reset. The call that had to cause it failed with `OSError: Protocol not available`, and the error stayed in a log |
| N8 | A burst fills the queue and nothing is lost | The queue never filled: 0 µs of waiting |
| P1 | It is stopped with `SIGTERM` under load | The signal arrived almost 5 seconds after the last message |
| P2 | It is killed with `SIGKILL` under load | The same: there was nothing left to lose |
| C1 | It holds a sustained load | It did |

Besides, the script built the program from a folder without a Dockerfile and hid the error, so it only worked on a computer where the image already existed.

## Problems in the program

| # | Problem | How it was reproduced | Now |
|---|---|---|---|
| 1 | It accepted a valid certificate of any other domain, so anyone able to redirect the connection could pass as the exchange | A server with a certificate for `attacker.example` passed as `ws.bitstamp.net`, and 538 of its messages were recorded | The name is checked too |
| 2 | Certificate checks could be turned off "only for localhost", but the condition looked for that text anywhere in the address | It accepted `wss://localhost.evil.test/` and `wss://evil.test/?x=://localhost` | The option no longer exists. The tests use their own certificate authority |
| 3 | It used memory already freed if the connection closed with the keep-alive timer running | AddressSanitizer: `heap-use-after-free` | That timer is gone. The WebSocket library sends the pings |
| 4 | When the writer failed, the process stayed connected without saving anything | An error was forced when the file grew: 12 seconds later the process was still there | The process ends with exit code 1 |
| 5 | A full disk killed it with `SIGBUS` and left a corrupt file | An 8 MB disk: exit code 135 and a 64 MB file that `zstd` rejects | It is reported as an error, what was already saved can be read, and failed attempts leave no empty files |
| 6 | A message larger than the queue stopped the recording forever | A 2 MB message with a 1 MB queue: nothing else was saved | The size is limited: the connection is closed and opened again |
| 7 | If the feed went quiet, the last messages stayed in memory | 50 messages, silence, and `SIGKILL` 6 seconds later, with writes due every second: 0 of 50 were saved | It writes on time even if nothing arrives |
| 8 | It did not notice a server that stopped answering with the connection open | Server frozen for 45 seconds: no reaction. Boost.Beast sets no idle limit for clients, and an earlier review had assumed that it did | It sends pings, and reconnects if there is no answer |
| 9 | It hammered a server that accepted the connection and closed it at once | 33 connections in 10 seconds | The wait keeps growing until a connection lasts |
| 10 | Starting twice in the same second overwrote the first file | 129 messages lost | A file is never overwritten |
| 11 | If the first address of the server did not answer, it never tried the next one | A name with two addresses, the first one mute: it never connected | Each address has its own time limit |

## Testing the tests

A test that passes proves little if nobody has seen it fail. So each protection was removed from the program, one at a time, to see whether some test noticed.

This check found what reading the tests had not. The first time, four changes went unnoticed. For example, the new test of the silent server passed without the fix, because it was the server that ended up closing the connection: the same mistake as in the old tests. A second review, given only the code, found five more protections that no test covered.

The tests were rewritten and completed. The changes are now a script, `tests/mutations.py`, so anyone can repeat the check. Its output is [mutations.md](mutations.md): the changes that make a test fail, and the protections that still have no test.

The first run of the script found one more. The test that kills the process passed without the periodic flush. Its feed was fast, and with a fast feed zstd soon fills a block and writes it on its own. The test now uses a slow feed, and fails without the flush.

## Design decisions

- **Files are written with `write()`, not `mmap`.** The first version reserved each file in advance and wrote to it as memory. That caused problem 5, and left files with a tail of zeros when the process was killed. Compressing 671 MB took 8.4 seconds of CPU with `mmap` and 8.2 with `write()`, so there was nothing to gain.
- **When the disk cannot keep up, it waits instead of dropping messages.** A gap that nobody sees is worse than a disconnection that is recorded.
- **A server that answers but sends nothing is treated as a cut.** Pings do not detect it, because they are answered. The price is that a market with no activity looks the same, and reconnecting for nothing loses about a second of data. So the limit comes from the data: leaving out one outage, the longest silence in 35 recorded days of the example was 143 seconds, and it waits 300. Other feeds need their own limit.
- **Every line has the time of arrival.** The first version recorded only what the exchange sent, so there was no way to know how late a message was.
- **The full order book is saved too.** The first version recorded only the changes that Bitstamp sends, so its recordings never say which orders were already there. The full book is asked for once the changes are arriving; asked for before, there could be a gap between both. `tools/check_book.py` proves it with real data, because it compares the rebuilt book with the next full one.
- **No keys.** The original also recorded feeds that need an account. That part was left out, so this version has no secrets to protect.
