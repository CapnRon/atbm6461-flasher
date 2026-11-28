#!/usr/bin/env python3
import sys
import time
import serial

PORT = "/dev/ttyACM0"

def send(cmd, wait=0.8):
    ser = serial.Serial(PORT, 115200, timeout=0.2)
    time.sleep(0.2)
    ser.reset_input_buffer()
    ser.write(cmd.encode())
    ser.flush()
    end = time.time() + wait
    buf = b""
    while time.time() < end:
        buf += ser.read(ser.in_waiting or 1)
    ser.close()
    text = buf.decode("utf-8", "replace").strip()
    print(f"{cmd}: {text if text else '(no output)'}")
    return text

def set_level(pin, level, current):
    if current.get(pin) != level:
        return send(pin)
    print(f"{pin}: already {level}")
    return current

def parse(text):
    out = {}
    for tok in text.replace(",", " ").split():
        if "=" in tok and tok.startswith("GPIO"):
            k, v = tok.split("=", 1)
            out[k[-1]] = v.strip()
    return out

if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0] == "status":
        send("s")
    else:
        for c in args:
            send(c, 1.0 if c != "t" else 5.0)
