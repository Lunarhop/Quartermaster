# Scout Cap / Scout Pro: experimental USB node support

The Pingequa Scout is an unreleased ESP32-C5 and ATGM336H GPS board for the CardputerZero top connector. This profile is an initial software implementation. USB programming identification has been checked on one ESP32-C5 revision 1.2 with 4 MB flash. A complete firmware write, GPS coexistence and a physical ESP-NOW cluster have not yet been validated on that board.

The GPS was already reporting a fix in Quartermaster before this work. That does not establish how the GPS, C5 and top connector are wired. There is no verified Scout schematic or power-isolation specification in this project yet. The profile therefore leaves the host GPS source, baud rate, top-board selection and power controls alone.

## Connection and first installation

1. For the initial bench flash, power off the CardputerZero, disconnect its power, remove the Scout from the top connector and connect only the Scout's C5 USB socket to the flashing host. Seated operation with simultaneous USB power needs the board maker's power-routing confirmation.
2. Use a Quartermaster build containing this experimental profile. Open **Node > Flash a node**, choose the Scout's native USB serial port, then select **Scout Cap / Pro C5**. An initial install replaces the C5's existing firmware and settings.
3. The flasher checks the ROM-reported chip. The Scout profile requires an ESP32-C5 and native USB; selecting it cannot override a different detected chip. GPS-marked ports are refused before flashing. Failure screens identify the stage and reason.
4. After writing and verifying, let the board restart. Add it under **Node > My nodes**. It should identify as **Scout Cap**, with node firmware `1.3.0-scout.1`.
5. After the hardware connection is qualified, power everything off before reseating the Scout. Attach the C5 USB socket to a CardputerZero USB host port for node communication. The top connector alone is not an implemented C5 programming or node-data route in this profile.
6. Keep the GPS configuration that already works. Check Hardware for a fresh fix, then make a short test capture and verify positions before relying on the combination.

An unknown USB port cannot distinguish a blank Scout from another native USB C5. Select the Scout profile explicitly for its first install. Once identified as a Scout, updates use its separate image automatically. The generic web flasher continues to offer the standard node images; it is not a Scout installer.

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

This application restriction does not change the chip's ROM boot behavior or eFuses. It is not evidence of board-level electrical isolation. GPIO-only flashing, automatic boot/reset through the top connector, GPS routing and simultaneous power sources remain unqualified.

From an activated ESP-IDF 5.5 environment:

```sh
cd firmware/quartermaster-node
sh build-scout.sh
```

The candidate was compiled with ESP-IDF 5.5.5. The script uses a separate `build-scout-c5` directory and packages only into `quartermaster/assets/node/scout/`. Its manifest carries the Scout profile and native-USB transport. Packaging rejects mixing Scout and standard builds; the existing four-chip images and generic web-flasher files are retained.

Before distribution, validate a complete write and restart, GPS lock and positions after reseating, hub pairing and reconnection, 5 GHz-only scan assignments, and coexistence with external Wi-Fi adapters on the actual board.
