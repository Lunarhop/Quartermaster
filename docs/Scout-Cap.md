# Scout Cap / Scout Pro: USB check and experimental node support

**Quartermaster's Scout profile is exclusive to the CardputerZero image.** The Waveshare DIY images, R36Max and other hosts do not offer Scout installation or use; their standard ESP32-C3, C5, C6 and S3 nodes remain available. A Scout identified on another host is excluded from scanning and flashing, rather than being offered a generic image. The Pi and R36Max packages omit the Scout firmware assets.

The Pingequa Scout contains an ESP32-C5 and ATGM336H GPS. Its manufacturer specifies Cardputer ADV compatibility;
Quartermaster's CardputerZero adaptation remains experimental. The local Quartermaster `1.5.6~rc5` candidate
adds a USB information check and retains RC4's Scout node firmware `1.3.1-scout.1`, with corrected node identity handling. That firmware has been built
but has not been flashed or accepted on physical hardware.

Earlier RC3 tests verified a complete USB first flash of node firmware `1.3.0-scout.1` and an update to
`1.3.0-scout.2` on one ESP32-C5 revision 1.2 with 4 MB flash and no PSRAM. The update preserved the NVS settings
partition byte for byte. Seated GPS detection was confirmed again on the restored baseline. Concurrent C5 node
operation with GPS, a physical cluster with remote nodes, and RC4 hardware acceptance remain unvalidated.

