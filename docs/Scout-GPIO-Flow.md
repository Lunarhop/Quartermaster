# Scout Cap GPIO FLOW development profile

This source-only preview connects a separately flashed Scout Cap to a prepared CardputerZero through its top
connector. It is under development and has not passed physical acceptance. The stable package keeps its
existing behavior. The profile is excluded from normal Scout USB packaging and from other display variants.

See the [Scout Cap guide](Scout-Cap.md) for PINGEQUA hardware, factory firmware, attribution and recovery links.
The factory `1.1.0` status check is a separate operation. It cannot turn factory firmware into an ESP-NOW hub.

## Connection and data path

The preview uses the reviewed host TX/RX route on BCM7/BCM22 and Scout UART1 RX/TX on GPIO6/GPIO7.
GPS continues through the existing host GPS reader on its separate connection. The transport never opens
the GPS UART, rewrites boot files, switches power or configures arbitrary pins.

The stock firmware UART has a small receive ring. FLOW uses host-requested bounded replies, checksummed
frames, session and sequence checks, and whole-record acknowledgement. It never starts an unsolicited
stream. An ambiguous transfer ends the connection instead of guessing which bytes were received.
Native USB takeover and an expired GPIO session return the GPIO transmitter to its idle state.

The experimental firmware marker is `gpio-flow2`. A reviewed preview application must explicitly supply an
exact firmware/host profile before **Connect C5** is available. The connector validates the board, firmware,
native identity, host kernel, display binding, GPS clock and exclusive port ownership. A configuration file
cannot enable the experimental transport by itself. Merely opening My nodes does not communicate with it.

After connection, the Scout goes through the normal node identity and add flow in **My nodes**. Its saved
role, bands and paired peers use the existing node settings. A connected managed Scout replaces the
prepared-connector placeholder in the list.

## Recording behavior

- **Scanner** collects observations in the chosen supported bands. **Hub** relays paired wireless nodes.
  These are separate roles in this preview. Combined local scanning and hub reception still need coordinated
  radio scheduling; they are not enabled by selecting Hub.
- Scout coverage is additive. Existing USB adapters keep their channel assignments when Scout or its peers
  are connected, so disconnecting Scout does not remove those adapters' coverage.
- Wardrive and Recon receive managed node records through their existing ingestion paths. Recording
  generations fence late callbacks so records from an earlier run cannot enter a newly started recording.
- Buffered records retain their source and timing interval. A covered GPS history interval can supply an
  earlier receiver position with increased uncertainty. Missing timing bounds or missing historical fixes
  never fall back to the arrival position. A record can therefore appear in the device count without becoming
  a geotagged upload row.
- The FLOW scanner measures the actual local Wi-Fi scan interval for each channel. BLE callbacks and older
  wireless relay records currently lack a complete observation-time bound and remain unplaced on this
  experimental GPIO route. Their counts and detections are retained. This limit does not change ordinary USB
  node placement. GPS-tagged relay recording is still an acceptance blocker for full hub support.
- A relay-only hub is excluded from **Nodes N** in the live wardrive totals. That number represents scanners
  currently participating in the run, including confirmed remote scanners.

Queue capacity and physical link throughput are finite. Software queue tests and synthetic capacity models
do not establish how many nearby nodes this GPIO route can sustain. Radio retries, dense scans, Bluetooth
and control traffic all consume capacity. A cluster limit in the normal node UI is not a GPIO throughput guarantee.
**My nodes > Scout Cap > GPIO link** shows cached queue and timing counters. Queue retries count capacity
refusals that producers may retry; they are not a lost-record count. Device counters run until the cap restarts,
while unplaced/rejected counters cover the current host connection. Opening this page sends no extra traffic.

## Build and acceptance

The FLOW build uses a separate configuration and output directory. The original bounded identification bench,
released Scout USB image and standard C3/C5/C6/S3 images remain separate. The compiled-profile check verifies
that the GPIO adapter is confined to this profile and that application and bootloader UART consoles remain off.

Acceptance must cover the exact built image and host configuration: cold boot, quiet startup and cleanup,
GPS lock and timestamped saved rows, scanner bands, paired remote traffic, stop/restart fencing, queue
pressure, cancellation, and coexistence with ordinary USB adapters. Display and controls must remain usable
throughout. Builds and simulated UART tests do not replace these checks.

First installation or recovery still uses the Scout's own USB port while detached from the powered-off host.
Take a verified full-flash backup before replacing factory firmware. GPIO application data support does not
provide ROM flashing or boot/reset control. Keep the Scout USB cable unplugged whenever it is seated.
