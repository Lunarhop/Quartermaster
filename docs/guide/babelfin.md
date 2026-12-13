# BabelFin and CardConverter V2 bench work

**Status: published pinouts compared; physical UART operation is not yet verified.** Rabbit-Labs BabelFin and the JustCallMeKoko C5 Flipper adapter are the first available bench combination. This work adds a read-only diagnostic tool and a test procedure. It does not add a working BabelFin serial mode to Quartermaster 1.5.3.

## The 18-pin headers match

The [Rabbit-Labs pin table](https://rabbit-labs.com/product/the-babel-fin/) and [CardConverter V2 A1 table](https://github.com/valleytechsolutions/CardConverter-V2#flipper-style-header-a1) assign the same host signals to all 18 contacts. These are connector contact numbers, not ESP32 GPIO numbers. Ground contacts are grouped below. The 3.3 V regulators and power capacity are not established as identical by a pinout match.

| Flipper-style contact | Signal on both adapters | ADV GPIO | Zero GPIO |
| --- | --- | --- | --- |
| 1 | 5 V output | 5VOUT | 5VOUT |
| 2 | MOSI | 14 | 10 |
| 3 | MISO | 39 | 9 |
| 4 | SPI CS | 5 | 7 |
| 5 | SPI clock | 40 | 11 |
| 6 | B2 | 6 | 22 |
| 7 | C3 | 4 | 23 |
| 8, 11, 18 | Ground | GND | GND |
| 9 | Regulated 3.3 V | 3.3 V | 3.3 V |
| 10, 12, 17 | Unconnected | NC | NC |
| 13 | Header TX label | 15 | 15 |
| 14 | Header RX label | 13 | 14 |
| 15 | SDA | 8 | 2 |
| 16 | SCL | 9 | 3 |

Rabbit-Labs marks Zero GPS/ESP32 serial use as unsupported with a TX/RX caveat. See the [complete UART-path review](cardconverter-v2.md#shared-uart-compatibility-requirement-on-cardputerzero). Matching tables establish equal routing, not successful communication with a particular accessory.

The required end-to-end connection is Zero GPIO14 TX to C5 RX, and Zero GPIO15 RX to C5 TX. The C5 adapter's header-to-chip routes must be verified before selecting firmware or prescribing a crossover. Labels alone do not establish that path.

## The 2-by-4 connectors differ

Do not substitute a CardConverter V2 J2 pin-number recipe for BabelFin's radio socket. Use each manufacturer's indicated connector view; rotating a diagram is not a compatibility check.

| Contact | BabelFin radio socket | CardConverter V2 J2 |
| --- | --- | --- |
| 1 | GND | 3.3 V |
| 2 | 3.3 V | GND |
| 3 | Zero GPIO23 | Zero GPIO26, with IR disabled |
| 4 | Zero GPIO26 | Zero GPIO23 |
| 5 | Clock, GPIO11 | MOSI, GPIO10 |
| 6 | MOSI, GPIO10 | Clock, GPIO11 |
| 7 | MISO, GPIO9 | Unconnected |
| 8 | Unconnected | MISO, GPIO9 |

CardConverter V2 also has its switchable IR receiver. These differences need separate accessory profiles even though the 18-pin header matches. SPI peripherals need their own drivers and display-bus coordination; this work does not add CC1101 or nRF24 operation.

## Read the host state without changing it

Use [`tools/flipper_adapter_check.py`](../../tools/flipper_adapter_check.py) from this branch. It runs with standard Python 3 and does not require root or a firmware installation. The adapter can stay disconnected for this check.

From a repository checkout on the CardputerZero:

```sh
python3 tools/flipper_adapter_check.py --adapter babelfin --json
```

Select `--adapter cardconverter-v2` for that board. The selection is a label for the report, not automatic detection of a passive PCB. A downloaded copy can also run directly as `python3 flipper_adapter_check.py --adapter babelfin --json`.

The report reads the existing GPIO/USB switch and expansion-power controls, resolves the UART using device metadata and reports a matching kernel-console assignment. It never opens a serial device, changes power or pin routing, changes Quartermaster settings, starts a radio probe or flashes the C5. It omits unrelated kernel boot arguments.

An exit status of zero means a report was produced. It does not mean a board passed. `uart_qualified` remains false even when the host controls look normal. It cannot measure voltage, current capacity or continuity, identify the installed PCB, or establish which applications own the serial port.

## First physical checks

1. Remove the adapter from the host, disconnect the C5 and all power cables. Record the adapter and C5 DevKit revisions. Use a meter on the disconnected adapter, not a powered system.
2. Check the published UART routes: header 13 to EXT 14, and header 14 to EXT 12. Also check for an unintended short between those contacts. Report measurements separately from the manufacturer's table.
3. With the C5 adapter separately unpowered, trace header 13 and 14 to the DevKit's actual RX/TX contacts. Record GPIO numbers and firmware pin assignments. This establishes whether the complete connection meets TX-to-RX in both directions.
4. Verify power and jumper requirements against the actual module before joining powered boards. Do not assume safe simultaneous USB and header power.
5. After a compatible UART path is established, qualify a bounded identity/status exchange before radio collection. Reserve the UART from GPS, keep the shared pins in GPIO mode and prevent cap probes before enabling this as an application profile.
6. Validate logging, alerts, USB GPS, saving and reconnect recovery, then compare sustained-load responsiveness with the existing setup. Keep the normal USB board and LoRa-cap regression checks from the [integration plan](cardconverter-v2.md).

Quartermaster Node firmware is the proposed first C5 protocol. An accessory already running Marauder does not become a Quartermaster Node merely by fitting the connector. Firmware replacement, recovery and the board-specific pins must be documented before flashing.
