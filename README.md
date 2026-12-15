# SERFIX Installer

**Install SERFIX apps on your iPhone or iPad as real home-screen apps — no computer.**

The SERFIX installer runs inside a-Shell on your device. It pairs with your
own iPhone, signs SERFIX apps with your own free Apple ID, and installs them
on the spot. It takes none of your 3 free sideload slots itself.

Based on [BariStore](https://github.com/barismd/BariStore) (MIT licensed;
see `LICENSE` and `THIRD_PARTY_NOTICES.md`).

## Install

You need, all free from the App Store:

- **a-Shell** (or a-Shell mini)
- A **loopback VPN** app (Clash Mi with the SERFIX loopback profile, which
  the installer offers during setup)

And on the device:

- **iOS 27 or later**
- **Wi-Fi** connected (pairing and installing do not work on mobile data)
- **Developer Mode on**: Settings › Privacy & Security › Developer Mode
  (turning it on restarts the device)
- **Local Network** allowed for a-Shell when it asks

Then open a-Shell and run:

```sh
curl -fsSL https://raw.githubusercontent.com/xXLABZXx/serfix-installer/main/docs/install.sh | sh
```

Type `serfix` and press Return. Setup walks you through the loopback VPN,
pairing, and Apple ID sign-in.

## How it works

1. **Pairing** — SERFIX announces itself on your local network. In
   Settings › Privacy & Security › Developer Mode you tap **Pair with
   SERFIX**, enter your passcode, and confirm the 6-digit code SERFIX
   shows. That pairing lets the installer talk to your device's developer
   services through the loopback VPN, the way a computer would.
2. **Apple ID sign-in** — you sign in with your own Apple ID. Your password
   is turned into a one-time proof on the device (Apple's GrandSlam SRP):
   **your password never leaves your phone and is never saved.** A 2FA code
   may be asked for, as with any Apple sign-in.
3. **Signing** — SERFIX registers your device and app with Apple's free
   provisioning, creates (or reuses) your development certificate on the
   device, downloads the SERFIX app, signs it with your certificate, and
   installs it. Afterwards, trust the developer certificate in
   Settings › General › VPN & Device Management if iOS asks.
4. **Refresh** — free Apple ID signing lasts **7 days**. Run
   `serfix refresh` (or tap Refresh in the app) before it expires to renew
   your apps in seconds. A free Apple ID allows **3 sideloaded apps** at a
   time and 10 App IDs per 7 days — those are Apple's limits.

Commands: `serfix` (open), `serfix refresh`, `serfix update`, `serfix log`.

## Notes

- The installer only talks to Apple, an anisette server (which provides the
  machine-identity headers Apple's sign-in requires — it never sees your
  Apple ID or password), and the SERFIX source.
- Using a spare Apple ID for sideloading is a good idea.
- Keep a-Shell open while SERFIX works: iOS stops it in the background
  (a Picture in Picture keeps it running during pairing).

## Credit

Based on BariStore (MIT). The engine — pairing, Apple ID sign-in, signing,
installing, refreshing — is BariStore's; this fork rebrands and narrows it
to SERFIX apps. See `LICENSE` and `THIRD_PARTY_NOTICES.md`.
