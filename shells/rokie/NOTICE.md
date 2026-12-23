# Rokie — notices

Rokie is a native iOS Roku remote by SERFIX (bundle `com.serfix.rokie`),
listed free in the SERFIX installer. No SERFIX key is required.

Rokie is a clean-room Swift/SwiftUI rebuild inspired by **RoMote**, the
open-source Android Roku remote by **William Seemann**, licensed under the
Apache License, Version 2.0. No RoMote source code was copied into Rokie;
the feature set (device discovery, remote, keyboard, channels, device info)
was reimplemented from scratch against Roku's External Control Protocol
(ECP). Credit and thanks to the RoMote author and contributors.

Apache License 2.0 summary: use, reproduction and distribution are permitted
provided copyright and license notices are retained; the software is provided
"AS IS", without warranties or conditions of any kind. Full text:
https://www.apache.org/licenses/LICENSE-2.0

Roku is a trademark of Roku, Inc. Rokie is not affiliated with or endorsed
by Roku, Inc.

Not included: private listening (audio streaming to the phone).

Discovery note: iOS multicast/SSDP requires a special entitlement, so Rokie
finds Roku devices with a unicast scan of the local /24 subnet (port 8060,
`/query/device-info`) plus manual IP entry.

Builds run in the existing SERFIX app IPA workflow (macos-latest).
Rokie 1.0.1: Wi-Fi-bound ECP transport (works with a VPN on), conditional
403 diagnostics naming the exact key, PowerOn/PowerOff keys, Roku-TV-only
key gating, ecp-setting-mode display, and a first-run remote-access
explainer.

Build retrigger: macOS runner queue cancellations (runs 13-16).
