"""Removes the protections of the program one at a time, to see whether a test notices.

    docker compose run --rm --build tests python3 tests/mutations.py > docs/mutations.md

Each change is applied to the copy of the code inside the container, the program is built
again and the test named next to it is run: it must fail. The changes of NOT_COVERED are
run against every test, and none may fail: they are the protections that have no test
yet, kept here so that nobody takes them for tested. Numbers given as arguments run only
those changes.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
CLIENT, WRITER, MAIN = "src/ws_client.hpp", "src/zst_writer.hpp", "src/main.cpp"
CONFIG, RING, CHECK = "src/config.hpp", "src/ring.hpp", "tools/check_book.py"

NO_WAIT_RESET = "if (Clock::now() - started > cfg_.backoff_max) backoff = cfg_.backoff_initial;"
SNAPSHOT_DUE = "if (connection == connections_ && now < next) continue;"
NEW_DAY_IN_TICK = "if (at_line_start_ && today() != file_day_) {"
DELETE_IF_EMPTY = "if (::lseek(fd_, 0, SEEK_END) == 0) ::unlink(part_path().c_str());"

# (file, what happens after the change, test that must fail, old, new, ...)
COVERED = [
    # Who the server is
    (CLIENT, "Accepts a certificate signed by anybody", "test_rejects_a_wrong_certificate",
     "tls_.set_verify_mode(ssl::verify_peer);", "tls_.set_verify_mode(ssl::verify_none);"),
    (CLIENT, "Accepts a valid certificate of another domain",
     "test_rejects_a_wrong_certificate",
     "        tls.set_verify_callback(ssl::host_name_verification(url.host));\n", ""),
    # Connecting
    (CLIENT, "Waits for ever for the first address of the server",
     "test_tries_the_next_address_when_the_first_does_not_answer",
     "            tcp.expires_after(kConnectTimeout);\n            co_await tcp.async_connect",
     "            co_await tcp.async_connect"),
    (CLIENT, "Gives up after the first address of the server",
     "test_tries_the_next_address_when_the_first_does_not_answer",
     "if (!error) break;", "break;"),
    (CLIENT, "Connects again at once, however often the server hangs up",
     "test_does_not_hammer_a_server_that_hangs_up",
     NO_WAIT_RESET, "backoff = cfg_.backoff_initial;"),
    (CLIENT, "Never waits longer between attempts",
     "test_does_not_hammer_a_server_that_hangs_up",
     "backoff = std::min(backoff * 2, cfg_.backoff_max);", ""),
    (CLIENT, "Goes on waiting the longest time after a connection that lasted",
     "test_a_connection_that_lasted_resets_the_wait",
     NO_WAIT_RESET, ""),
    # A connection that stops working
    (CLIENT, "Does not notice a server that stopped answering",
     "test_reconnects_when_the_server_goes_silent",
     "        timeouts.idle_timeout = cfg_.idle_timeout;\n", ""),
    (CLIENT, "Sends no pings, so it takes a quiet server for a dead one",
     "test_a_quiet_but_healthy_server_keeps_its_connection",
     "timeouts.keep_alive_pings = true;", "timeouts.keep_alive_pings = false;"),
    (CLIENT, "Stays connected to a server that answers but sends no data",
     "test_reconnects_when_the_server_answers_but_sends_no_data",
     "std::exchange(open_, nullptr)->close();", ""),
    (CLIENT, "Takes a feed that is sending data for one that sends none",
     "test_a_slow_feed_is_not_taken_for_a_dead_one",
     "            last_message_ = Clock::now();\n            if (!receiving_since_)",
     "            if (!receiving_since_)"),
    # What the server sends
    (CLIENT, "Has no limit for the size of a message",
     "test_too_large_or_binary_message_drops_the_connection",
     "beast::flat_buffer buffer(cfg_.max_message_bytes + 1);", "beast::flat_buffer buffer;",
     "buffer.size() > cfg_.max_message_bytes", "false"),
    (CLIENT, "Saves binary messages as if they were text",
     "test_too_large_or_binary_message_drops_the_connection",
     'if (!ws.got_text()) throw std::runtime_error("binary messages are not supported");',
     ""),
    (CLIENT, "Leaves the line breaks of a message, which then takes several lines",
     "test_one_line_per_message",
     "return c == '\\n' || c == '\\r';", "return false;"),
    (CLIENT, "Gives every line the time of the first message",
     "test_every_line_has_the_time_of_arrival",
     "        const auto received = ", "        static const auto received = "),
    # The queue between the two threads
    (CLIENT, "Drops the message when the queue is full, instead of waiting",
     "test_slow_writer_slows_the_server_down_without_losses",
     "} while (!ring_.try_push(line));", "} while (false);"),
    (RING, "Writes over messages that were not saved yet when the queue is full",
     "test_slow_writer_slows_the_server_down_without_losses",
     "        if (data.size() > capacity_ - (head - tail)) return false;\n", ""),
    (RING, "Loses the part of a message that goes past the end of the queue",
     "test_slow_writer_slows_the_server_down_without_losses",
     "        std::memcpy(buffer_.get(), data.data() + first, data.size() - first);\n", ""),
    # The full order book
    (CLIENT, "Asks for the full book before any change has arrived",
     "test_a_snapshot_after_every_connection_once_the_changes_arrive",
     "if (!receiving_since_ || now - *receiving_since_ < kSnapshotDelay) continue;",
     "if (connections_ == 0) continue;"),
    (CLIENT, "After a cut, asks for the full book before the changes arrive again",
     "test_a_snapshot_after_every_connection_once_the_changes_arrive",
     "            receiving_since_.reset();\n", ""),
    (CLIENT, "Does not ask for the full book again after a cut",
     "test_a_snapshot_after_every_connection_once_the_changes_arrive",
     SNAPSHOT_DUE, "if (connection != 0 && now < next) continue;"),
    (CLIENT, "Asks for the full book only once per connection",
     "test_the_snapshot_is_repeated",
     SNAPSHOT_DUE, "if (connection == connections_) continue;"),
    (CLIENT, "Has no limit for the size of the full book",
     "test_a_failed_snapshot_does_not_stop_the_recording",
     "        response.body_limit(cfg_.max_message_bytes);\n", ""),
    (CLIENT, "Saves the answer as the full book even when it is an HTTP error",
     "test_a_failed_snapshot_does_not_stop_the_recording",
     "response.get().result() != http::status::ok", "false"),
    (CLIENT, "Stops recording when the full book cannot be downloaded",
     "test_a_failed_snapshot_does_not_stop_the_recording",
     "std::cerr << \"[snapshot] failed: \" << e.what() << '\\n';",
     "std::cerr << \"[snapshot] failed: \" << e.what() << '\\n'; throw;"),
    # Stopping, and the writer failing
    (MAIN, "Stops without saving what is still in the queue",
     "test_sigterm_saves_what_is_still_in_memory",
     "        if (n == 0) {\n            if (stopping) break;",
     "        if (stopping) break;\n        if (n == 0) {"),
    (MAIN, "Stays up and connected after the writer has failed",
     "test_full_disk_ends_the_process_and_keeps_what_was_saved",
     "                client.stop();\n", ""),
    (MAIN, "Ends with exit code 0 after an error",
     "test_wrong_settings_stop_the_program",
     "        return 1;\n", "        return 0;\n"),
    # Writing to the disk
    (WRITER, "Writes to the disk only when the file is closed",
     "test_sigkill_loses_at_most_one_flush_interval",
     "} else if (frame_open_ && Clock::now() - last_flush_ >= flush_interval_) {",
     "} else if (false) {"),
    (MAIN, "Does not write on time when no messages arrive",
     "test_a_quiet_feed_is_flushed_too",
     "        writer.tick();\n", "        if (n != 0) writer.tick();\n"),
    (WRITER, "Does not force the data to the disk",
     "test_the_data_is_forced_to_the_disk_on_every_flush",
     '        if (::fdatasync(fd_) != 0) fail("fdatasync");\n', ""),
    (WRITER, "Does not force the name of a new file to the disk",
     "test_the_data_is_forced_to_the_disk_on_every_flush",
     "        sync_folder();\n        last_flush_ = Clock::now();",
     "        last_flush_ = Clock::now();"),
    (WRITER, "Does not force the final name of a file to the disk",
     "test_the_data_is_forced_to_the_disk_on_every_flush",
     "        std::filesystem::rename(part_path(), path_);\n        sync_folder();\n",
     "        std::filesystem::rename(part_path(), path_);\n"),
    (WRITER, "Gives a file its final name although closing it failed",
     "test_an_error_when_closing_a_file_ends_the_process",
     'if (::close(std::exchange(fd_, -1)) != 0) fail("close");',
     "::close(std::exchange(fd_, -1));"),
    (WRITER, "Leaves an empty file after every attempt on a full disk",
     "test_a_full_disk_does_not_fill_up_with_empty_files",
     "        " + DELETE_IF_EMPTY + "\n", ""),
    (WRITER, "Deletes the unfinished file after an error, with its data",
     "test_full_disk_ends_the_process_and_keeps_what_was_saved",
     DELETE_IF_EMPTY, "::unlink(part_path().c_str());"),
    # File names and days
    (WRITER, "Writes over the file of a previous run that started at the same instant",
     "test_restart_at_the_same_instant_keeps_both_files",
     "            if (!std::filesystem::exists(path_)) break;\n", "            break;\n"),
    (WRITER, "Lets two processes write to the same file",
     "test_two_processes_can_share_a_folder",
     "O_CREAT | O_EXCL", "O_CREAT | O_TRUNC"),
    (WRITER, "Keeps everything in one file, whatever the day",
     "test_new_file_every_utc_day",
     "if (fd_ >= 0 && today() != file_day_) {", "if (false) {",
     NEW_DAY_IN_TICK, "if (false) {"),
    (WRITER, "At midnight, puts the end of a half-written line in the new file",
     "test_new_file_every_utc_day",
     "            if (!at_line_start_) {", "            if (false) {"),
    (WRITER, "At midnight, closes the file without finishing the line",
     "test_new_file_every_utc_day",
     "            if (at_line_start_) close();", "            close();"),
    (WRITER, "Changes file at midnight only when a message arrives",
     "test_a_quiet_feed_changes_file_at_midnight_too",
     NEW_DAY_IN_TICK, "if (false) {"),
    # Settings
    (CONFIG, "Accepts an address that does not start with wss:// or https://",
     "test_wrong_settings_stop_the_program",
     "if (!url.starts_with(scheme)) {", "if (false) {"),
    (CONFIG, "Accepts a queue whose size is not a power of two",
     "test_wrong_settings_stop_the_program",
     "if ((c.ring_bytes & (c.ring_bytes - 1)) != 0) {", "if (false) {"),
    (CONFIG, "Accepts messages that can never fit in the queue",
     "test_wrong_settings_stop_the_program",
     "if (c.max_message_bytes + kLineOverhead > c.ring_bytes) {", "if (false) {"),
    (CONFIG, "Forgets that the time of arrival makes each message longer",
     "test_wrong_settings_stop_the_program",
     "kLineOverhead = 64", "kLineOverhead = 0"),
    (CONFIG, "Accepts a number followed by other characters",
     "test_wrong_settings_stop_the_program",
     "end != text.data() + text.size() || ", ""),
    (CONFIG, "Accepts a file prefix that points outside the folder",
     "test_wrong_settings_stop_the_program",
     "if (c.file_prefix.find('/') != std::string::npos) {", "if (false) {"),
    # The tool that checks the order book
    (CHECK, "`check_book.py` goes on with the old book after a cut",
     "test_check_book_finds_a_missing_change",
     "book, changes = None, []  # what happened during the cut is unknown", "pass"),
    (CHECK, "`check_book.py` applies changes that are newer than the full book",
     "test_check_book_finds_a_missing_change",
     "if time_of(change[1]) <= taken:", "if True:"),
    (CHECK, "`check_book.py` forgets the changes that are newer than the full book",
     "test_check_book_finds_a_missing_change",
     "            changes = [c for c in changes if time_of(c[1]) > taken]",
     "            changes = []"),
    (CHECK, "`check_book.py` ends with exit code 0 whatever it finds",
     "test_check_book_finds_a_missing_change",
     "return 1 if wrong or not compared else 0", "return 0"),
]

# (file, what happens after the change, why no test notices, old, new, ...)
NOT_COVERED = [
    (CLIENT, "Waits for ever for a server that accepts the connection and then says nothing",
     "No test has such a server",
     "        tcp.expires_after(kConnectTimeout);\n        co_await tls.async_handshake",
     "        co_await tls.async_handshake"),
    (CLIENT, "Waits for ever for a full book that never comes",
     "The test server always answers",
     "        tcp.expires_after(kConnectTimeout);\n\n        http::request",
     "\n        http::request"),
    (CLIENT, "Asks again 3 seconds after a failed full book, instead of 30",
     "The tests end before the second attempt",
     "kSnapshotRetry{30}", "kSnapshotRetry{3}"),
    (CLIENT, "Closes a new connection at once if the previous one had gone quiet",
     "In the tests the first message arrives at once",
     "        last_message_ = Clock::now();\n        open_ = ", "        open_ = "),
    (CLIENT, "Accepts a message one byte longer than the limit",
     "The test message is much longer",
     "buffer.size() > cfg_.max_message_bytes", "false"),
    (CLIENT, "Does not ask for TLS 1.2 or newer",
     "OpenSSL in the image already refuses older versions",
     "        SSL_CTX_set_min_proto_version(tls_.native_handle(), TLS1_2_VERSION);\n", ""),
    (CONFIG, "Accepts numbers outside their range",
     "The wrong numbers of the tests are not numbers at all",
     "value < min ||\n            value > max", "false"),
    (WRITER, "Saves no checksum in the files",
     "No test damages a file",
     "ZSTD_c_checksumFlag, 1", "ZSTD_c_checksumFlag, 0"),
]


def run(*command):
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=1800)


def build():
    result = run("cmake", "--build", "build")
    if result.returncode != 0:
        sys.exit("it does not build:\n" + result.stdout[-2000:])


def failing_tests(select=None):
    """Names of the tests that fail, out of all of them or of those that match `select`."""
    only = ["-k", select] if select else []
    result = run("pytest-3", "-q", "-p", "no:cacheprovider", "tests", *only)
    if result.returncode not in (0, 1):  # 5: no test has that name
        sys.exit(f"pytest could not run {select}:\n{result.stdout[-2000:]}")
    return sorted(set(re.findall(r"^(?:FAILED|ERROR) \S+::(\S+)", result.stdout, re.M)))


def try_change(file, what, pairs, select=None):
    path = ROOT / file
    original = path.read_text()
    changed = original
    for old, new in zip(pairs[::2], pairs[1::2]):
        if original.count(old) != 1:
            sys.exit(f"{what}: the text to replace is {original.count(old)} times in {file}")
        changed = changed.replace(old, new)
    path.write_text(changed)
    try:
        if file.startswith("src/"):
            build()
        return failing_tests(select)
    finally:
        path.write_text(original)


def main():
    changes = [(True, *change) for change in COVERED]
    changes += [(False, *change) for change in NOT_COVERED]
    chosen = [int(number) for number in sys.argv[1:]] or range(1, len(changes) + 1)
    if not sys.argv[1:] and (failed := failing_tests()):
        sys.exit(f"the tests fail before changing anything: {failed}")

    rows = {True: [], False: []}
    wrong = 0
    for number in chosen:
        covered, file, what, test_or_reason, *pairs = changes[number - 1]
        failed = try_change(file, what, pairs, test_or_reason if covered else None)
        print(f"{number}/{len(changes)} {what}: {', '.join(failed) or 'no test fails'}",
              file=sys.stderr, flush=True)
        wrong += covered != bool(failed)
        tests = "<br>".join(f"`{name}`" for name in failed) or "**none**"
        last = tests if covered else f"{test_or_reason}{'' if not failed else ': ' + tests}"
        rows[covered].append(f"| {number} | {what} | `{file}` | {last} |")
    build()  # back to the program as it was

    print("# Protections removed one at a time\n")
    print("A test that passes proves little if nobody has seen it fail. Each row is one "
          "change that removes a protection from the program. `tests/mutations.py` makes "
          "the change, builds the program again and runs the tests.\n")
    print("This file is the output of that script:\n")
    print("```bash\ndocker compose run --rm --build tests python3 tests/mutations.py "
          "> docs/mutations.md\n```\n")
    print("## Changes that make a test fail\n")
    print("| # | What happens after the change | File | Tests that fail |")
    print("|---|---|---|---|")
    print("\n".join(rows[True]))
    print("\n## Changes that no test notices\n")
    print("These protections have no test yet. Every test was run with each change, and "
          "all of them passed.\n")
    print("| # | What happens after the change | File | Why no test fails |")
    print("|---|---|---|---|")
    print("\n".join(rows[False]))
    print("\nThe queue between the two threads also depends on the order in which they "
          "read and publish its two cursors. The tests above cannot see that: the "
          "ThreadSanitizer command at the top of `tests/ring_test.cpp` can.")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
