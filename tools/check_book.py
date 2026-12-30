"""Checks that the order book can be rebuilt from a Bitstamp recording.

    zstd -dc capture/*.zst | python3 tools/check_book.py

It starts from each snapshot, applies the changes recorded after it, and compares the
result with the next snapshot: every order, with its side, price and amount.
"""
import json
import sys

# A snapshot is recorded a little after it was taken, so the last changes have to wait:
# they may be newer than the next snapshot. In microseconds.
LOOK_BACK = 60_000_000


def time_of(data):
    return int(data["microtimestamp"])


def read_snapshot(message):
    return {order: (side, float(price), float(amount))
            for side, name in enumerate(("bids", "asks"))
            for price, amount, order in message[name]}


def apply(book, event, data):
    if event == "order_deleted":
        book.pop(data["id_str"], None)
    else:
        book[data["id_str"]] = (data["order_type"], float(data["price"]), float(data["amount"]))


def main():
    book = None  # None until the first snapshot after each connection
    changes = []  # not applied yet, in order of arrival
    compared = wrong = 0
    for line in sys.stdin:
        message = json.loads(line)["message"]
        event = message.get("event", "")
        if event == "bts:subscription_succeeded":
            book, changes = None, []  # what happened during the cut is unknown
        elif event.startswith("order_"):
            changes.append((event, message["data"]))
            # Without a book there is nothing to apply them to: only the last ones matter.
            if len(changes) > 100_000:
                last = time_of(message["data"]) - LOOK_BACK
                for old in changes:
                    if book is not None and time_of(old[1]) <= last:
                        apply(book, *old)
                changes = [c for c in changes if time_of(c[1]) > last]
        elif "bids" in message:
            taken = time_of(message)
            snapshot = read_snapshot(message)
            if book is not None:
                for change in changes:
                    if time_of(change[1]) <= taken:
                        apply(book, *change)
                different = sum(book.get(order) != snapshot.get(order)
                                for order in book.keys() | snapshot.keys())
                compared += 1
                wrong += different > 0
                print(f"{message['timestamp']}: {len(snapshot)} orders, {different} different")
            book = snapshot
            changes = [c for c in changes if time_of(c[1]) > taken]
    print(f"{compared} snapshots compared, {wrong} with differences")
    return 1 if wrong or not compared else 0


if __name__ == "__main__":
    sys.exit(main())
