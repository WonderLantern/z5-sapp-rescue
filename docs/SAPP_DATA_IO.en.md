# How SAPP reads and writes data

[中文](SAPP_DATA_IO.md)

This note explains how the card-loaded program (SAPP) on a Nikon Z 5 (C 1.50) reads and writes data **without an operating system and without help from the stock firmware**, and how each kind of data gets back to a computer. All addresses come from the Z 5 C1 boot loader and the C 1.50 MAIN firmware. Check every one again on another model.

## 1. Where SAPP runs

- **Loading.** At power-up the sub-CPU (EX) sees the three keys held (OK + MENU + zoom-in) and raises GPIO `0x0428201C` bit 9 on the main CPU. The boot loader then reads `SAPP.BIN` from card slot 1 to `0x40100000` and jumps into it.
  - The file is recognised only by its last 16 bytes: `"SAPP"`, the load address, device 3, model 6. There is no signature and no encryption.
- **State on entry.** The MMU and caches are off. All cores enter, and the secondary cores must go straight back to waiting. Interrupts are off, and the boot loader has already reset the storage controller.
- **What is available.**
  - The boot loader's code is still in NOR, and its functions can be called.
  - The 48 MHz counter (`0x04266000 |= 3`, read through `CNTPCT`) gives timing.
  - The card lamp is `0x04282020` bit 9.
- **Hand-off.** SAPP returns to the boot loader's hand-off point, which jumps into MAIN at `0x10020000`. This path **skips** the boot loader's own check of MAIN's first word, so a rescue program must decide for itself whether MAIN is safe to enter.

## 2. Overview

| Data | What SAPP does | How it reaches a computer |
|---|---|---|
| Read files from the card | Re-runs the boot loader's init and borrows its SD driver and file system | — |
| Write to the card (rescue log) | The boot loader cannot write files, so SAPP **writes raw sectors** with its SD driver, only inside a template file placed on the card beforehand | Card reader; opens in any text editor |
| Read NOR flash | NOR is mapped at `0x10000000`; plain memory reads | Through the log or the mailbox |
| Write NOR flash | Stock AMD command sequence, MAIN area only | Read the whole NOR over USB after the rescue and compare |
| Timer mailbox | Values written into spare timer-channel registers survive the hand-off | USB (PTP) register read |
| Card lamp | Flash counts and long/short patterns | Look at it, record video |

## 3. Reading files from the card

Before the boot loader jumps into SAPP it cleans up: interrupts off, handlers unregistered, storage controller reset. To read the card, SAPP **re-runs the same init**, in the order of the boot loader's main flow `0x100087C8`:

1. Early init `0x1000A45C`, which rewrites the whole GPIO table. Then the card-lamp pin `0x10001668(0x89)`, and the interrupt controller `0x10000634` (GIC; enables interrupts at the end).
2. Register the timer interrupt with `0x100006AC(29, 0x100007C0)` and start the 1 ms tick with `0x10000778`. The storage driver's delays and waits depend on this tick.
3. UART `0x10000814`; then `0x10008B54`, `0x100008D8` (releases the storage block from reset) and `0x1000197C`.
4. SD setup `0x1000805C`. Then **clear the host-init flag `0x7F00230C`**.
   - The boot loader's cleanup resets the storage hardware but leaves this flag set.
   - If the flag stays set, the next steps assume the card is still powered and PCIe/SD already configured, and the mount waits forever for an interrupt.
5. Detect the card with `0x10003904`.
6. **Turn the MMU back on.** Use the boot loader's level-1 table in NOR at `0x10014000` (check its checksum first), then set TTBR0, DACR and SCTLR M/C/I.
   - Reason: the boot loader's card code contains an unaligned load (`0x100043D4`), which faults with the MMU off.
7. Mount the card as `A:` with `0x10008090(4)`, then read a whole file into memory with `0x10008200(path, buffer, max)`. exFAT (camera-formatted) and FAT both work.
8. **Clean up afterwards.**
   - Call `0x100085AC`: interrupts off, MMU off, storage block reset.
   - Then restore GPIO and clocks to their state at SAPP entry, and hand off.

This is how the rescue program reads `A:\Z5MAIN.BIN` (34 MB). On the camera, reading and comparing MAIN takes about 49 s from SAPP entry.

## 4. Writing to the card: the rescue log

### 4.1 Why it cannot just write a file

The boot loader's file write `0x1000B85A` is a stub that immediately returns `0x80002010`. Its whole-file write wrapper `0x10008250` opens the file in mode `0x301` and calls the stub, so it writes nothing either. The boot loader only needs to read firmware, and file writing was compiled out.

