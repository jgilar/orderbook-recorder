# Protections removed one at a time

A test that passes proves little if nobody has seen it fail. Each row is one change that removes a protection from the program. `tests/mutations.py` makes the change, builds the program again and runs the tests.

This file is the output of that script:

```bash
docker compose run --rm --build tests python3 tests/mutations.py > docs/mutations.md
```

## Changes that make a test fail

| # | What happens after the change | File | Tests that fail |
|---|---|---|---|
| 1 | Accepts a certificate signed by anybody | `src/ws_client.hpp` | `test_rejects_a_wrong_certificate[localhost-False]`<br>`test_rejects_a_wrong_certificate[other.example-True]` |
| 2 | Accepts a valid certificate of another domain | `src/ws_client.hpp` | `test_rejects_a_wrong_certificate[other.example-True]` |
| 3 | Waits for ever for the first address of the server | `src/ws_client.hpp` | `test_tries_the_next_address_when_the_first_does_not_answer` |
| 4 | Gives up after the first address of the server | `src/ws_client.hpp` | `test_tries_the_next_address_when_the_first_does_not_answer` |
| 5 | Connects again at once, however often the server hangs up | `src/ws_client.hpp` | `test_does_not_hammer_a_server_that_hangs_up` |
| 6 | Never waits longer between attempts | `src/ws_client.hpp` | `test_does_not_hammer_a_server_that_hangs_up` |
| 7 | Goes on waiting the longest time after a connection that lasted | `src/ws_client.hpp` | `test_a_connection_that_lasted_resets_the_wait` |
| 8 | Does not notice a server that stopped answering | `src/ws_client.hpp` | `test_reconnects_when_the_server_goes_silent` |
| 9 | Sends no pings, so it takes a quiet server for a dead one | `src/ws_client.hpp` | `test_a_quiet_but_healthy_server_keeps_its_connection` |
| 10 | Stays connected to a server that answers but sends no data | `src/ws_client.hpp` | `test_reconnects_when_the_server_answers_but_sends_no_data` |
| 11 | Takes a feed that is sending data for one that sends none | `src/ws_client.hpp` | `test_a_slow_feed_is_not_taken_for_a_dead_one` |
| 12 | Has no limit for the size of a message | `src/ws_client.hpp` | `test_too_large_or_binary_message_drops_the_connection` |
| 13 | Saves binary messages as if they were text | `src/ws_client.hpp` | `test_too_large_or_binary_message_drops_the_connection` |
| 14 | Leaves the line breaks of a message, which then takes several lines | `src/ws_client.hpp` | `test_one_line_per_message` |
| 15 | Gives every line the time of the first message | `src/ws_client.hpp` | `test_every_line_has_the_time_of_arrival` |
| 16 | Drops the message when the queue is full, instead of waiting | `src/ws_client.hpp` | `test_slow_writer_slows_the_server_down_without_losses` |
| 17 | Writes over messages that were not saved yet when the queue is full | `src/ring.hpp` | `test_slow_writer_slows_the_server_down_without_losses` |
| 18 | Loses the part of a message that goes past the end of the queue | `src/ring.hpp` | `test_slow_writer_slows_the_server_down_without_losses` |
| 19 | Asks for the full book before any change has arrived | `src/ws_client.hpp` | `test_a_snapshot_after_every_connection_once_the_changes_arrive` |
| 20 | After a cut, asks for the full book before the changes arrive again | `src/ws_client.hpp` | `test_a_snapshot_after_every_connection_once_the_changes_arrive` |
| 21 | Does not ask for the full book again after a cut | `src/ws_client.hpp` | `test_a_snapshot_after_every_connection_once_the_changes_arrive` |
| 22 | Asks for the full book only once per connection | `src/ws_client.hpp` | `test_the_snapshot_is_repeated` |
| 23 | Has no limit for the size of the full book | `src/ws_client.hpp` | `test_a_failed_snapshot_does_not_stop_the_recording[answer1-body` |
| 24 | Saves the answer as the full book even when it is an HTTP error | `src/ws_client.hpp` | `test_a_failed_snapshot_does_not_stop_the_recording[answer0-HTTP` |
| 25 | Stops recording when the full book cannot be downloaded | `src/ws_client.hpp` | `test_a_failed_snapshot_does_not_stop_the_recording[answer0-HTTP`<br>`test_a_failed_snapshot_does_not_stop_the_recording[answer1-body` |
| 26 | Stops without saving what is still in the queue | `src/main.cpp` | `test_sigterm_saves_what_is_still_in_memory` |
| 27 | Stays up and connected after the writer has failed | `src/main.cpp` | `test_full_disk_ends_the_process_and_keeps_what_was_saved` |
| 28 | Ends with exit code 0 after an error | `src/main.cpp` | `test_wrong_settings_stop_the_program[settings0-wss://]`<br>`test_wrong_settings_stop_the_program[settings1-wss://host]`<br>`test_wrong_settings_stop_the_program[settings2-power`<br>`test_wrong_settings_stop_the_program[settings3-smaller`<br>`test_wrong_settings_stop_the_program[settings4-FLUSH_INTERVAL_S`<br>`test_wrong_settings_stop_the_program[settings5-FLUSH_INTERVAL_S`<br>`test_wrong_settings_stop_the_program[settings6-FILE_PREFIX]`<br>`test_wrong_settings_stop_the_program[settings7-cannot`<br>`test_wrong_settings_stop_the_program[settings8-https://]` |
| 29 | Writes to the disk only when the file is closed | `src/zst_writer.hpp` | `test_sigkill_loses_at_most_one_flush_interval` |
| 30 | Does not write on time when no messages arrive | `src/main.cpp` | `test_a_quiet_feed_is_flushed_too` |
| 31 | Does not force the data to the disk | `src/zst_writer.hpp` | `test_the_data_is_forced_to_the_disk_on_every_flush` |
| 32 | Does not force the name of a new file to the disk | `src/zst_writer.hpp` | `test_the_data_is_forced_to_the_disk_on_every_flush` |
| 33 | Does not force the final name of a file to the disk | `src/zst_writer.hpp` | `test_the_data_is_forced_to_the_disk_on_every_flush` |
| 34 | Gives a file its final name although closing it failed | `src/zst_writer.hpp` | `test_an_error_when_closing_a_file_ends_the_process` |
| 35 | Leaves an empty file after every attempt on a full disk | `src/zst_writer.hpp` | `test_a_full_disk_does_not_fill_up_with_empty_files` |
| 36 | Deletes the unfinished file after an error, with its data | `src/zst_writer.hpp` | `test_full_disk_ends_the_process_and_keeps_what_was_saved` |
| 37 | Writes over the file of a previous run that started at the same instant | `src/zst_writer.hpp` | `test_restart_at_the_same_instant_keeps_both_files` |
| 38 | Lets two processes write to the same file | `src/zst_writer.hpp` | `test_two_processes_can_share_a_folder` |
| 39 | Keeps everything in one file, whatever the day | `src/zst_writer.hpp` | `test_new_file_every_utc_day` |
| 40 | At midnight, puts the end of a half-written line in the new file | `src/zst_writer.hpp` | `test_new_file_every_utc_day` |
| 41 | At midnight, closes the file without finishing the line | `src/zst_writer.hpp` | `test_new_file_every_utc_day` |
| 42 | Changes file at midnight only when a message arrives | `src/zst_writer.hpp` | `test_a_quiet_feed_changes_file_at_midnight_too` |
| 43 | Accepts an address that does not start with wss:// or https:// | `src/config.hpp` | `test_wrong_settings_stop_the_program[settings0-wss://]`<br>`test_wrong_settings_stop_the_program[settings8-https://]` |
| 44 | Accepts a queue whose size is not a power of two | `src/config.hpp` | `test_wrong_settings_stop_the_program[settings2-power` |
| 45 | Accepts messages that can never fit in the queue | `src/config.hpp` | `test_wrong_settings_stop_the_program[settings3-smaller` |
| 46 | Forgets that the time of arrival makes each message longer | `src/config.hpp` | `test_wrong_settings_stop_the_program[settings3-smaller` |
| 47 | Accepts a number followed by other characters | `src/config.hpp` | `test_wrong_settings_stop_the_program[settings5-FLUSH_INTERVAL_S` |
| 48 | Accepts a file prefix that points outside the folder | `src/config.hpp` | `test_wrong_settings_stop_the_program[settings6-FILE_PREFIX]` |
| 49 | `check_book.py` goes on with the old book after a cut | `tools/check_book.py` | `test_check_book_finds_a_missing_change` |
| 50 | `check_book.py` applies changes that are newer than the full book | `tools/check_book.py` | `test_check_book_finds_a_missing_change` |
| 51 | `check_book.py` forgets the changes that are newer than the full book | `tools/check_book.py` | `test_check_book_finds_a_missing_change` |
| 52 | `check_book.py` ends with exit code 0 whatever it finds | `tools/check_book.py` | `test_check_book_finds_a_missing_change` |

