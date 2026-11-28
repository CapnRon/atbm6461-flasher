# BLE WiFi provisioning (recovered from the Septekon/AJCloud app)

Recovered from `net.ajcloud.septekon` (XAPK 2.0.26072902), class
`net.ajcloud.wansviewplus.main.device.add.bluetooth.BluetoothCmd`
(obfuscated `db.a`), with the matching GATT service on the ATBM6461.

## GATT

| item | UUID |
|---|---|
| service | `0000fac1-0000-1000-8000-00805f9b34fb` |
| write   | `0000fac2-0000-1000-8000-00805f9b34fb` |
| notify  | `0000fac3-0000-1000-8000-00805f9b34fb` |

The app scans for devices advertising that service (ScanFilter on fac1) and
parses version/wifiType/encryptionType from the advertisement.

## Entering the mode

`AT+BLE_SMT_START` on the MCU console prints `ble_smart_cfg_startup!` and
re-advertises as **AltoBeam** (the HID demo advertises as "HID Mouse").
`AT+BLE_SMT_STOP` leaves it.

## Frames (write to fac2)

Plaintext mode (device encryptionType == 0) uses flag byte 1; type 1 uses
an app-side cipher (`wc.i`, key = deviceSn UTF-8) that is not reversed yet.

```
start    [0, seq, 0, 0x11]
ssid     [1, seq, chk, 1, total_len, chunk_idx(1-based), 14-byte chunk]
passwd   [0, seq, 0, 2]  then
         [1, seq, chk, 2, total_len, chunk_idx(0-based), 14-byte chunk]
language [1, seq, chk, 4, len, data]
region   [1, seq, chk, 5, len, data]
end      [1, seq, 0, 0xEE]
```

* `seq` increments per packet, starting at 1.
* chunks are 14 bytes, zero-padded to 14 for the checksum.
* `chk = ((total_len + chunk_idx + sum(chunk14)) & 0xFF)`.
* the write is a normal GATT write-with-response per packet.

Ack: the MCU notifies `[flag, seq, 0, type, 0x00]` for every packet
(status 0). Observed for all of the above frames.

## Status on this unit

Frames are accepted (status 0) but the credentials are **not applied** while
the MCU is already provisioned (`ble_smart_info.step >= BUSY` guard in the
firmware). `AT+RESTORE` / `AT+FLASH_CONFIG_RESET` do not reliably clear the
stored SSID, so a true fresh-config test still needs the config sector
(0x1FFC00–0x200600) blanked — possible in ROM mode with a type-7 write.

Wired provisioning remains the reliable path:
`atbm6461.py provision --ssid … --psk …` (`AT+WIFI_JOIN_AP`).

## Tool

`src/ble_smartcfg.py --ssid … --psk … [--language en --region US]` sends the
frame sequence above (plaintext) and prints the ACK notifications.
