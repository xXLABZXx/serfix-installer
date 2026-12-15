"""Options › Help › Log: one block of plain text to paste when something
fails, with the recent log; "Run checks" adds network, tunnel and sign-in
checks. Never contains the password, tokens, keys or the pairing record; the
email and UDID are shortened. Options › Help › Report a problem and Request
or suggestion make a GitHub issue of it (`issue`)."""

import os
import platform
import sys
import re
import time
import urllib.parse

from . import VERSION, ashell, install, state, store
from .apple import anisette, gsa
from .device import services, session
from .pairing import flow, netinfo


def short(s, keep):
    return s if len(s) <= keep else s[:keep] + "…"


def reach(url):
    started = time.monotonic()
    try:
        r = store.client().get(url, timeout=12)
        r.read()
        return "HTTP %d in %d ms" % (r.status, (time.monotonic() - started) * 1000)
    except Exception as e:
        return "failed: %s" % e


def _versions():
    out = []
    for name in ("cryptography", "PIL"):
        try:
            module = __import__(name)
            out.append("%s %s" % (name, getattr(module, "__version__", "?")))
        except ImportError:
            # a-Shell mini has no Pillow: png.py reads the pictures SERFIX must read.
            out.append("%s %s" % (name, "none (png.py)" if name == "PIL" else "MISSING"))
    return ", ".join(out)