Its **SD driver**, however, is complete:
- Sector read: `0x100068C8(slot, lba, count, buffer)`, using CMD17/CMD18.
- Sector write: `0x10006D74(slot, lba, count, buffer)`.
  - It uses CMD25 (multi-block write, command word `0x193A`) with an automatic stop command.
  - It cleans the buffer from the cache first and returns 0 on success.
  - Nothing in the boot loader calls it.

The file system uses slot 0. LBAs count from the first sector of the card, partition table included.

### 4.2 Writing only into a template file

Raw sector writes bypass the file system. To make sure nothing else on the card can be overwritten, it works like this:

1. **A template file is placed on the card from a computer.** `A:\SAPPLOG.BIN` is exactly 32 KiB = 64 sectors, generated on a computer in the format below.
   - Each sector starts with a 16-byte marker line: `#Z5LOG` + 2-digit sector index + 6-digit file nonce + CRLF, for example `#Z5LOG071FB868`.
   - The remaining 496 bytes of each sector are spaces, so the whole file is plain text.
2. **SAPP finds the 64 sectors itself, read-only**:
   - Read sector 0. If it is a partition table, take the first partition and read its boot sector.
   - Recognise exFAT (the `EXFAT` signature) or FAT16/FAT32 (BPB fields).
   - Find `SAPPLOG.BIN` in the root directory. On exFAT this is a file entry set (0x85/0xC0/0xC1), with the name matched case-insensitively; on FAT it is an 8.3 entry. Deleted entries are skipped.
   - Turn the file's clusters into sector numbers, following either the exFAT "contiguous" flag or the FAT chain.
   - The file must be exactly 32 KiB, and every sector's marker must carry its own index and the same nonce.
3. **Each sector is checked again before it is written.** SAPP reads the sector, confirms the marker, and then writes the new content. The marker is kept, so the template can be reused.
4. If the file is missing, the size is wrong or any marker does not match, **nothing is written**, and the rescue continues as usual.

**Worst case.** Suppose the parser computes a wrong location on some card. The sector it finds would not start with this file's own marker, so the result is "no write", not overwritten data. Only file content changes; directory entries, the FAT and the allocation bitmap are never touched, so the file-system structure stays intact. After the camera test, a read-only Windows `chkdsk` reported no problems.

### 4.3 When the log is written and what it holds

The whole log is rewritten twice:
- **PRE**: after MAIN has been compared and blocks differ, **before any NOR write**. The MMU is still on at this point. If something goes wrong during the NOR write, the card already holds the state from just before.
- **FINAL**: before the hand-off or before the error loop. If NOR was just written (which turns the MMU off), the MMU is turned on again first.
- With an unknown boot loader (error 5), the card driver has not been initialised yet, so nothing is written.

The text contains:
- the phase and the time since SAPP entry;
- the boot-block CRC and its expected value;
- the results of card setup, detection, MMU and mount;
- the size and CRC of `Z5MAIN.BIN` and their expected values;
- the list of MAIN blocks that differ;
- blocks written and verified, the failing block and the retry count;
- the result: hand-off, or the error code;
- the raw timer mailbox, the EX strap register `0x0428201C`, and the log's sector numbers.

### 4.4 Reading it back

Power off and put the card in a computer. `SAPPLOG.BIN` opens in any text editor, with one marker line at the start of each sector. A log read back from the camera:

```
Z5 SAPP RESCUE LOG  Ca74  phase FINAL  write #1
time since SAPP start: 49111 ms
boot block CRC-32: 3A49FEA7 (expected 3A49FEA7) OK
card: SD setup ok, card detected, MMU on (code 0), mount ok, 1 ms ticks in 50 ms: 50
Z5MAIN.BIN: size 34610698 CRC-32 929C1252 (expected 34610698/929C1252) OK
MAIN compared with Z5MAIN.BIN: differing blocks 0
write: nothing to write
result: handoff to MAIN
```

A bricked camera has no USB, so the card reader is the only way back. Our modified firmware's USB file read allows only a few fixed file names, and `SAPPLOG.BIN` is not one of them.

### 4.5 Creating, validating and reading logs on a computer

Run the [Ca74 log template tool](../tools/offline/ca74_template.py) from the repository root. The first command creates an empty 32 KiB template and refuses to overwrite an existing file. The second reads either an empty template or a log copied back from the card. It checks the file size, the indices of all 64 sectors and the shared nonce, then prints the log text with the sector markers removed.

