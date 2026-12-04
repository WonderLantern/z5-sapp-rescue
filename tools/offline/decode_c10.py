#!/usr/bin/env python3
"""Print MAIN's EX transmission requests and TFTBACK events from a C10 DIAG file."""
import argparse
from pathlib import Path
import struct

OFFSET = 0x2D000
TX_COUNT = 256
TFT_COUNT = 64
TX_SIZE = 80
TFT_SIZE = 16


def parse(data):
    end = OFFSET + 32 + TX_COUNT * TX_SIZE + TFT_COUNT * TFT_SIZE
    if len(data) < end:
        raise ValueError("DIAG file shorter than the C10 trace area")
    magic, version, status, start, tx_count, tft_count, rejected, saved = struct.unpack_from(
        "<4s7I", data, OFFSET)
    if (magic, version) != (b"C10X", 1):
        raise ValueError("C10 trace missing or version unsupported")
    rows = []
    for i in range(TX_COUNT):
        pos = OFFSET + 32 + i * TX_SIZE
        seq, ms, info, size = struct.unpack_from("<4I", data, pos)
        if seq == 0 or not max(0, tx_count - TX_COUNT) < seq <= tx_count:
            continue
        channel, route, length = info & 255, (info >> 8) & 255, info >> 16
        if size != min(64, length):
            raise ValueError(f"invalid EX sample size at sequence {seq}")
        payload = data[pos + 16:pos + 16 + size].hex(" ").upper()
        rows.append((ms, seq, f"EX TX ch={channel} route={route} len={length} data={payload}"))
    for i in range(TFT_COUNT):
        pos = OFFSET + 32 + TX_COUNT * TX_SIZE + i * TFT_SIZE
        seq, ms, mask, states = struct.unpack_from("<4I", data, pos)
        if seq == 0 or not max(0, tft_count - TFT_COUNT) < seq <= tft_count:
            continue
        rows.append((ms, seq, f"TFTBACK mask=0x{mask:X} state={states & 255}->{states >> 8}"))
    return (status, start, saved, tx_count, tft_count, rejected), sorted(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("diag", type=Path)
    args = parser.parse_args()
    try:
        header, events = parse(args.diag.read_bytes())
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    status, start, saved, tx_count, tft_count, rejected = header
    print(f"install={status} start_ms={start} save_ms={saved} "
          f"tx_total={tx_count} tft_total={tft_count} rejected={rejected}")
    for ms, seq, description in events:
        print(f"{ms:10d} ms  #{seq:<6d} {description}")


if __name__ == "__main__":
    main()