The GPS was already reporting a fix in Quartermaster before this work. The profile leaves the host GPS source, baud rate, top-board selection and power controls alone. **Always detach the Scout from the host before connecting the Scout USB-C port. Do not power it from USB and the top connector together.** This is the manufacturer's instruction, not an optional qualification step. See [Pingequa's Scout specification and power guidance](https://www.pingequa.com/products/cardputer-adv-scout-cap).

Both earlier `1.3.0-scout` firmware versions completed detached passive 5 GHz channel-52 sweeps without scan warnings or dropped
lines, initialized an empty ESP-NOW hub with pairing closed, and returned to USB-node operation. No remote peers
were admitted. No network records were received on that test channel, so this is not a reception-range or
network-discovery benchmark. Node firmware versions are separate from Quartermaster application versions.

## Check the Scout without reflashing

On CardputerZero, **Node > S Scout USB** reads the Scout's identity while keeping its installed firmware.
This is a local RC5 feature. The factory check has been tested with simulated Pingequa 1.1.0 replies.
Physical verification on an unmodified Scout is still pending.

**GPS locked but no C5 node while seated?** The two devices use different contacts on the top connector.
The current Quartermaster Scout image uses only the Scout's own USB socket for the C5. A GPS fix confirms
that a receiver has a position. It cannot establish which receiver supplied it or whether the C5 is connected.
With no available USB port the check shows the host GPS fix and the C5 link separately. Keep the Scout USB
socket empty while seated. Changing GPS settings or selecting another board profile will not connect the C5.
See [Pingequa's connector map](https://www.pingequa.com/products/cardputer-adv-scout-cap) and
[M5Stack's CardputerZero expansion interface](https://docs.m5stack.com/en/CardputerZero).

1. Stop any wardrive or Recon. Power off the CardputerZero and detach the Scout before connecting its USB cable.
2. Connect the detached Scout's USB socket to a CardputerZero USB host port, then start Quartermaster.
3. Open **Node** and press **S** for **Scout USB**. Select the Scout's native USB port. Many ESP32 devices
   use the same USB ID. If you cannot tell them apart, connect only the Scout for this check.
4. For an unidentified board, verify that the selected Scout is detached and powered only over USB.
   Choose **Check** and press **OK**. The default is **Cancel**.
5. Read the reported version. A factory Scout can also report its hardware revision, UART state, uptime and
   free memory. Press **OK** to return to the list or **Esc** to leave.

A Scout already running Quartermaster is identified from its existing USB node connection without sending
factory queries. For a selected unknown port, the check requests only `PING`, `IDENT` and, after identification,
`INFO`. A missing or inconsistent identity stops the check. If the port is busy, wait for the other operation
to finish and select the port again. A failed check alone is no reason to flash the board.

This check does not request a reset, flash, configure or pair the Scout. Factory firmware provides USB status
only. This check cannot import radio observations, create a node link or test the top connector.
Power everything off and disconnect Scout USB before reseating it for GPS use. Leave the working GPS
configuration unchanged.

The manufacturer's [Scout firmware repository](https://github.com/pingequalab/scout-cap-firmware) and
[official Scout web flasher](https://flash.pingequa.com/devices/scout-cap) document its factory firmware and recovery.
Flashing is a separate operation. You can skip it for this check.

## Connection and first installation

1. Power off the CardputerZero, disconnect its power, remove the Scout from the top connector and connect only the Scout's C5 USB socket to the flashing host. Keep it detached throughout USB flashing and USB node operation.
2. Use a Quartermaster build containing this experimental profile. Open **Node > Flash a node**, choose the Scout's native USB serial port, then select **Scout Cap / Pro C5**. An initial install replaces the C5's existing firmware and settings.
3. The flasher checks the ROM-reported chip. The Scout profile requires an ESP32-C5 and native USB; selecting it cannot override a different detected chip. GPS-marked ports are refused before flashing. Failure screens identify the stage and reason.
4. After writing and verifying, let the board restart. The native-USB C5 path uses a full-system watchdog reset. If the flasher says it is verified but the node still does not appear, keep it detached from the CardputerZero, unplug its USB for five seconds, and reconnect. Add it under **Node > My nodes**. It should identify as **Scout Cap**, with the node firmware version from the selected Scout image (`1.3.1-scout.1` in RC4).
5. For USB node communication, keep the Scout detached and attach its C5 USB socket to a CardputerZero USB host port. Use a separate GPS source for this detached arrangement. To reseat the Scout for its existing GPS connection, power everything off and unplug the Scout USB cable first.
6. The top connector alone is not an implemented C5 programming or node-data route in this candidate. Keep the GPS configuration that already works when reseated; check Hardware for a fresh fix and verify logged positions before relying on it.

An unknown USB port cannot distinguish a blank Scout from another native USB C5. Select the Scout profile explicitly for its first install. Once identified as a Scout, updates use its separate image automatically. The generic web flasher continues to offer the standard node images; it is not a Scout installer.

If the Scout already runs generic Quartermaster C5 firmware, select it in **Flash a node**, choose **First install**,
then choose **Scout Cap / Pro C5** and confirm the erase. This deliberately replaces its firmware and settings.
Ordinary **Update** keeps the existing profile and settings. Once the node identifies as Scout, its app flashing
flow retains the Scout profile, including when USB discovery finishes after the port list was opened.

During the bench tests, an ordinary RTS reset left the C5 answering its ROM download protocol rather than
starting the application. Espressif's supported watchdog reset restored application greetings without another
firmware write or a physical replug. Its [C5 reset documentation](https://docs.espressif.com/projects/esptool/en/latest/esp32c5/esptool/advanced-options.html)
explains why USB Serial/JTAG core resets can retain download mode. The app applies this reset only to a native-USB
C5 after its chip and security checks; other chips and serial bridges keep their existing reset paths.

## Top-connector transport status

The [manufacturer's pin table](https://www.pingequa.com/products/cardputer-adv-scout-cap) places the C5 UART1 TX (GPIO7) on EXT contact 5 and RX (GPIO6) on EXT contact 13, at 115200 baud. GPS uses separate EXT contacts 12 and 14. On CardputerZero the C5 contacts lead to host GPIO22 and GPIO7, not its usual GPIO14/15 UART. Selecting **Stamp C5 node** therefore does not provide the Scout connection and can take the working GPS UART away.

GPIO communication and application updates are under investigation, not implemented in RC5. The current Scout image leaves that UART disabled. A future GPIO transport needs its own host implementation and verified update/recovery path. The C5 ROM download UART is a different interface; a working application UART alone does not provide initial or recovery flashing.

## Use as a cluster hub

1. Add the USB-connected Scout in **Node > My nodes** and select it.
2. Turn **Hub for wireless nodes** on. Quartermaster keeps the chosen hub and pairing key in its existing node settings. It does not replace a different hub merely because the Scout was plugged in.
3. Use **Add a wireless node** and the existing pairing flow. Supported Quartermaster remote nodes request pairing by holding their own BOOT button for two seconds. The Scout's own GPIO button is disabled by this profile.
4. Start a short wardrive and confirm that remote-node sightings reach the log with the host's GPS position. Check reconnection after unplugging and reconnecting the hub.

A hub dedicates its radio to relaying the cluster; it does not also scan Wi-Fi. The other USB adapters and remote scanning nodes keep doing the scanning. Quartermaster supports one hub, up to 17 wireless nodes and up to 20 nodes overall. Changing hubs can require pairing the remote nodes again; the existing confirmation explains this.

## Per-node Wi-Fi bands

For a scanning node, **Node > My nodes > select node > Wi-Fi bands** offers **All supported**, **2.4 GHz only**, and, for a C5 that reports 5 GHz capability, **5 GHz only**. The choice is saved for that node and applied when channel assignments are recalculated. It is also limited by the wardrive's global band setting and the selected country.

ESP32-C3, C6 and S3 nodes remain limited to 2.4 GHz. ESP32-C5 does not provide 6 GHz scanning. Existing nodes default to all their supported bands. A C5 restricted to 5 GHz leaves 2.4 GHz coverage to other radios; with no other 2.4 GHz radio, that choice deliberately gives up that coverage. Wireless C5 nodes still use the cluster's 2.4 GHz transport channel to deliver observations even when their scan assignment is 5 GHz only.

## Firmware profile and build

The Scout application uses native USB Serial/JTAG. It does not initialize UART0, the Stamp-C5 GPIO UART, LED output pins or the GPIO button. It ignores saved LED pin choices and does not automatically become a wireless node when the USB host is absent. USB scanning and the existing USB hub protocol remain available.

This application restriction does not change the chip's ROM boot behavior or eFuses. It is not evidence of board-level electrical isolation. GPIO-only flashing and automatic boot/reset through the top connector remain unimplemented. Simultaneous USB and top-connector power is prohibited by the manufacturer.

From an activated ESP-IDF 5.5 environment:

```sh
cd firmware/quartermaster-node
sh build-scout.sh
```

The Scout candidate was compiled with ESP-IDF 5.5.5, matching its earlier firmware's SDK. Standard node firmware
`1.3.1` retains its separate ESP-IDF 5.5.6 build. The Scout script uses a separate `build-scout-c5` directory and
packages only into `quartermaster/assets/node/scout/` by default. An optional output directory, such as
`sh build-scout.sh ../../build/scout-node`, keeps a review build outside the bundled assets. Its manifest carries
the Scout profile and native-USB transport. Packaging rejects mixing Scout and standard builds; the four-chip
images and generic web flasher continue to use the standard profile.

The firmware workflow has a separate Scout build job. Its compiled-object check refuses application UART/GPIO
setup in the entry point and USB transport, requires native USB input/output, and checks that the application
and bootloader UART consoles are disabled. These checks protect the software profile; they do not establish
electrical isolation of the physical PCB.

Before distribution, validate a complete write and restart, GPS lock and positions after reseating, hub pairing and reconnection, 5 GHz-only scan assignments, and coexistence with external Wi-Fi adapters on the actual board.

RC4's `1.3.1-scout.1` firmware corrects the C5 node ID reported to Quartermaster. Update the host application
first. A verified native-USB **Update** can keep the saved node settings under the corrected ID. After an external
flash, **My nodes > Identity changed** offers an explicit **Use saved node settings?** check showing the saved
name, old and new IDs, and current USB port. Ambiguous matches and failed saves keep the original settings.
See [Node identity corrections](guide/nodes.md#node-identity-corrections-in-rc4).
The correction leaves the radio's actual address, hub key and peer records unchanged; it does not add GPIO
flashing or change the requirement to detach Scout before using its USB connector.