```sh
python -B tools/offline/ca74_template.py make SAPPLOG.BIN
python -B tools/offline/ca74_template.py show SAPPLOG.BIN
```

The [log locator](../tools/offline/ca74_logfs.c) finds the template sectors in FAT16, FAT32 and exFAT images through a read-only callback. Run the [synthetic image tests](../tools/offline/test_ca74_logfs.py) with `python -B tools/offline/test_ca74_logfs.py` and a C compiler named `cc`. The 12 offline cases cover fragmented files, deleted entries with the same name, damaged markers and missing files, among other cases. These tests verify log location and marker validation.

## 5. NOR flash

**Reading.** NOR is mapped at `0x10000000–0x13FFFFFF`. With the MMU off, SAPP reads it at its physical address. The rescue program uses these reads to compute region CRCs and to compare MAIN with the file.

**Writing** takes its commands from the chip datasheet and follows the stock driver's approach for timing and safeguards.
- **Chip.** Micron MT28EW512ABA: 16-bit parallel, AMD command set, 128 KiB erase blocks, 1 KiB write buffer.
- **Preparation.**
  - Clean and invalidate the D-cache (`0x10011DD0`), then turn the MMU and caches off with the boot loader's routine `0x10011EAC`.
  - Mask IRQ and FIQ. The boot loader's interrupt code runs from NOR, and NOR must not be read while it is being programmed.
  - Clear bit 3 of the bus control `0x04264000`.
  - Set the bus timing `0x04264020` to `0x153B0803`, the value MAIN uses when writing NOR. The boot loader's own value is `0x15080803`.
- **Erase.** `AA → 0xAAA`, `55 → 0x554`, `80`, `AA`, `55`, `30 → block address`. Then poll DQ7/DQ5 for up to 5 s.
- **Program.** Unlock, write `25` and the word count minus 1, up to 512 words, then `29` to confirm. Poll DQ7 of the last word. Buffers that are all `FFFF` are skipped.
- **Verify.** Read every block back after writing. On failure, retry the whole block once.
- **Limits.**
  - Only MAIN blocks 1–0x109 (`0x10020000–0x1213FFFF`) may be written, checked both at compile time and at run time. The boot block (block 0) and the settings and calibration areas are never written.
  - Only blocks that differ from the file are erased and programmed (difference mode), so a healthy camera always sees zero writes.
  - Afterwards the timing and bit 3 are restored, and 64 boot-block reference words are read back. They must match the values from before the write, or there is no hand-off.

## 6. The timer mailbox: no card needed

Before SAPP could write to the card, results were passed through the registers of spare timer channels 2 and 3.
- They are at `0x2C011200` and `0x2C011300`, offsets +0x04, +0x08, +0x2C and +0x3C.
- The stock MAIN does not touch these registers at start-up, so values written by SAPP are still there after the hand-off.
- Reading them needs a firmware extension that can read memory over USB (PTP). We used our own modified MAIN, which adds a read-only memory-read command to the stock PTP handler.

Limits: this only works when MAIN starts, and the values are lost at power-off. It suits acceptance tests on a healthy camera. A bricked camera needs the card log from section 4.

## 7. Card lamp

- N flashes before step N.
- Results are shown as long lights; 1.5 s means success.
- An error repeats "N flashes, 2 s pause", where N is the error code.
- The rear-LCD display has been withdrawn. The earlier implementation used panel initialisation data copied from the stock firmware and register sequences written down from a stock-firmware trace, which is not a clean-room implementation, so it is no longer described here.

## C10 diagnostic logs

Use the [C10 decoder](../tools/offline/decode_c10.py) with an existing C10 `DIAGnn.BIN` file to list the EX transmission requests issued by MAIN and rear-LCD backlight (TFTBACK) state events. The decoder reads a local file. Requests show what MAIN asked to send. They cannot establish whether EX received the request or a physical pin changed state.

```sh
python -B tools/offline/decode_c10.py DIAGnn.BIN
```

## 8. Notes for other models

- **Writing to the card.**
  - First check whether the boot loader can write files.
  - If it cannot, look in its SD driver for a sector write (CMD24/CMD25 command words). Then use a template file and check the marker of every sector before writing it.
- **Reusing the boot loader's card driver.** Find out three things first: which flags its cleanup leaves behind, whether the MMU must be on again, and whether the interrupts and the tick are running.
- **Writing NOR.**
  - Take the command sequence from the chip datasheet (AMD command set); follow the stock driver's approach for bus timing and safeguards.
  - Try it read-only first, then on blank areas, and only then on real blocks.
