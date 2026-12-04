# Nikon Z 5 card-loaded rescue (SAPP): principles and method

[中文](README.md)

This repository explains how a broken MAIN firmware on a Nikon Z 5 (firmware C 1.50) can be repaired **without opening the camera**, through the stock boot loader's card-loaded program path (`SAPP*.BIN`). The method was tested on 2026-12-02 on a Z 5 that had been bricked on purpose.

> This repository provides repair documentation and offline log tools for a computer. The previously published camera-side programs were withdrawn on 2026-12-02 because the rear-LCD implementation used panel data and an initialisation sequence derived from stock firmware.
>
> Not affiliated with or endorsed by Nikon. No Nikon firmware, boot-loader or NOR dumps are included. Implementing this method yourself and running it on a camera erases and programs the camera's NOR flash; a mistake can leave the camera unable to start. Use at your own risk.

## Documents

| File | Content |
|---|---|
| This page | Findings, how to enter the rescue on a bricked camera, the safety checklist, what to look for on other models, dead ends |
| [docs/SAPP_DATA_IO.en.md](docs/SAPP_DATA_IO.en.md) | How SAPP reads and writes data: card reads, the card log (raw sector writes into a template file), NOR reads and writes, the timer mailbox, the card lamp, and how each gets back to a computer |

## Offline tools

- [Ca74 log template](tools/offline/ca74_template.py) creates an empty SAPPLOG.BIN and validates and reads an existing log. Use `python -B tools/offline/ca74_template.py make SAPPLOG.BIN` or `python -B tools/offline/ca74_template.py show SAPPLOG.BIN`.
- [Ca74 log file locator](tools/offline/ca74_logfs.c) uses a read-only callback to locate the log in FAT16, FAT32 or exFAT images and verify sector markers. Run `python -B tools/offline/test_ca74_logfs.py` with a C compiler named `cc` to test it on synthetic images.
- [C10 log decoder](tools/offline/decode_c10.py) reads an existing DIAG file and lists EX requests issued by MAIN and TFTBACK events. Use `python -B tools/offline/decode_c10.py DIAGnn.BIN`.

## 1. What was shown

- The Z 5's stock boot loader (`DSC BootLoader Ver.0.04`) has a card-loaded program path. After reset, if the sub-CPU (EX) has raised a certain GPIO, it loads `SAPP*.BIN` from card slot 1 and runs it from RAM. The file is recognised only by its last 16 bytes (`"SAPP"`, load address, device 3, model 6). There is no signature, encryption or CRC.
- On this path a rescue program can roll back MAIN only. It reads a firmware file from the card, compares NOR with it block by block, erases and programs only the blocks that differ, and hands control back to the stock firmware only after every check has passed.
- On a camera bricked on purpose (MAIN block 1 all FF), such a program wrote block 1 back and the camera recovered. A full NOR comparison against the pre-test backup afterwards showed only two settings blocks that change on every power cycle; the boot block was byte-identical and MAIN matched the firmware file exactly.
- **So: as long as the boot block and EX are intact, a broken MAIN can be repaired without opening the camera.** This may also hold for other Nikon Z models with the same kind of boot loader; each one needs its own check.

## 2. The key lesson: when to hold the keys on a bricked camera

- **Symptoms** (with MAIN broken):
  - holding the three keys (OK + MENU + zoom-in) and then switching ON does nothing: no lamp, even after a long power-off;
  - with the switch OFF, a full battery drains overnight;
  - USB charging in the camera does not work.
- **Cause:**
  - With MAIN broken, the main CPU is already powered before the switch is turned ON, stuck in a loop in the boot loader. Whether it is powered when the battery goes in, or because power-off never gets MAIN's handshake, is not yet known.
  - EX checks the three keys only once, in its power-up sequence, and releases the main CPU from reset in the same sequence. With the main CPU already running, switching ON does not run that sequence again.
- **What works:** switch OFF, insert the rescue card, **hold the three keys, then insert the battery**, keep holding for a few seconds, and release when the card lamp starts to flash.
- **Why a healthy camera does not show this:** with a working MAIN, every automatic power-up ends with MAIN's power-off handshake, so EX cuts the power and each switch-ON starts a fresh power-up with a key check. "The keys work on a healthy camera" does not mean the same handling works on a bricked one.

