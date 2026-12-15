#!/bin/sh
# SERFIX installer for a-Shell and a-Shell mini:
#   curl -fsSL https://raw.githubusercontent.com/xXLABZXx/serfix-installer/main/docs/install.sh | sh
# Puts SERFIX in Documents/.serfix/app and the `serfix` command in
# Documents/bin (a-Shell looks for commands there). Run it again to install
# the newest build; `serfix update` does the same from SERFIX.
# Based on BariStore (MIT).
#
# a-Shell's `sh` without -c is dash, so a piped script runs as it is. No `exit`
# in a-Shell (it could close a-Shell's window), no `cd` (the terminal would
# stay in the folder it went to), no `python3 -c` (ios_system joins and splits
# a command's arguments again). The installer is not started from here: it
# would read this pipe instead of the terminal.
# a-Shell names itself in TERM_PROGRAM; a-Shell mini too.

if [ "$TERM_PROGRAM" != "a-Shell" ]; then
  echo "SERFIX runs in a-Shell or a-Shell mini (free on the App Store)."
  echo "Open one of them and run this line there:"
  echo "  curl -fsSL https://raw.githubusercontent.com/xXLABZXx/serfix-installer/main/docs/install.sh | sh"
  exit 0
fi

DOCS="$HOME/Documents"
TARBALL="${SERFIX_TARBALL:-${BARISTORE_TARBALL:-https://codeload.github.com/xXLABZXx/serfix-installer/tar.gz/refs/heads/main}}"
APP="$DOCS/.serfix/app"
WORK="$DOCS/.serfix/install"

ok=1
rm -rf "$WORK"
if ! mkdir -p "$WORK" "$DOCS/bin" 2>/dev/null; then
  echo "Cannot write in $DOCS."
  ok=0
fi
if [ "$ok" = 1 ]; then
  echo "Downloading SERFIX..."
  curl -fsSL -o "$WORK/serfix.tar.gz" "$TARBALL" || { echo "The download failed: check the connection and run the line again."; ok=0; }
fi
if [ "$ok" = 1 ]; then
  tar -xzf "$WORK/serfix.tar.gz" -C "$WORK" || { echo "The download is damaged: run the line again."; ok=0; }
fi
SRC=""
if [ "$ok" = 1 ]; then
  for d in "$WORK"/*/baristore; do
    [ -f "$d/__init__.py" ] && [ -f "$d/command.py" ] && SRC="$d"
  done
  [ -n "$SRC" ] || { echo "The download holds no SERFIX."; ok=0; }
fi
if [ "$ok" = 1 ]; then
  rm -rf "$APP.old"
  [ -d "$APP" ] && mv "$APP" "$APP.old"
  mkdir -p "$APP" && mv "$SRC" "$APP/baristore" && cp "$APP/baristore/command.py" "$DOCS/bin/serfix" && chmod 755 "$DOCS/bin/serfix" || ok=0
  if [ "$ok" = 1 ]; then
    rm -rf "$APP.old"
  else
    echo "Could not put SERFIX in place."
    [ -d "$APP.old" ] && rm -rf "$APP" && mv "$APP.old" "$APP"
  fi
fi
rm -rf "$WORK"
if [ "$ok" = 1 ]; then
  rm -rf "$DOCS/BariStore/pair.py" "$DOCS/BariStore/page.html" "$DOCS/BariStore/pairing"
  python3 "$DOCS/bin/serfix" --version
  echo "Installed. Opening SERFIX..."
  # Auto-open the installer UI (Delta-style): stdin is this pipe, so hand
  # SERFIX the terminal when there is one, else /dev/null (the page is the
  # UI; typed quit/log just will not work in that window).
  if [ -r /dev/tty ]; then
    python3 "$DOCS/bin/serfix" < /dev/tty
  else
    python3 "$DOCS/bin/serfix" < /dev/null
  fi
fi
