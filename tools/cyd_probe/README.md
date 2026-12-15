# CYD detection probe

On the computer running the app, Detect CYD panel writes a probe to the ESP32.
This overwrites the board's current firmware. Flash working firmware again after detection.

The probe reads the display controller over SPI and checks for a touch controller on I2C.
If the app identifies a Cheap Yellow Display (CYD), it suggests a Marauder variant.
Confirm the panel before choosing a build. The wrong build can leave the screen blank
or mirrored, for example when an ILI9341 build runs on an ST7789 panel.

CYD boards share the same ESP32 chip. Neither esptool nor the bootloader can identify
the display from the chip alone.

> Reading the panel over SPI requires a connected MISO line. On the CYD this is GPIO12,
> an ESP32 boot-strapping pin that sets the flash voltage. Many boards leave it disconnected.
> On those boards the ID registers (`0xD3` and `0x04`) and sometimes the `0x09` status
> register always return zero. The probe cannot identify the panel and may not distinguish
> a CYD from a bare ESP32. Firmware cannot fix missing wiring. Choose the variant manually.
> On one 2.8" USB-C CYD the ESP32 ran but the display stayed dark.

## What it reports

The probe repeats the report over serial at 115200 baud.

```
=====CYD_PROBE=====
CYD=yes CONF=high CONTROLLER=ST7789 TOUCH=resistive
VARIANT=cyd_2432S028_2usb
D3=0x00000000 04=0x00000000 09=0x00610000 alive=1 cap_i2c=0x00 LDR=2368
=====END=====
```

`src/core/cyd_detect.py` parses the last complete report. The sample above shows why
the app can report an unknown panel even when the probe reports high confidence.
The display answered, but neither the register values nor capacitive touch confirm the variant.

## How the probe identifies a panel

The register values come from CYD measurements (see `ropg/spi_lcd_read`).

| Signal | Meaning | Variant |
|---|---|---|
| `0xD3` read-ID → `93 41` | ILI9341, 240x320 | `cyd_2432S028` (2.8") |
| `0xD3` → `77 96` | ST7796, 320x480 | `cyd_3_5_inch` (3.5") |
| No recognized `0xD3` ID, `0x04` starts with `85..` | ST7789 2-USB | `cyd_2432S028_2usb` |
| No recognized `0xD3` ID, `0x04` starts with `81..` or fallback via capacitive I2C | ST7789 Guition | `cyd_2432S024_guition` |

Many ST7789 panels return zero for every ID register. If neither signature matches,
the probe uses touch type to distinguish between 2-USB and Guition boards.
A capacitive I2C controller (CST820/GT911/FT6x36) suggests Guition. Otherwise the probe guesses 2-USB.
The app treats that guess as ambiguous and asks you to choose the panel manually.

A bare ESP32 can also return `0xD3 = 0`. Without a recognized ID, the probe checks
whether repeated `0x09` reads agree and the status byte differs from both `00` and `FF`.
A stable response gives medium confidence, or high confidence if the light sensor
on GPIO34 also reads in the middle of its range. A midrange reading alone gives low
confidence, which the app reports as an unknown panel. With neither signal the probe reports `CYD=no`.

## Build and bundle the probe

Run PlatformIO from this directory.

```sh
pio run                                    # builds .pio/build/esp32dev/{bootloader,partitions,firmware}.bin
```

From the repository root, merge the binaries into one image for offset 0x0.

```sh
BA=~/.platformio/packages/framework-arduinoespressif32/tools/partitions/boot_app0.bin
B=tools/cyd_probe/.pio/build/esp32dev
python -m esptool --chip esp32 merge-bin -o src/config/probes/cyd_probe.bin \
  --flash-mode dio --flash-freq 40m --flash-size 4MB \
  0x1000 "$B/bootloader.bin" 0x8000 "$B/partitions.bin" 0xe000 "$BA" 0x10000 "$B/firmware.bin"
```

`build.py` bundles `src/config/probes/` into the installer.
