# How SERFIX works (a-Shell)

SERFIX does on one iPhone or iPad what sideloading tools do from a computer: it pairs with the device, signs
apps with your Apple ID and installs them. This build runs in [a-Shell](https://apps.apple.com/app/id1473805438)'s
own Python 3.13. Pairing in detail: [pairing.md](pairing.md); the Shortcuts: [shortcut.md](shortcut.md).

- [The pieces](#the-pieces)
- [Install and start](#install-and-start)
- [The store page](#the-store-page)
- [Behind other apps: Picture in Picture](#behind-other-apps-picture-in-picture)
- [Reaching the device: a loopback VPN](#reaching-the-device-a-loopback-vpn)
- [Pairing](#pairing)
- [A session with the device](#a-session-with-the-device)
- [Apple ID and certificates](#apple-id-and-certificates)
- [Installing an app](#installing-an-app)
- [Refreshing](#refreshing)
- [Sources, updates and other apps](#sources-updates-and-other-apps)
- [JIT](#jit)
- [Where things are kept](#where-things-are-kept)
- [Safe by design](#safe-by-design)
- [Free Apple ID limits](#free-apple-id-limits)
- [Tests](#tests)

## The pieces

| Piece | What it is | What SERFIX uses it for |
|---|---|---|
| a-Shell or a-Shell mini | A terminal app on the App Store (holzschu/a-shell), and its smaller build | Runs SERFIX's Python, shows its page in a-Shell's own browser, opens other apps' links |
| A loopback VPN: [Clash Mi](https://apps.apple.com/app/id6744321968) with SERFIX's profile, or LocalDevVPN | A VPN that hands `10.7.0.1` back to the device | Lets SERFIX reach the device's own developer services |
| Apple's servers | Sign-in and developer services, as Xcode uses them | Certificates, App IDs and profiles for your apps |
| An anisette server | Device-identity data Apple's sign-in asks for | Signing in with your Apple ID |

a-Shell's Python has threads, every socket option, `http.server`, `ssl`, `cryptography` (3.4.8) and Pillow, and
it runs a-Shell's own commands for `subprocess` (`ifconfig`, `internalbrowser`, `openurl`, `isForeground`).
SERFIX uses nothing else: no package is installed with pip. a-Shell's WebAssembly has no sockets, so the
Rust build cannot run there.

**a-Shell mini** is the same app without the big extras (TeX, Node, clang, the science packages). Read in
holzschu/a-shell (2026-12-01): the same code sets `TERM_PROGRAM=a-Shell` and runs `internalbrowser`, `openurl`,
`isForeground` and the Shortcuts' Execute Command; its Python is the same 3.13 with `cryptography`, but without
Pillow. There SERFIX keeps pictures as they are (screenshots too), makes Apple's CgBI icons plain itself, and
reads and sizes the icon you choose with `png.py` (its own PNG code). It names the app as the device does
(`APPNAME`): "On My iPhone › a-Shell mini" in Files, for one.

## Install and start

```sh
curl -fsSL https://raw.githubusercontent.com/xXLABZXx/serfix-installer/main/docs/install.sh | sh
```

`docs/install.sh` (the website serves it) downloads main's tarball, puts the `serfix` package in
`~/Documents/.serfix/app` (in one move: a failed download leaves the installed one as it was) and the
`serfix` command in `~/Documents/bin`, where a-Shell looks for commands; a file there that starts with
`#!/usr/bin/env python3` runs through Python. Then `serfix` opens the store. Outside a-Shell (Open Minis's and
rootshell's old install lines reach the same address) it installs nothing and says where SERFIX went.

Coming from SERFIX on Open Minis or rootshell, setup's **Switching from another version?** takes the file
their Options › Switch to a-Shell made instead of setting up: [switching.md](switching.md).

| Command | |
|---|---|
| `serfix` | the store (or, when one runs, its page) |
| `serfix refresh` | Refresh all, without the page (or in the running store); one line of answer |
| `serfix openjit APP [script]` | an app with JIT |
| `serfix openjit lc APP [script]` | an app inside LiveContainer with JIT |
| `serfix update` | the newest build |
| `serfix log` | the log and a short report, for help |
| `serfix --version` | |

The first start shows what to set once (Developer Mode, a loopback VPN, Local Network) and waits for Return. Before
the first pairing it sends one mDNS question to this device's own Wi-Fi address, so iOS asks for Local Network
access while a-Shell is in front; refused, the terminal says where to allow it.

## The store page

`serfix` runs the store in its a-Shell window: a small HTTP server on a port of `127.0.0.1`, under an address
with a random key, shown in a-Shell's own web view (`internalbrowser`). The page asks for the store's state about
once a second and sends what you tap as actions. Long work runs as the one task at a time, on a thread of its own;
the page shows its steps in a square in the middle and asks its questions (a code, a choice) in alerts, and keeps
answering meanwhile.

- **Quit:** Options › Quit SERFIX, or `quit` typed in its window (the terminal button at the top left of
  a-Shell's browser goes back to it); `log` prints the log. An empty line does nothing: a Shortcut can send one
  after its command.
- **Typed again** (in another window, or from the Shortcut), `serfix` only shows the running store's page.
  `~/Documents/.serfix/running` says where it answers, and the next run answers there too: a page left open, or
  one a-Shell restores after iOS ended it, finds it again.
- **The listener is made again** when it stops answering (iOS takes a suspended app's sockets): the store asks its
  own address every 3 s, and two misses in a row make a new listener on the same port. A check that hung counts
  as a miss, not as a suspension. The page shows "Reconnecting…" meanwhile and goes on by itself.
- **After an update** the store starts again into the new build, in the same Python, at the same address
  (`launcher.py`): the page says "Updated to …" and reloads. If the new build cannot start, the log says why;
  typing `serfix` starts it.
- **Its look** is iOS's own: grouped lists, large titles, a tab bar that floats on a tab's home (a sidebar on an
  iPad), pages that slide in. Back, or a swipe from the left, goes back one page, down to the tab's home and no
  further; a page left is not opened again by a swipe the other way; a tab tapped opens at its home. Nothing is
  blurred (WebKit draws a blur again at every frame). A press sinks what is tapped; the tab bar's lens can be held
  and slid to another tab. Options › Appearance › Black background puts dark mode on pure black (OLED). The logo
  is a PNG (`logo.png`, 512 px, made from `logo.svg`); `icon.png` is the same without its rounded corners, for
  the Home Screen Shortcut's icon.

## Behind other apps: Picture in Picture

iOS stops a-Shell seconds after it leaves the screen unless it plays something. Two tasks go on behind another
app: **pairing** (Settings is in front) and **Install to LiveContainer** of an IPA you added (LiveContainer
downloads it from SERFIX). Their tap starts a Picture in Picture: a canvas drawn by the page, played as a muted
video. It keeps a-Shell running and shows how the task goes: where to go in Settings, the pairing code, "Paired";
LiveContainer receiving the app with a progress bar. It closes a few seconds after the task ends; Cancel ends the wait. No sound is played for them. WebKit pauses the video when a-Shell
leaves the front: a muted video may play again without a tap, and the page plays it again at once. When iOS closes
the Picture in Picture (back in a-Shell), the task's square offers **Show Picture in Picture** to start it again.
Serving an app's JIT on a device with TXM goes on behind that app too, after its task: silent audio keeps a-Shell
running then, with no Picture in Picture ([JIT](#jit)).

a-Shell's web view plays video only full screen on an iPhone, so Picture in Picture is asked for on the paused
video first and then it plays, both inside the tap ([pairing.md §9](pairing.md#9-picture-in-picture-and-keeping-a-shell-running)).

Every other task needs a-Shell in front. SERFIX notices a stop afterwards (a one-second ticker whose second took
5 s or more): the log says so, and a task that failed meanwhile says why. A stop with no task cut short needs no
notice.

## Reaching the device: a loopback VPN

An app cannot talk to its own device's developer services directly: they listen on the device's network side.
A loopback VPN hands every packet for `10.7.0.1` straight back to the device with source and destination swapped.
So a connection to `10.7.0.1` reaches the device's own services as if from another computer on the network.

LocalDevVPN did only this; it left the App Store on 2026-12-10 (who has it keeps it). Proxy apps do it with a rule
for `10.7.0.1`: [Clash Mi](https://apps.apple.com/app/id6744321968) (free, open source, the mihomo core) with
SERFIX's profile, [`docs/loopback.yaml`](loopback.yaml): mihomo's `tun.loopback-address`, which hands back TCP
for `10.7.0.1`, and no proxy (SERFIX's page and website add it with Clash Mi's `clashmi://install-config` link).
Karing and sing-box have the same `loopback-address`; Surge, Loon, Shadowrocket and Quantumult X reflect every
packet. Clash, which SERFIX used before, took its loopback out on 2026-12-11.

Before each connection SERFIX checks both: Wi-Fi from `ifconfig` (an `en` interface with an IPv4 address: usually
en0, on some devices en2; a-Shell can run it at any time, so joining Wi-Fi later needs no restart), then, at once,
a datagram from a port of its own to that same port at `10.7.0.1` and a TCP connection to `10.7.0.1` on the port
of a listener of its own: either comes back only through a loopback VPN. On mobile data the VPN answers but the
device's services do not: installing and refreshing need Wi-Fi.

## Pairing

a-Shell has no multicast entitlement. SERFIX announces itself as a pairable host
(`_remotepairing-pairable-host._tcp`) with unicast datagrams to port 5353 of this device's own Wi-Fi address, the
Wi-Fi subnet's broadcast address and the Wi-Fi interface's IPv6 addresses, every second while Settings looks: mDNSResponder takes
them into its cache and Settings › Privacy & Security › Developer Mode lists **Pair with SERFIX**. You tap it and
enter the passcode; the device connects, and SERFIX makes a 6-digit code (shown in the Picture in Picture and on
the page). Both sides run SRP pair-setup with it and keep each other's Ed25519 keys. Three tries, each with a new
code. Everything about it: [pairing.md](pairing.md).

## A session with the device

Each time SERFIX needs the device (install, refresh, the app list, JIT), it opens a session:

1. **Pair-verify** with the RemotePairing service at `10.7.0.1`: usually port 49152; otherwise the port found last
   time, then the port the device's mDNSResponder gives for `_remotepairing._tcp` (as StikDebug finds it), then
   (on Wi-Fi only, where a closed port refuses at once) every other dynamic port, as fast as iOS answers (a minute
   or two; the task shows how far). Only an answer to the handshake counts: the loopback VPN hands a connection
   to 10.7.0.1:P back to the device's own port P, so a socket can reach itself. A knock nothing answers means
   the VPN is not carrying it and ends the search at once. Restarting the device gives the service 49152
   again.
2. **The tunnel:** the device opens a listener; SERFIX connects and speaks TLS 1.2 with the pair-verify secret
   as its pre-shared key (its own TLS-PSK, `device/tls_psk.py`: Python's `ssl` has no PSK client), then the
   CDTunnel handshake. Inside the tunnel travel raw IPv6 packets.
3. **TCP inside the tunnel:** SERFIX's own TCP stack (`device/tcp.py`, window scaling, retransmission) opens
   connections to the device's services through those packets.
4. **RemoteServiceDiscovery:** over RemoteXPC (XPC messages over HTTP/2) the device lists its services.
5. **Services:** AFC (files; the IPA to install, 1 MiB at a time), installation_proxy (installs, the app list),
   misagent (profiles), house_arrest (an app's folder: pairing files for other tools, LiveContainer's sources),
   lockdown (Developer Mode), CoreDevice's app service, debugserver and cryptexd (JIT).

A session stays open while SERFIX runs and is checked before it is used again.

## Apple ID and certificates

- **Sign-in** with Apple's GrandSlam service: an SRP proof made from your password, so the password itself is never
  sent, then the two-factor code. The code goes to your Apple devices or a trusted number; the page offers every
  other way (each number texted or called, the devices, the same way again). An Apple ID with no second factor
  (`au=repair`) is signed in at once. Apple also asks for anisette data, the identity of the "computer" signing in,
  which an anisette server makes from a random identifier; it never sees your Apple ID.
- **Developer services**, the free provisioning Xcode uses: SERFIX registers the device, gets a development
  certificate (the key is made on the device and never leaves it), registers App IDs and app groups, and gets
  provisioning profiles.
- A free Apple ID has room for one development certificate. To use SERFIX on a second device with the same
  Apple ID, export the certificate there and import it here (Options › Apple ID › Certificates). **Export to
  SERFIX on another device** makes it a `.bscert`, the same file: sent by AirDrop, a `.p12` opens in Settings as
  a profile to install, a `.bscert` stays in Files.
- **A certificate instead** (setup's last link): a .p12 and its .mobileprovision, an enterprise one or another.
  SERFIX checks they belong together, are not expired and cover this device, then signs every app with that
  profile and its entitlements, asking Apple nothing (`enterprise.py`). Apps keep SERFIX's identifiers (under its prefix for a
  `TEAM.prefix.*` profile); a profile for a single App ID signs every app and its extensions with that App ID, as
  Feather does. Apps last as long as the profile; Refresh all only signs again apps that an Apple ID's
  certificate signed before: they are installed anew beside their old copy, which you delete.

## Installing an app

1. **The IPA:** downloaded from its source, or added from Files (the page sends it; SERFIX writes it as it
   comes), and kept in `~/Documents/.serfix/ipas`.
2. **Apple, once per task:** the certificate, the device registration, the team's App IDs and the device's apps,
   asked at the same time.
3. **Reading:** the IPA stays in its file; SERFIX reads its zip directory and each file of `Payload/` once (the
   app; an App Store IPA's metadata stays out, as other installers leave it).
4. **App IDs and profiles:** with **Use main profile** (on at first) one App ID for the app, whose profile also signs
   its extensions, each under its own identifier, as SideStore's "Keep App Extensions (Use Main Profile)" does;
   without it one App ID per app and per extension. Your team's identifier is appended; an App ID is reused when it
   exists, new when not; app groups and Increased Memory Limit when needed; then a profile for each. If iOS refuses
   the extensions on the app's profile, SERFIX asks: an App ID for each, without extensions, or cancel.
5. **Signing,** deepest bundle first: identifiers, Info.plists and profiles; each binary's 16 KB pages hashed into a
   CodeDirectory, with requirements, entitlements and a CMS signature made with your certificate's key; each
   bundle's `_CodeSignature/CodeResources`. A binary goes straight from the original IPA into the signed one as it
   is signed, so a big app needs little memory.
6. **Packing:** changed files are compressed into the signed IPA; the others are copied over still compressed.
7. **Installing:** AFC sends it to the device and installation_proxy installs it over the app that was there, so its data stays.
8. **Afterwards:** SideStore, AltStore and StikDebug get the pairing file in their folder, and LiveContainer can get
   the certificate for its JIT-less mode.

## Refreshing

A free Apple ID's profiles last 7 days. **Refresh all** (My Apps, `serfix refresh`, or the Shortcut):

- An app signed with the certificate SERFIX still has only needs new profiles: Apple makes them and misagent
  installs them. Nothing is downloaded, signed or sent, and it takes seconds.
- An app whose App ID expired, or that is signed with another certificate, is signed and installed again over
  itself from the kept IPA (downloaded again if it was cleared). Its data stays.
- Apps deleted on the device are forgotten.

## Sources, updates and other apps

- **Sources** are AltStore-format JSON files, beta tracks included. SERFIX's own source (the `altsource`
  branch's `apps.json`, made again every hour by GitHub Actions from the projects' GitHub releases, so the store
  never asks GitHub's API) has LiveContainer and its copies, SideStore, AltStore, the apps without a source of
  their own, and SERFIX's news. Icons and screenshots are made small (Pillow) and kept.
- **Updates** compare each installed app with its source and its track.
- **The update's own check** compares resolved paths: on iOS `/var` is a link to `/private/var`, and 1.2.4-alpha.1
  and alpha.2 refused to update themselves because the command and `$HOME` spelt the same folder each their way.
- **SERFIX updates itself** from main: it reads the version in `baristore/__init__.py`, downloads the
  branch's tarball, checks that it is that version and that every file compiles, and puts it in place of the
  installed one in one rename (the `serfix` command too). The running store then starts again into it.
- **LiveContainer2 and LiveContainer3** are LiveContainer's own copies, to run more apps at once. LiveContainer
  offers them only when SideStore or AltStore installed it, so SERFIX makes them from LiveContainer.ipa as
  LiveContainer does: identifier `com.kdt.LiveContainerN`, its own URL scheme (`livecontainerN`, which the copies
  find each other by), the executable renamed with a new Mach-O UUID, the grey icon, its team in
  `PrimaryLiveContainerTeamId`, no extensions, SideStore frameworks or intents, and the app group of the
  LiveContainer installed (it must be installed first).
- **LiveContainer:** an app is handed over with `livecontainer://` links, opened with a-Shell's `openurl`. That
  it opened, SERFIX learns from the page: it tells SERFIX when it goes hidden (a beacon), since a-Shell's
  `isForeground` cannot tell a command run from Python. An app
  from one of your sources goes through LiveContainer's own Sources (added there when it does not list that source
  yet); an IPA you added is served to LiveContainer from SERFIX's port, at an address made for that one file,
  while the Picture in Picture keeps a-Shell running.

## JIT

1. The Developer Disk Image is installed as a cryptex (iOS 26.4 and later): downloaded once, personalised for the
   device by Apple's signing server, installed by cryptexd.
2. CoreDevice's app service launches the app.
3. debugserver attaches. Without TXM (before iOS 26, and older devices on iOS 26) that is all JIT needs: it
   detaches at once and the app makes its pages itself. With TXM the app asks the debugger for every region of
   JIT memory, as it starts and later (a game it opens), and goes on only once it is answered: SERFIX serves
   it as StikDebug's scripts do, on a thread and a tunnel of its own, answering the device's heartbeat, and keeps
   a-Shell running behind the app with silent audio, mixed with the app's own sound, only while it serves. The
   task ends once the app runs; keep a-Shell open in the background until you are done with the app.
   - **universal**: `brk #0xf00d` with a command in x16 (1: make a region executable, writing a byte to each of
     its 16 KB pages through the debugger; 0: let go). Served until the app lets go or quits.
   - **legacy**: one `brk #0x69` region, then let go; **maciOS** three; **Geode** its own (copy, let go).
   - **attach only**: attached and detached at once.

   Every script answers both kinds of request (a legacy app inside LiveContainer, which is served universal; an
   app that asks the other way than its list says); any other stop goes back to the app as its signal. The
   script comes from StikDebug's lists (Henge, Husk, MeloNX, UTM, DolphiniOS, ARMSX2, Geode, maciOS, …); an app
   they do not name is served as the requests SERFIX found in its code when it signed it. **LiveContainer
   gets universal**, since the apps it runs ask through its process. My Apps › the app › JIT script changes it.
   A script an app sends for StikDebug's script engine (`brk #0x68`) is logged, not run: no app is known to send
   one.
   - **Imported scripts** (Options › JIT scripts): a .js made for StikDebug runs as StikDebug runs it, in
     JavaScriptCore (iOS's own, through ctypes), with the same functions: `get_pid`, `send_command` (the
     debugger's answer), `prepare_memory_region`, `hasTXM`, `resume_app`, `log`. It attaches by itself, as
     StikDebug's do; a script still running when the app quits is stopped, and an app it leaves attached is let
     go.
4. `serfix openjit APP` does the same from a Shortcut; with no store running, the command stays while it
   serves the app.
5. **An app inside LiveContainer** (My Apps › In LiveContainer, `serfix openjit lc APP`): LiveContainer's
   apps are read in its own Documents through house_arrest (`Applications/*.app`, their Info.plist and
   LCAppInfo.plist, the icon it keeps), each with the newest stable version your sources offer. JIT starts
   LiveContainer under the debugger with the launch argument `-selected` and the app's folder: `selected` is the
   setting LiveContainer reads at start to know which app to run (its own JIT launch saves it), and a launch
   argument comes first in what NSUserDefaults reads, so the app opens at once, with no LiveContainer screen in
   between. The script: yours for
   that app, else the one LiveContainer keeps for it (on a device with TXM), else universal. Its hidden and locked
   apps are left out (LiveContainer asks for Face ID first), and so are the apps it shares with LiveContainer2
   and 3: they are in its app group, which house_arrest does not open.

## Where things are kept

Everything stays in a-Shell's Documents folder, in `~/Documents/.serfix`, which the Files app does not show: the
pairing record, the Apple session, the signing key and certificate (or the enterprise certificate and profile,
in `enterprise/`), the list of installed apps and their App IDs,
the sources, the settings, the kept IPAs, the picture cache, LiveContainer's apps as last read (`lc-apps.json`,
their icons in `lc-icons/`), your imported JIT scripts (`jit-scripts/`), the log, and SERFIX itself (`app/`). The command
is `~/Documents/bin/serfix`. Files you export (the pairing file, the certificate) go to the share sheet, or, when
a-Shell's browser gives none, to `~/Documents/SERFIX`, which Files shows under a-Shell. The first start takes
over the pairing made by the earlier a-Shell pairing tool (`~/Documents/SERFIX/data/pairing.plist`).

## Safe by design

- **Your password never leaves your device** and is never saved: Apple's sign-in turns it into a one-time proof on
  the device.
- **There is no SERFIX server.** No accounts, no analytics. SERFIX talks only to Apple, an anisette server,
  GitHub (its own updates and its picks) and the sources you add.
- **The anisette server never sees your Apple ID.** Options › Anisette server lets you pick one or add your own.
- **Your keys stay with you.** The pairing record, session and signing key never leave the device; secrets are
  written readable by this app only, whole or not at all.
- **The page answers only on the device**, under an address with a random key that other apps cannot guess, and
  only to requests for `127.0.0.1` (no DNS rebinding).

## Free Apple ID limits

Apple's, not SERFIX's: apps last **7 days** (Refresh all renews them), **3** apps at a time (SERFIX itself
does not count; LiveContainer runs many apps inside one), **10** App IDs per 7 days (with Use main profile one per
app; without it each extension needs one too). A paid developer account has none of these limits, and SERFIX
notices it.

## Tests

On Linux, with Python 3.13 and `cryptography` (any version from a-Shell's 3.4.8 on) and Pillow:

```sh
for t in tests/test_*.py; do python3 -I "$t"; done
```

Three independent implementations take part when they are built; without them those tests skip:

- `ORACLE`: the Rust build's own SRP, SipHash and OPACK (tag `v1.2.4`) (`tests/peers/oracle`; AGENTS.md says how to build it).
- `SMOLPEER`: smoltcp as the device's TCP (`tests/peers/smolpeer`, `cargo build --release`).
- `BARISTORE_RUST`: the Rust build's `serfix` (tag `v1.2.4`) built natively, to compare signatures page for page.

OpenSSL checks the TLS-PSK client, the PKCS#12 files, the CSR and the CMS signatures. A stand-in for the device's
RemotePairing service runs pair-verify, the tunnel and the first packet of a connection through it; a stand-in for
Settings pairs with the whole store task. The install line, the installed command, an update and the restart into
it run against local copies of the branch.