**Checks for other models:**
1. Find the key-combination check in the EX firmware and confirm which power-up path calls it.
2. Confirm whether releasing the main CPU from reset is in the same path.
3. Measure the current with the camera off in a bricked (or simulated bricked) state. If it is close to the idle current with the camera on, the main CPU is powered early, and the "hold the keys, insert the battery" method is needed.

## 3. Safety checklist for a rescue program

1. **Prepare the rescue card in advance and accept it on a healthy camera.** The card holds the rescue program and the firmware file to restore (renamed so the firmware-update menu does not pick it up). Run it once on a healthy camera: zero differences, zero writes, and a normal hand-off.
2. **Identify the boot loader first.** The rescue program calls boot-loader functions at fixed addresses, so it first checks the boot block's CRC-32 (`0x3A49FEA7` for the version we verified) and stops without calling anything if it differs.
3. **Check the file.** Its size and CRC must equal the values built into the program, or nothing is written. To restore stock, the expected values are those of the stock C 1.50 MAIN extracted from Nikon's official firmware package (34,603,578 bytes).
4. **Lock the range.** Only MAIN blocks may be written. The boot block and the settings and calibration areas are hard-coded as read-only, checked at compile time and at run time.
5. **Difference mode.** Compare block by block and erase and program only the blocks that differ. A healthy camera always sees zero writes.
6. **Write as the chip datasheet and the stock driver do:** the same command sequence and bus timing; read every word back after writing, and retry once on failure.
7. **No hand-off unless it is safe.** Hand back to the stock firmware only after all of MAIN has been verified. Otherwise loop on an error code; never jump into a broken MAIN.
8. **Test offline first.** Cold-boot the whole path in an emulator (for example Unicorn) with the boot loader read from the camera, and pass every case before touching the camera: a cold start with broken MAIN, power loss halfway through, a wrong file, a wrong range, a mount failure.
9. **Back up the whole NOR before and after.** Read it twice, compare the two reads, then compare with the pre-rescue backup block by block.
10. **Leave a record.** A bricked camera has no USB, so write the progress to a log file on the card (see section 4 of [docs/SAPP_DATA_IO.en.md](docs/SAPP_DATA_IO.en.md)) and read it back with a card reader.

## 4. What to find out

| Item | On the Z 5 | What to look for on another model |
|---|---|---|
| Entry condition | The boot loader checks bit 9 of `0x0428201C` at `0x10011B48`; EX raises it through PE1 | The GPIO branch in the boot loader's reset path |
| EX key check | `0x08032A00` in the power-up sequence `PowMg 0x08032B64`: direct keys plus a matrix scan | The power-up sequence in the EX firmware |
| File format | Last 16 bytes of the file, `<4sIBB6s>` | The boot loader's trailer check |
| Run-time state | MMU and caches off; all cores enter and the secondary cores must return to their wait loop; stack in on-chip SRAM; hand-off by returning to the boot loader's hand-off point | The boot loader's state around the jump |
| Card reads | Call the boot loader's own SD driver and file interface; turn the MMU back on first and clear the host-init flag | The same |
| Card writes | The boot loader's file write is a stub; use its SD driver's sector write, only inside a template file placed on the card beforehand | CMD24/CMD25 in the SD driver |
| NOR | 16-bit parallel NOR, AMD command set, 128 KiB blocks, 1 KiB write buffer (Micron MT28EW512ABA) | Chip ID, CFI |
| Debugging without a screen | Card-lamp codes; a timer-register mailbox whose values survive into the stock firmware and can be read over USB | Spare timer channels |

## 5. Dead ends

- At first the "no lamp with the three keys" symptom was taken to mean a broken EX or boot block, and a day went into a chip-programmer plan and talks with a repair shop. Measuring the power-off current would have pointed to the always-powered main CPU much sooner.
- Calling the NOR driver inside the stock environment with the MMU on sent the commands into the RAM copy of MAIN: the start-up page table maps part of `0x10000000` to RAM. With the MMU off and physical addresses, the rescue program avoids this.
- The rescue itself needs no rear LCD: the card-lamp codes and the card log are enough.

## 6. Limits

- Verified on one Z 5 (C 1.50) only. Why the main CPU is powered early is explained only by static analysis, not measured with an oscilloscope or a debugger.
- If the boot block (block 0) or EX is broken, this method does not work; the chip has to be removed and written with a programmer.
- A rescue program writes NOR. Always make a full backup first and accept the rescue card on a healthy camera before using it on a bricked one.