def report(app, checks):
    out = ["SERFIX %s %s" % (VERSION, "checks" if checks else "log")]
    add = lambda k, v: out.append("%-11s %s" % (k, v))
    add("a-Shell", "%s %s" % (os.environ.get("APPNAME", "no"), os.environ.get("APPVERSION", "")) if ashell.is_ashell()
        else "no (%s)" % platform.system())
    add("device", platform.machine())
    add("Python", "%s; %s" % (sys.version.split()[0], _versions()))
    add("home", state.home())
    info = netinfo.discover()
    wifi = info.get("wifi") or {}
    add("Wi-Fi", "%s on %s" % (wifi.get("addr"), wifi.get("iface")) if wifi else "not joined")
    vpn = info.get("vpn")
    add("VPN", "%s on %s" % (vpn["addr"], vpn["iface"]) if vpn else "no tunnel seen")
    why = session.route()
    add("connection", "Wi-Fi and the loopback VPN" if why is None else why)
    add("device port", "%s" % (session._saved_port() or "%d (none saved)" % session.PAIRING_PORT))
    if checks and why is None:
        try:
            add("pairing svc", "%s:%d" % session.endpoint())
        except Exception as e:
            add("pairing svc", str(e))
    record = flow.load_record()
    if record:
        add("pairing", "yes, %s (%s), udid %s" % (record.peer.name, record.peer.model, short(record.peer.udid, 8)))
        if checks and why is None:
            try:
                s = app.device()
                add("tunnel", "ok, %d services, Developer Mode %s" % (len(s.services), services.developer_mode(s)))
                add("iOS", s.properties.get("OSVersion", "?"))
            except Exception as e:
                add("tunnel", "FAILED: %s" % e)
    else:
        add("pairing", "none yet")
    account = gsa.Account.load()
    add("Apple ID", "%s (token fresh: %s)" % (short(account.email, 3), account.token_fresh()) if account
        else "not signed in")
    team = state.read_text("team").splitlines()
    add("team", "%s%s" % (team[0] if team else "-", " (%s)" % team[2] if len(team) > 2 else ""))
    if checks:
        chosen = anisette.chosen()
        servers = [chosen] if chosen else anisette.SERVERS
        for server in servers:
            add("anisette", "%-32s %s" % (server, reach(server + "/v3/client_info")))
        # A made-up account through the first (or the chosen) server: tells
        # which client Apple takes from this network today.
        for claim in anisette.CLAIMS:
            add("sign-in", "as %-12s %s" % (claim, gsa.probe(servers[0], claim)))
        add("github", reach("https://api.github.com/repos/SideStore/SideStore/releases?per_page=1"))
    entries = install.installed()
    add("installed", "%d app(s)" % len(entries))
    for e in entries:
        out.append("  %s %s (%d h left)" % (e.name, e.version, max(e.expires - int(time.time()), 0) // 3600))
    out.append("--- last log lines ---")
    out += state.read_text("serfix.log").splitlines()[-200:]
    return "\n".join(out)


ISSUES = "https://github.com/xXLABZXx/serfix-installer/issues/new"
# GitHub answers 414 to a longer address (about 8 KB): the log's oldest lines
# are left out to fit.
URL_LIMIT = 7800
GENERIC = {"iphone", "ipad", "ipod touch"}


def environment():
    """SERFIX, the app it runs in, the device's model and iOS, in one line."""
    shell = "%s %s" % (ashell.app_name(), os.environ.get("APPVERSION", "")) if ashell.is_ashell() else platform.system()
    ios = ""
    if ashell.is_ashell():
        try:
            # Python's iOS builds answer ios_ver; others read SystemVersion.plist.
            ios = (platform.ios_ver().release if hasattr(platform, "ios_ver") else "") or platform.mac_ver()[0]
        except Exception:
            pass
    return " · ".join(x.strip() for x in ("SERFIX " + VERSION, shell, platform.machine(), ios and "iOS " + ios) if x)


def private_words():
    """What an issue must not show: the Apple ID, its owner's name and its
    team's, the device's name (unless it is only its kind)."""
    words = []
    account = gsa.Account.load()
    if account:
        words.append(account.email)
        if account.first_name and account.last_name:
            words.append("%s %s" % (account.first_name, account.last_name))
    team = state.read_text("team").splitlines()
    if len(team) > 1:
        words.append(team[1])
    record = flow.load_record()
    if record and record.peer.name.strip().lower() not in GENERIC:
        words.append(record.peer.name)
    return sorted({w.strip() for w in words if len(w.strip()) >= 3}, key=len, reverse=True)


def redact(text, words):
    """`words` taken out where they stand as words ("Dev" stays in
    "Developer")."""
    for w in words:
        text = re.sub(r"(?<!\w)%s(?!\w)" % re.escape(w), "[hidden]", text)
    return text


def issue(app, kind, title, text, logs, photos=0):
    """A GitHub issue to open (`kind` "bug": Report a problem, "idea":
    Request or suggestion): (its address, the whole report, what the address
    left out: "" nothing, LOG the log's oldest lines, ALL all of it, the text
    alone being too long; the whole report is for the clipboard then). The
    title is marked as issue #22's was; GitHub takes the labels only from
    those who may set them. `photos`: how many the page copied, to be pasted
    where the issue says."""
    words = private_words()
    title = redact(" ".join(title.split()) or " ".join(text.split())[:80], words)
    title = ("[Bug] " if kind == "bug" else "[Feature Request] ") + title
    pasted = ("\n\n" + (PHOTO if photos == 1 else PHOTOS % photos)) if photos else ""
    head = "%s%s\n\n%s" % (redact(text.strip(), words), pasted, environment())
    log = redact(report(app, False), words).splitlines() if kind == "bug" and logs else []

    def body(lines):
        return "%s\n\n<details><summary>Log</summary>\n\n```\n%s\n```\n</details>" % (head, "\n".join(lines)) \
            if lines else head

    def url(b):
        query = {"title": title, "body": b, "labels": "bug" if kind == "bug" else "enhancement"}
        return ISSUES + "?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)

    # The environment and the newest lines stay; the oldest go first.
    first = next((i + 1 for i, line in enumerate(log) if line == "--- last log lines ---"), len(log))
    cut = log
    while len(url(body(cut))) > URL_LIMIT and len(cut) > first:
        cut = cut[:first] + cut[first + max((len(cut) - first) // 8, 1):]
    if len(url(body(cut))) > URL_LIMIT:
        return url(PASTE), "%s\n\n%s" % (title, body(log)), ALL
    return url(body(cut)), "%s\n\n%s" % (title, body(log)), LOG if cut != log else ""


PASTE = "Paste the report SERFIX copied here."
PHOTO = "(Paste the photo SERFIX copied here.)"
PHOTOS = "(Paste the picture SERFIX copied here: the %d photos side by side.)"
LOG, ALL = "log", "all"