## Changes that no test notices

These protections have no test yet. Every test was run with each change, and all of them passed.

| # | What happens after the change | File | Why no test fails |
|---|---|---|---|
| 53 | Waits for ever for a server that accepts the connection and then says nothing | `src/ws_client.hpp` | No test has such a server |
| 54 | Waits for ever for a full book that never comes | `src/ws_client.hpp` | The test server always answers |
| 55 | Asks again 3 seconds after a failed full book, instead of 30 | `src/ws_client.hpp` | The tests end before the second attempt |
| 56 | Closes a new connection at once if the previous one had gone quiet | `src/ws_client.hpp` | In the tests the first message arrives at once |
| 57 | Accepts a message one byte longer than the limit | `src/ws_client.hpp` | The test message is much longer |
| 58 | Does not ask for TLS 1.2 or newer | `src/ws_client.hpp` | OpenSSL in the image already refuses older versions |
| 59 | Accepts numbers outside their range | `src/config.hpp` | The wrong numbers of the tests are not numbers at all |
| 60 | Saves no checksum in the files | `src/zst_writer.hpp` | No test damages a file |

The queue between the two threads also depends on the order in which they read and publish its two cursors. The tests above cannot see that: the ThreadSanitizer command at the top of `tests/ring_test.cpp` can.
