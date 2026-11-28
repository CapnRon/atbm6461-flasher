#!/usr/bin/env python3
"""Set relay GPIO levels (not toggles).

usage: relayset.py 2=low 3=high 5=low
"""
import sys
import relay


def read():
    return relay.parse(relay.send("s"))


def main():
    want = {}
    for arg in sys.argv[1:]:
        pin, level = arg.split("=", 1)
        want[pin] = level.upper()
    cur = read()
    for pin, level in want.items():
        if cur.get(pin) == level:
            print(f"GPIO{pin}: already {level}")
            continue
        cur = relay.parse(relay.send(pin, 1.0))
        if cur.get(pin) != level:
            print(f"GPIO{pin}: FAILED to reach {level} (is {cur.get(pin)})")
            return 1
    print("relay: " + " ".join(f"GPIO{p}={v}" for p, v in read().items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
