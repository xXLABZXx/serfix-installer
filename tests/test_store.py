"""main 1.2.3's own unit tests for what the a-Shell build shares with it:
sources, their news and the catalog, install's identifiers and LiveContainer's
certificate URL, Use main profile (one App ID for an app and its extensions,
against a portal played here), App ID labels, anisette claims, the developer
portal and its retries, the log's trim, the second factor's menu, the HTTP client.

    python3 -I tests/test_store.py"""

import base64
import datetime
import io
import json
import os
import plistlib
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from baristore import app as app_mod, crypto, http, install, log, store  # noqa: E402
from baristore.apple import anisette, gsa, portal  # noqa: E402
from baristore.device import services  # noqa: E402
from baristore.sign import bundle, codesign, p12  # noqa: E402

SRC = {"url": "https://s", "name": "S", "error": ""}


class Missing:
    """An answer of 404 (BariStore's own source, in tests about others)."""
    ok, status = False, 404

    def read(self):
        return b""


class Store(unittest.TestCase):
    def test_parses_versions_and_legacy(self):
        doc = {"name": "Demo", "apps": [
            {"name": "A", "bundleIdentifier": "a.b", "versions": [{"version": "2", "downloadURL": "https://x/a.ipa",
                                                                   "size": 5}]},
            {"name": "B", "bundleIdentifier": "c.d", "version": "1", "downloadURL": "https://x/b.ipa"},
            {"name": "C", "bundleIdentifier": ""}]}
        name, apps = store.parse_source(doc, SRC)
        self.assertEqual(name, "Demo")
        self.assertEqual(len(apps), 2)
        self.assertEqual(apps[0]["versions"][0]["version"], "2")
        self.assertEqual(apps[1]["versions"][0]["url"], "https://x/b.ipa")

    def test_beta_tracks(self):
        doc = {"apps": [{"name": "S", "bundleIdentifier": "s",
                         "versions": [{"version": "0.6.4", "downloadURL": "https://x/s.ipa"}],
                         "releaseChannels": [
                             {"track": "nightly", "releases": [{"version": "0.7.0-2", "downloadURL": "https://x/n.ipa"}]},
                             {"track": "Alpha", "releases": [{"version": "0.7.0-1", "downloadURL": "https://x/a.ipa"}]},
                             {"track": "stable", "releases": [{"version": "0.6.4", "downloadURL": "https://x/s.ipa"}]},
                             {"track": "empty", "releases": []}]},
                        {"name": "T", "bundleIdentifier": "t", "releaseChannels": [
                            {"track": "stable", "releases": [{"version": "1", "downloadURL": "https://x/t.ipa"}]}]}]}
        _, apps = store.parse_source(doc, SRC)
        self.assertEqual([(v["channel"], v["version"]) for v in apps[0]["versions"]],
                         [("", "0.6.4"), ("nightly", "0.7.0-2"), ("alpha", "0.7.0-1")])
        self.assertTrue(not apps[0]["versions"][0]["warning"] and apps[0]["versions"][1]["warning"])
        self.assertEqual(apps[1]["versions"][0]["channel"], "")

    def test_screenshots_in_every_format(self):
        doc = {"apps": [
            {"name": "A", "bundleIdentifier": "a", "downloadURL": "https://x/a.ipa",
             "screenshots": ["https://s/1.png", {"imageURL": "https://s/2.png", "width": 1, "height": 2}]},
            {"name": "B", "bundleIdentifier": "b", "downloadURL": "https://x/b.ipa",
             "screenshots": {"ipad": [{"imageURL": "https://s/pad.png"}], "iphone": ["https://s/phone.png"]}},
            {"name": "C", "bundleIdentifier": "c", "downloadURL": "https://x/c.ipa", "category": "Games",
             "screenshotURLs": ["https://s/old.png", "file:///etc/passwd"]}]}
        _, apps = store.parse_source(doc, SRC)
        self.assertEqual(apps[0]["screenshots"], ["https://s/1.png", "https://s/2.png"])
        self.assertEqual(apps[1]["screenshots"], ["https://s/phone.png", "https://s/pad.png"])
        self.assertEqual(apps[2]["screenshots"], ["https://s/old.png"])
        self.assertEqual(apps[2]["category"], "games")

    def test_reads_the_zip_directory(self):
        # With a comment and without one (most IPAs: 1.3.3 found no end
        # record then, so the install sheet could not count extensions).
        for comment in (b"a comment", b""):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                for name in ("Payload/A.app/Info.plist", "Payload/A.app/A", "Payload/A.app/PlugIns/W.appex/Info.plist",
                             "Payload/A.app/PlugIns/W.appex/W", "Payload/A.app/Frameworks/F.framework/Info.plist",
                             "Payload/A.app/Watch/B.app/Info.plist"):
                    z.writestr(name, b"x")
                z.comment = comment
            data = out.getvalue()
            found = store.zip_directory(data)
            self.assertIsNotNone(found)
            at, size = found[-2], found[-1]
            names = store.directory_names(data[at:at + size])
            self.assertEqual(len(names), 6)
            self.assertEqual(bundle.extension_counts(names), (2, 1))
            if not comment:
                self.assertIsNone(store.zip_directory(data[:-1]))

    def test_a_lost_connection_is_tried_again(self):
        listener = socket.create_server(("127.0.0.1", 0))
        port = listener.getsockname()[1]

        def serve():
            first, _ = listener.accept()
            first.close()
            second, _ = listener.accept()
            second.recv(1024)
            second.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            second.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        started = time.monotonic()
        r = store.get(http.Client(timeout=10), "http://127.0.0.1:%d/apps.json" % port, "application/json")
        self.assertEqual(r.status, 200)
        self.assertGreaterEqual(time.monotonic() - started, 1)
        t.join(5)
        listener.close()
        # Nothing listening at all: an error with its cause, after the tries.
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        with self.assertRaises(http.HttpError) as e:
            store.get(http.Client(timeout=10), "http://127.0.0.1:%d/" % closed, "application/json")
        self.assertIn("refused", str(e.exception))

    def test_downloads_are_checked_by_what_the_server_sent(self):
        """Issue #23: a source's `size` (160000000) was not the IPA's: it only
        shows progress. Content-Length, the SHA-256 and the zip's end decide."""
        import hashlib
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("Payload/A.app/Info.plist", b"x" * 5000)
        ipa = buf.getvalue()
        listener = socket.create_server(("127.0.0.1", 0))
        port = listener.getsockname()[1]

        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                with conn:
                    path = conn.recv(4096).split(b" ")[1]
                    if path == b"/short.ipa":       # says more than it sends, then closes
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(ipa) + ipa[:3000])
                    elif path == b"/cut.ipa":       # no length: only the zip's end tells
                        conn.sendall(b"HTTP/1.0 200 OK\r\n\r\n" + ipa[:3000])
                    else:
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                                     % len(ipa) + ipa)

        threading.Thread(target=serve, daemon=True).start()
        old = store._client
        store._client = http.Client(timeout=10, fresh=True)
        try:
            v = lambda name, **kw: {"url": "http://127.0.0.1:%d/%s" % (port, name), "version": "1", "date": name,
                                    "size": kw.get("size", 0), "sha256": kw.get("sha256", "")}
            seen = []
            path = store.download(v("a.ipa", size=160000000), lambda done, total: seen.append(total))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), ipa)
            self.assertEqual(seen[-1], len(ipa))
            self.assertEqual(store.download(v("a.ipa", size=160000000), None), path)     # the checked copy again
            good = hashlib.sha256(ipa).hexdigest()
            self.assertTrue(store.download(v("b.ipa", sha256=good.upper()), lambda d, t: None))
            for name, words, kw in (("short.ipa", "incomplete", {}), ("cut.ipa", "not a whole IPA", {}),
                                    ("c.ipa", "SHA-256", {"sha256": "00" * 32})):
                with self.assertRaisesRegex(RuntimeError, words):
                    store.download(v(name, **kw), lambda d, t: None)
                self.assertFalse(os.path.exists(store.cache_path(v(name, **kw))))
        finally:
            store._client = old
            listener.close()

    def test_baristores_own_source(self):
        """BariStore's source (the altsource branch's apps.json, 1.4.3) gives
        its apps as 1.4.2's picks were: their keys, identifiers, copies,
        tracks and warnings."""
        def rel(version, url, **ours):
            v = {"version": version, "date": "2026-12-10", "downloadURL": url, "size": 7, "sha256": "ab"}
            return dict(v, baristore=ours) if ours else v

        stable = rel("3.8.0", "https://x/3.8.0/LiveContainer.ipa",
                     warning="The developers mark this build as outdated and recommend the nightly.")
        nightly = rel("nightly 2026-12-10", "https://x/nightly/LiveContainer.ipa",
                      warning="Nightly builds are pre-release and may be unstable.")
        side = rel("nightly 2026-12-10", "https://x/nightly/SideStore.ipa")
        doc = {"name": "BariStore", "featuredApps": ["com.kdt.livecontainer"], "apps": [
            {"name": "LiveContainer", "bundleIdentifier": "com.kdt.livecontainer", "versions": [stable],
             "releaseChannels": [{"track": "stable", "releases": [stable]}, {"track": "nightly", "releases": [nightly]}],
             "baristore": {"key": "com.kdt.livecontainer|LiveContainer.ipa"}},
            {"name": "LiveContainer + SideStore", "bundleIdentifier": "com.kdt.livecontainer.sidestore",
             "versions": [stable], "baristore": {"key": "com.kdt.livecontainer|LiveContainer+SideStore.ipa",
                                                 "bundleIdentifier": "com.kdt.livecontainer"}},
            {"name": "LiveContainer2", "bundleIdentifier": "com.kdt.LiveContainer2", "versions": [stable],
             "baristore": {"key": "com.kdt.LiveContainer2|LiveContainer.ipa", "copy": "LiveContainer2"}},
            # No stable release: its nightly is AltStore's version, and BariStore's nightly track.
            {"name": "SideStore", "bundleIdentifier": "com.SideStore.SideStore", "versions": [side],
             "releaseChannels": [{"track": "nightly", "releases": [side]}]}]}
        _, apps = store.parse_source(doc, store.source(store.OWN, "BariStore"))
        got = {a["key"]: a for a in apps}
        lc = got["com.kdt.livecontainer|LiveContainer.ipa"]
        self.assertTrue(lc["recommended"])
        self.assertEqual([(v["channel"], v["version"], v["warning"][:16], v["source"], v["source_url"]) for v in lc["versions"]],
                         [("", "3.8.0", "The developers m", "BariStore", store.OWN),
                          ("nightly", "nightly 2026-12-10", "Nightly builds a", "BariStore", store.OWN)])
        self.assertEqual(got["com.kdt.livecontainer|LiveContainer+SideStore.ipa"]["bundle_id"], "com.kdt.livecontainer")
        self.assertFalse(got["com.kdt.livecontainer|LiveContainer+SideStore.ipa"]["recommended"])
        self.assertEqual({v["copy"] for v in got["com.kdt.LiveContainer2|LiveContainer.ipa"]["versions"]}, {"LiveContainer2"})
        self.assertEqual({v["copy"] for v in lc["versions"]}, {""})
        self.assertEqual([(v["channel"], v["warning"][:6]) for v in got["com.SideStore.SideStore"]["versions"]],
                         [("nightly", "A beta")])
        # Another source's `baristore` and featured apps mean nothing.
        _, theirs = store.parse_source(doc, SRC)
        self.assertEqual(sorted(a["key"] for a in theirs), ["com.SideStore.SideStore", "com.kdt.LiveContainer2",
                                                           "com.kdt.livecontainer", "com.kdt.livecontainer.sidestore"])
        self.assertFalse(any(a["recommended"] for a in theirs))

    def test_installed_apps_follow_the_picks_to_baristores_source(self):
        entries = [install.Installed(bundle_id="com.kdt.livecontainer.T", store_key="com.kdt.livecontainer|LiveContainer.ipa",
                                     origin="https://github.com/LiveContainer/LiveContainer/releases", channel="stable"),
                   install.Installed(bundle_id="com.kdt.LiveContainer2.T", store_key="com.kdt.LiveContainer2|LiveContainer.ipa",
                                     origin="https://github.com/LiveContainer/LiveContainer/releases", channel="nightly"),
                   install.Installed(bundle_id="com.stremio.pal.T", store_key="com.stremio.pal",
                                     origin="https://gorlev.github.io/stremio-altstore/stremio-ios.json"),
                   install.Installed(bundle_id="com.x.T", store_key="com.x", origin="https://s", channel="stable")]
        install.save_installed(entries)
        try:
            self.assertEqual([(e.origin, e.channel) for e in install.installed()],
                             [(store.OWN, ""), (store.OWN, "nightly"), (store.OWN, ""), ("https://s", "stable")])
        finally:
            os.remove(install.registry_path())


class Sources(unittest.TestCase):
    def tearDown(self):
        for name in ("sources.json", "defaults-seen", "catalog.json"):
            try:
                os.remove(store.state.path(name))
            except OSError:
                pass

    def test_one_file_under_other_addresses(self):
        raw = "raw.githubusercontent.com/luqmanfadlli/nuviomobile-enhanced/enhanced/store.json"
        for url in ("https://github.com/luqmanfadlli/NuvioMobile-Enhanced/raw/refs/heads/enhanced/store.json",
                    "https://raw.githubusercontent.com/luqmanfadlli/NuvioMobile-Enhanced/refs/heads/enhanced/store.json",
                    "https://raw.githubusercontent.com/LuqmanFadlli/NuvioMobile-Enhanced/enhanced/store.json/",
                    "https://github.com/luqmanfadlli/NuvioMobile-Enhanced/blob/enhanced/store.json?raw=true",
                    " http://raw.githubusercontent.com/luqmanfadlli/NuvioMobile-Enhanced/enhanced/store.json"):
            self.assertEqual(store.address(url), raw, url)
        self.assertEqual(store.address("https://WWW.Example.com/Apps.json/"), "example.com/Apps.json")
        self.assertNotEqual(store.address("https://example.com/apps.json"), store.address("https://example.com/Apps.json"))
        self.assertNotEqual(store.address("https://example.com/a.json?v=1"), store.address("https://example.com/a.json"))

    def test_new_defaults_join_once_and_never_twice(self):
        # SERFIX's source is the only default; a retired default leaves a
        # list it joined, once, and a removed SERFIX source stays removed.
        mine = [{"url": "https://example.com/apps.json", "name": "Example"},
                {"url": store.RETIRED[0], "name": "Stremio"}]
        store.state.write_private(store.state.path("sources.json"), json.dumps(mine))
        store.state.write_private(store.state.path("defaults-seen"), store.RETIRED[0])
        listed = store.sources()
        self.assertEqual([s["url"] for s in listed], ["https://example.com/apps.json", store.OWN])
        self.assertEqual(store.suggested(listed), [])
        self.assertEqual(store.default_name(store.OWN), "SERFIX")
        # SERFIX's own is listed first.
        self.assertEqual([(s["url"], s.get("own")) for s in store.listed()],
                         [(store.OWN, True), ("https://example.com/apps.json", None)])
        store.save_sources([s for s in listed if not s.get("own")])
        listed = store.sources()
        self.assertFalse(any(s.get("own") for s in listed))
        self.assertEqual([s["name"] for s in store.suggested(listed)], ["SERFIX"])
        # Added again by the user, a retired one stays; SERFIX's is its own again, first.
        store.save_sources(listed + [store.source(store.RETIRED[0], "Stremio"),
                                     store.source(store.OWN + "/", "SERFIX")])
        self.assertIn(store.RETIRED[0], [s["url"] for s in store.sources()])
        self.assertTrue(store.listed()[0]["own"])

    def test_one_identifier_is_one_source(self):
        docs = {
            "https://a.example/one.json": {"name": "One", "identifier": "com.one.source", "apps": [
                {"bundleIdentifier": "com.nuvio.media", "name": "Nuvio", "downloadURL": "https://a.example/n.ipa",
                 "version": "1"}]},
            "https://mirror.example/one.json": {"name": "One mirror", "identifier": "com.one.source", "apps": [
                {"bundleIdentifier": "com.nuvio.media", "name": "Nuvio", "downloadURL": "https://m.example/n.ipa",
                 "version": "1"}]},
            "https://b.example/two.json": {"name": "Two", "apps": [
                {"bundleIdentifier": "com.nuvio.media", "name": "Nuvio Enhanced",
                 "downloadURL": "https://b.example/e.ipa", "version": "2"}]},
        }

        class R:
            ok, status = True, 200

            def __init__(self, doc):
                self.doc = doc

            def json(self):
                return self.doc

        saved = store.get
        store.get = lambda c, url, accept: R(docs[url]) if url in docs else Missing()
        try:
            store.save_sources([store.source(u, u) for u in docs])
            catalog, listed = store.refresh()
        finally:
            store.get = saved
        self.assertEqual([s["url"] for s in listed], ["https://a.example/one.json", "https://b.example/two.json"])
        self.assertEqual(listed[0]["also"], ["https://mirror.example/one.json"])
        self.assertEqual([(v["source"], v.get("app_name")) for v in catalog[0]["versions"]],
                         [("One", None), ("Two", "Nuvio Enhanced")])
        again = store.sources()
        self.assertEqual(store.listed_as(again, "https://mirror.example/one.json/")["url"], "https://a.example/one.json")
        self.assertEqual(again[0]["identifier"], "com.one.source")

    def test_sources_that_do_not_answer_keep_their_cached_versions(self):
        def version(src, number):
            return {"source": src, "source_url": "https://%s.example/s.json" % src, "channel": "", "version": number,
                    "date": "", "url": "https://%s.example/%s.ipa" % (src, number), "size": 0, "sha256": "",
                    "min_os": "", "notes": "", "warning": ""}

        cached = [{"key": "com.x", "bundle_id": "com.x", "name": "X",
                   "versions": [version("a", "1"), version("b", "1"), version("c", "1")]}]
        store.state.write_private(store.state.path("catalog.json"), json.dumps(cached))

        class R:
            ok, status = True, 200

            def json(self):
                return {"name": "c", "apps": [{"bundleIdentifier": "com.x", "name": "X", "version": "2",
                                               "downloadURL": "https://c.example/2.ipa"}]}

        def get(c, url, accept):
            if not url.startswith("https://c."):
                raise http.HttpError("timed out")
            return R()

        saved = store.get
        store.get = get
        try:
            store.save_sources([store.source("https://%s.example/s.json" % n, n) for n in "abc"])
            catalog, listed = store.refresh()
        finally:
            store.get = saved
        # Both that did not answer keep theirs; the one that did has only its new one.
        self.assertEqual(sorted((v["source"], v["version"]) for v in catalog[0]["versions"]),
                         [("a", "1"), ("b", "1"), ("c", "2")])
        self.assertTrue(listed[0]["error"] and listed[1]["error"] and not listed[2]["error"])


class Install(unittest.TestCase):
    def test_livecontainer_url_round_trips(self):
        url = install.livecontainer_certificate_url(bytes([0xFB, 0xFF, 0xBF, 0x00, 0x3E]), "a b&c")
        self.assertEqual(url, "livecontainer://certificate?cert=%2B%2F%2B%2FAD4%3D&password=a%20b%26c")
        pw = install.p12_password()
        self.assertEqual(len(pw), 10)
        self.assertTrue(all(c.isascii() and c.isalnum() and c not in "lo01i" for c in pw))

    def test_livecontainer_url_carries_a_usable_p12(self):
        d = helpers.scratch("lc")
        key_path, cert_path = os.path.join(d, "k.pem"), os.path.join(d, "c.der")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj",
                        "/CN=Apple Development: Test/OU=TEAMID1234", "-days", "1", "-outform", "DER",
                        "-keyout", key_path, "-out", cert_path], check=True, capture_output=True)
        from cryptography.hazmat.primitives.serialization import load_pem_private_key
        with open(key_path, "rb") as f:
            key = load_pem_private_key(f.read(), None, crypto.BACKEND)
        with open(cert_path, "rb") as f:
            der = f.read()
        password = install.p12_password()
        data = p12.pkcs12(der, key, password, "BariStore")
        url = install.livecontainer_certificate_url(data, password)
        query = url[len("livecontainer://certificate?"):]
        field = lambda name: urllib.parse.unquote(next(kv[len(name) + 1:] for kv in query.split("&")
                                                     if kv.startswith(name + "=")))
        self.assertEqual(field("password"), password)
        self.assertEqual(base64.b64decode(field("cert")), data)
        path = os.path.join(d, "lc.p12")
        with open(path, "wb") as f:
            f.write(data)
        out = subprocess.run(["openssl", "pkcs12", "-in", path, "-passin", "pass:" + password, "-nodes"],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue("OU = TEAMID1234" in out.stdout or "OU=TEAMID1234" in out.stdout)

    def test_new_app_ids_never_take_an_apps_place(self):
        self.assertEqual(install.fresh_identifier("com.a.b", "T1", []), "com.a.b.T1")
        self.assertEqual(install.fresh_identifier("com.a.b", "T1", ["com.x.y.T1"]), "com.a.b.T1")
        self.assertEqual(install.fresh_identifier("com.a.b", "T1", ["com.a.b.T1"]), "com.a.b2.T1")
        self.assertEqual(install.fresh_identifier("com.a.b.T1", "T1", ["com.a.b.T1", "com.a.b2.T1"]), "com.a.b3.T1")

    def test_custom_app_ids(self):
        self.assertEqual(install.custom_identifier(" com.me.app ", "T1"), "com.me.app.T1")
        self.assertEqual(install.custom_identifier("com.me.app.T1", "T1"), "com.me.app.T1")
        for bad in ("app", ".com.me", "com..me", "com.me.", "com.me/app", "com.me app", ""):
            with self.assertRaises(install.InstallError, msg=bad):
                install.custom_identifier(bad, "T1")

    def test_app_id_names(self):
        name = lambda main, ident=None: install.app_id_name("com.a.b", main, ident or main, "Delta", "T1")
        self.assertEqual(name("com.a.b.T1"), "Delta")
        self.assertEqual(name("com.a.b3.T1"), "Delta")
        self.assertEqual(name("com.a.b.T1", "com.a.b.T1.widget"), "Delta")
        self.assertEqual(name("com.me.x.T1"), "XC com me x")
        self.assertEqual(name("com.a.bc.T1"), "XC com a bc")
        self.assertEqual(name("com.me.x.T1", "com.me.x.T1.widget"), "XC com me x widget")
        self.assertEqual(portal.clean_name(name("com.me-1.x.T1")), "XC com me 1 x")

    def test_copies_share_livecontainers_group(self):
        install.save_installed([])
        with self.assertRaises(install.InstallError):
            install.livecontainer_group("T1")
        install.save_installed([install.Installed(bundle_id="com.kdt.livecontainer.T1", kind=install.LIVECONTAINER)])
        self.assertEqual(install.livecontainer_group("T1"), "group.com.kdt.livecontainer.T1")
        self.assertEqual(install.group_for("com.kdt.livecontainer", "T1", _NoSideStore()),
                         install.livecontainer_group("T1"))
        install.save_installed([install.Installed(bundle_id="com.kdt.livecontainer.T1",
                                                  kind=install.LIVECONTAINER_SIDESTORE)])
        self.assertEqual(install.livecontainer_group("T1"), "group.com.SideStore.SideStore.T1")
        install.save_installed([])

    def test_kinds_of_old_entries(self):
        e = install.Installed(bundle_id="com.kdt.livecontainer.T", original_id="com.kdt.livecontainer",
                              name="LiveContainer", source_url="https://github.com/LiveContainer/LiveContainer/"
                                                               "releases/download/nightly/LiveContainer.ipa")
        self.assertEqual(install.guess_kind(e), install.LIVECONTAINER)
        e.source_url = e.source_url.replace("LiveContainer.ipa", "LiveContainer+SideStore.ipa")
        self.assertEqual(install.guess_kind(e), install.LIVECONTAINER_SIDESTORE)
        e.original_id = "dev.whetstone.jitprobe"
        self.assertEqual(install.guess_kind(e), "")
        e.original_id = "com.rileytestut.AltStore.Beta"
        self.assertEqual(install.guess_kind(e), "")
        self.assertTrue(not install.reads_pairing_file(install.LIVECONTAINER)
                        and install.reads_pairing_file(install.LIVECONTAINER_SIDESTORE))


class FakePortal:
    """The developer portal's answers an install needs: App IDs it adds and
    each one's profile, with Increased Memory Limit once asked for."""

    def __init__(self, cert):
        self.cert, self.added, self.profiles, self.memory, self.groups = cert, [], [], set(), {}

    def group_id(self, team, group):
        return "grp-" + group

    def assign_group(self, team, app, group_id):
        self.groups[app.identifier] = group_id[4:]
        return True

    def add_app_id(self, team, identifier, name):
        self.added.append(identifier)
        return portal.AppId("id-" + identifier, identifier, name, {}, int(time.time()) + 7 * 86400)

    def add_increased_memory(self, team, app):
        self.memory.add(app.identifier)

    def profile(self, team, app):
        self.profiles.append(app.identifier)
        ents = {"application-identifier": "%s.%s" % (team, app.identifier), "keychain-access-groups": [team + ".*"],
                "get-task-allow": True, "com.apple.developer.team-identifier": team}
        if app.identifier in self.memory:
            ents[install.INCREASED_MEMORY] = True
        if app.identifier in self.groups:
            ents[bundle.APP_GROUPS] = [self.groups[app.identifier]]
        d = {"AppIDName": app.name, "Entitlements": ents, "DeveloperCertificates": [self.cert],
             "ExpirationDate": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)}
        return b"\x30\x80" + plistlib.dumps(d) + b"\x00\x00"


class MainProfile(unittest.TestCase):
    """Use main profile (issues 26-28; SideStore's "Keep App Extensions (Use
    Main Profile)", AltSign's signing): the app's App ID alone is registered,
    and its profile signs every extension, each under its identifier, with
    the app's application-identifier."""
    TEAM = "TEAMID1234"
    MAIN, WIDGET, SHARE = "Payload/A.app", "Payload/A.app/PlugIns/W.appex", "Payload/A.app/PlugIns/S.appex"

    @classmethod
    def setUpClass(cls):
        ident, _, _ = helpers.identity()
        cls.cert = type("Cert", (), {"der": ident.leaf, "key": ident.key, "serial": "5E21A1", "machine_id": ""})()
        info = lambda id_, exe: plistlib.dumps({"CFBundleIdentifier": id_, "CFBundleExecutable": exe,
                                                "CFBundleShortVersionString": "1.0"})
        cls.ipa = os.path.join(helpers.scratch("main-profile"), "a.ipa")
        helpers.make_ipa(cls.ipa, [(cls.MAIN + "/Info.plist", info("com.a", "A"), 0o644),
                                   (cls.MAIN + "/A", helpers.macho(0x8000), 0o755),
                                   (cls.WIDGET + "/Info.plist", info("com.a.widget", "W"), 0o644),
                                   (cls.WIDGET + "/W", helpers.macho(0x8000), 0o755),
                                   (cls.SHARE + "/Info.plist", info("com.a.share", "S"), 0o644),
                                   (cls.SHARE + "/S", helpers.macho(0x8000), 0o755)])

    def setUp(self):
        self.portal = FakePortal(self.cert.der)
        saved = install.portal_mod.Portal, install.chain_for
        install.portal_mod.Portal = lambda gs, account: self.portal
        install.chain_for = lambda leaf_info: []   # a self-signed certificate: no Apple chain
        self.addCleanup(lambda: (setattr(install.portal_mod, "Portal", saved[0]),
                                 setattr(install, "chain_for", saved[1])))

    def sign(self, opts, existing=(), on_device=(), previous=None, reuse=None):
        team = portal.Team(self.TEAM, "Team", "Individual", True)
        ctx = install.Context(None, None, team, "UDID", "Device", None, lambda *a: "Cancel", reuse, previous)
        holder = [install.Shared(self.cert, list(existing), list(on_device))]
        return install.prepare_and_sign(ctx, holder, self.ipa, opts, lambda s: None, lambda s, p: None)

    def test_an_app_keeps_its_own_group(self):
        """An app that came signed with app groups gets the first under this
        team, as AltStore and SideStore give it: iSH and LinPad find their
        container by the group in their own entitlements."""
        ident = helpers.identity()[0]
        came = lambda groups: codesign.sign_macho(helpers.macho(0x8000), codesign.Target(
            "x", {bundle.APP_GROUPS: groups}), ident)
        info = lambda id_, exe: plistlib.dumps({"CFBundleIdentifier": id_, "CFBundleExecutable": exe,
                                                "CFBundleShortVersionString": "1.0"})
        for groups, wanted in ((["group.com.valentinneagu.ish.arm64", "group.b"],
                                "group.com.valentinneagu.ish.arm64." + self.TEAM),
                               (["x", "group.b." + self.TEAM], "group.b." + self.TEAM), (["x", "group."], None)):
            self.portal = FakePortal(self.cert.der)
            d = helpers.scratch("groups")
            self.addCleanup(helpers.rmtree, d)
            self.ipa = os.path.join(d, "a.ipa")
            helpers.make_ipa(self.ipa, [(self.MAIN + "/Info.plist", info("com.a", "A"), 0o644),
                                        (self.MAIN + "/A", came(groups), 0o755),
                                        (self.WIDGET + "/Info.plist", info("com.a.widget", "W"), 0o644),
                                        (self.WIDGET + "/W", helpers.macho(0x8000), 0o755)])
            prepared = self.sign(install.Options())
            main = "com.a." + self.TEAM
            self.assertEqual(self.portal.groups, {main: wanted, main + ".widget": wanted} if wanted else {})
            with zipfile.ZipFile(prepared.path) as z:
                for d, exe in ((self.MAIN, "A"), (self.WIDGET, "W")):
                    ents = plistlib.loads(helpers.blob_at(z.read(d + "/" + exe), 5)[8:])
                    self.assertEqual(ents.get(bundle.APP_GROUPS), [wanted] if wanted else None, d)
                    self.assertEqual(plistlib.loads(z.read(d + "/Info.plist")).get("ALTAppGroups"),
                                     [wanted] if wanted else None, d)

    def test_one_app_id_signs_the_extensions(self):
        prepared = self.sign(install.Options(increased_memory=True, main_profile=True))
        main = "com.a." + self.TEAM
        self.assertEqual((self.portal.added, self.portal.profiles), ([main], [main]))
        self.assertEqual(prepared.ids, {self.MAIN: main, self.WIDGET: main + ".widget", self.SHARE: main + ".share"})
        self.assertTrue(prepared.increased_memory)
        with zipfile.ZipFile(prepared.path) as z:
            profile = z.read(self.MAIN + "/embedded.mobileprovision")
            for d, exe, ident in ((self.MAIN, "A", main), (self.WIDGET, "W", main + ".widget"),
                                  (self.SHARE, "S", main + ".share")):
                self.assertEqual(z.read(d + "/embedded.mobileprovision"), profile, d)
                self.assertEqual(plistlib.loads(z.read(d + "/Info.plist"))["CFBundleIdentifier"], ident)
                ents = plistlib.loads(helpers.blob_at(z.read(d + "/" + exe), 5)[8:])
                self.assertEqual(ents["application-identifier"], "%s.%s" % (self.TEAM, main), d)
                self.assertEqual(ents["com.apple.developer.team-identifier"], self.TEAM)
                # Increased Memory Limit is the app's: its extensions do not ask for it.
                self.assertEqual(install.INCREASED_MEMORY in ents, d == self.MAIN, d)

    def test_an_app_id_for_each_without_it(self):
        prepared = self.sign(install.Options())
        main = "com.a." + self.TEAM
        self.assertEqual(sorted(self.portal.added), sorted([main, main + ".widget", main + ".share"]))
        with zipfile.ZipFile(prepared.path) as z:
            ents = plistlib.loads(helpers.blob_at(z.read(self.WIDGET + "/W"), 5)[8:])
        self.assertEqual(ents["application-identifier"], "%s.%s.widget" % (self.TEAM, main))

    def test_a_free_team_with_one_app_id_left(self):
        nine = [portal.AppId("x%d" % n, "com.x%d.%s" % (n, self.TEAM), "X", {}, 1) for n in range(9)]
        apps = [a.identifier for a in nine]
        with self.assertRaises(install.InstallError) as e:
            self.sign(install.Options(), nine, apps)
        self.assertIn("this app needs 3, 1 of 10 are left", str(e.exception))
        self.assertTrue(str(e.exception).endswith(" Use main profile needs only one."))
        self.assertEqual(self.sign(install.Options(main_profile=True), nine, apps).main_id, "com.a." + self.TEAM)
        # A reused App ID: the extensions go under it, on its profile.
        free = portal.AppId("old", "com.old." + self.TEAM, "Old", {}, 1)
        prepared = self.sign(install.Options(main_profile=True), [free], reuse=install.Reuse(free.identifier))
        self.assertEqual(prepared.ids[self.WIDGET], free.identifier + ".widget")
        self.assertEqual(self.portal.profiles[-1], free.identifier)
        self.assertNotIn(free.identifier + ".widget", self.portal.added)

    def test_kept_and_refreshed_with_the_one_profile(self):
        o = install.Options.of(install.Options(main_profile=True).json())
        self.assertTrue(o.main_profile)
        self.assertFalse(install.Options.of({"remove_extensions": False}).main_profile, "installed before 1.3.4")
        main = "com.a." + self.TEAM
        e = install.Installed(bundle_id=main, team=self.TEAM, cert_serial=self.cert.serial, options=o,
                              ids={self.MAIN: main, self.WIDGET: main + ".widget"})
        self.assertTrue(e.signing_options().main_profile)
        sent = []
        saved = services.install_profile
        services.install_profile = lambda session, profile: sent.append(profile)
        self.addCleanup(setattr, services, "install_profile", saved)
        sh = install.Shared(self.cert, [portal.AppId("id", main, "A", {}, 1)], [main])
        out = install.refresh_profiles(self.portal, self.TEAM, None, [e], sh, lambda s: None)
        self.assertEqual(out[0][0], "ok")
        self.assertEqual((self.portal.profiles, len(sent)), ([main], 1))
        # Without it each extension's App ID is wanted: one gone needs the full refresh.
        e.options = install.Options()
        self.assertEqual(install.refresh_profiles(self.portal, self.TEAM, None, [e], sh, lambda s: None)[0][0], "full")

    def test_asked_when_ios_refuses_it(self):
        main = "com.a." + self.TEAM
        entry = install.Installed(name="A", bundle_id=main, ids={self.MAIN: main, self.WIDGET: main + ".widget"})
        job = type("Job", (), {"enterprise": None, "shared": [install.Shared(self.cert, [], [])]})()
        asked = []

        def store(answer):
            def ask(kind, title, message, options):
                asked.append((title, message, options))
                return answer(options)
            return type("Store", (), {"ask": staticmethod(ask)})()

        refused = services.ServiceError("install failed: ApplicationVerificationFailed Failed to verify code "
                                        "signature of A.app/PlugIns/W.appex : 0xe8008016 (The executable was "
                                        "signed with invalid entitlements.)")
        mp = install.Options(increased_memory=True, main_profile=True)
        decide = lambda answer, error=refused, opts=mp: app_mod.App.main_profile_refused(
            store(answer), job, error, opts, entry)
        each = decide(lambda o: o[0])
        self.assertEqual(asked[-1], ("Main profile refused", "iOS refused A with its extensions on the main profile.",
                                     ["An App ID for each extension (1 more)", "Install without extensions",
                                      "Cancel"]))
        self.assertEqual((each.main_profile, each.remove_extensions, each.increased_memory), (False, False, True))
        bare = decide(lambda o: o[1])
        self.assertEqual((bare.main_profile, bare.remove_extensions), (False, True))
        self.assertIsNone(decide(lambda o: None), "no page: the refusal stands")
        self.assertIsNone(decide(lambda o: "Cancel"))
        n = len(asked)
        # Not asked: a refusal of another kind, an upload that failed, no main profile.
        self.assertIsNone(decide(lambda o: o[0], services.ServiceError("install failed: APIInternalError Failed to "
                                                                       "unarchive journal entry data")))
        self.assertIsNone(decide(lambda o: o[0], services.ServiceError("afc: write failed")))
        self.assertIsNone(decide(lambda o: o[0], refused, install.Options(main_profile=False)))
        self.assertEqual(len(asked), n)

        # The next try keeps the App ID and identifiers of the refused one, and a new app stays new.
        tries = []

        def attempt(job_, ipa, opts, reuse, e, new):
            tries.append((opts.main_profile, e.bundle_id, new))
            if len(tries) == 1:
                e.bundle_id, e.ids = main, {self.MAIN: main, self.WIDGET: main + ".widget"}
                raise refused
            return "A is installed."

        fresh = install.Installed(name="A")
        me = type("Store", (), {"_sign_and_install": staticmethod(attempt), "main_profile_refused": staticmethod(
            lambda job_, error, opts, e: app_mod.App.main_profile_refused(store(lambda o: o[0]), job_, error, opts,
                                                                          e))})()
        self.assertEqual(app_mod.App.sign_and_install(me, job, self.ipa, mp, install.Reuse(), fresh),
                         "A is installed.")
        self.assertEqual(tries, [(True, "", True), (False, main, True)])

class _NoSideStore:
    """An IPA without SideStore's framework, for group_for."""
    files = {}


class Labels(unittest.TestCase):
    def test_app_id_labels(self):
        ids = [portal.AppId(i, i, n, {}, 0) for i, n in (
            ("com.rileytestut.AltStore.T", "AltStore"), ("com.rileytestut.AltStore.T.Widget", "HuskWidget"),
            ("com.kdt.livecontainer.T", "LiveContainer"), ("com.kdt.livecontainer.T.Share", "LCShare"),
            ("com.SideStore.SideStore.T", "SideStore"), ("com.SideStore.SideStore.T.AltWidget", "AltWidget"))]
        apps = [("com.rileytestut.AltStore.T", "Husk"), ("com.kdt.livecontainer.T", "LiveContainer")]
        entries = [install.Installed(bundle_id="com.rileytestut.AltStore.T", original_id="com.leviidev.Husk")]
        rows = [(r["title"], r["note"], r["app"]) for r in app_mod.label_app_ids(ids, apps, entries)]
        self.assertEqual(rows, [("AltStore", "used by Husk", "Husk"),
                                ("Husk", "created under the AltStore App ID", "Husk"),
                                ("LiveContainer", "", "LiveContainer"),
                                ("LiveContainer", "extension", "LiveContainer"),
                                ("SideStore", "", ""),
                                ("AltWidget", "under SideStore", "")])


OLD_MAC = "<MacBookPro13,3> <Mac OS X;10.12.6;16G29> <com.apple.AuthKit/1 (com.apple.akd/1.0)>"


class Anisette(unittest.TestCase):
    def info(self, c, ua):
        return {"client_info": c, "user_agent": ua}

    def test_claims_on_a_macos_library_server(self):
        adv = self.info(OLD_MAC, "akd/1.0 CFNetwork/811.5.4 Darwin/16.7.0")
        self.assertEqual(anisette.claim_info(anisette.ADVERTISED, adv), adv)
        self.assertEqual(anisette.claim_info(anisette.CURRENT_MAC, adv)["client_info"],
                         anisette.CURRENT_MAC_CLIENT_INFO)
        for c in anisette.CLAIMS:
            self.assertIsNotNone(anisette.Anisette.for_claim("https://example.invalid", adv, c))

    def test_a_windows_server_is_only_itself(self):
        adv = self.info("<PC> <Windows;6.2(0,0);9200> <com.apple.AuthKit/1 (com.apple.iTunes/12.12.4.1)>",
                        "akd/1.0 CFNetwork/808.1.4")
        self.assertIsNotNone(anisette.Anisette.for_claim("https://example.invalid", adv, anisette.ADVERTISED))
        self.assertIsNone(anisette.Anisette.for_claim("https://example.invalid", adv, anisette.CURRENT_MAC))

    def test_android_library_is_recognised(self):
        self.assertTrue(anisette.android_adi(self.info(
            "<MacBookPro13,2> <macOS;13.1;22C65> <com.apple.AuthKit/1 (com.apple.dt.Xcode/3594.4.19)>", "")))
        self.assertTrue(anisette.android_adi(self.info("<Pixel 6> <Android;12;0> <com.apple.AuthKit/1 (com.apple.akd/1.0)>", "")))
        self.assertFalse(anisette.android_adi(self.info(OLD_MAC, "")))

    def test_baristores_source_not_answering_keeps_the_picks(self):
        """The first run of 1.4.3 with BariStore's source not answering: 1.4.2's
        picks, cached, stay, as that source's."""
        pick = {"source": "BariStore", "source_url": "https://github.com/LiveContainer/LiveContainer/releases",
                "channel": "stable", "version": "3.8.0", "date": "", "url": "https://x/LiveContainer.ipa", "size": 0,
                "sha256": "", "min_os": "", "notes": "", "warning": "", "copy": ""}
        store.state.write_private(store.state.path("catalog.json"), json.dumps([
            {"key": "com.kdt.livecontainer|LiveContainer.ipa", "bundle_id": "com.kdt.livecontainer",
             "name": "LiveContainer", "featured": True, "recommended": True, "versions": [pick]}]))

        def get(c, url, accept):
            raise http.HttpError("timed out")

        saved = store.get
        store.get = get
        try:
            # 1.4.2's list: BariStore's source joins it, once.
            store.save_sources([])
            store.state.write_private(store.state.path("defaults-seen"),
                                      "\n".join(u for u, _ in store.DEFAULT_SOURCES if u != store.OWN))
            catalog, listed = store.refresh()
        finally:
            store.get = saved
        self.assertEqual([(a["key"], [v["source_url"] for v in a["versions"]]) for a in catalog],
                         [("com.kdt.livecontainer|LiveContainer.ipa", [store.OWN])])
        self.assertTrue(listed[0]["own"] and listed[0]["error"])


class News(unittest.TestCase):
    """A source's news, as AltStore and SideStore show it (1.4.0)."""

    def test_parsed_newest_first(self):
        doc = {"news": [{"title": "Old", "date": "2026-01-02", "identifier": "o", "url": "javascript:x"},
                        {"title": " ", "date": "2026-12-01"},
                        {"title": "New", "caption": " Out now ", "date": "2026-12-01T10:00:00Z",
                         "tintColor": "#FF8800", "imageURL": "https://i/x.png", "url": "https://n/1",
                         "appID": "com.x", "localized": {"tr": {"title": " Yeni ", "caption": "Çıktı"},
                                                         "ja": {"title": " "}, "es": "Nuevo"}}]
                + [{"title": "N%d" % n, "date": "2025-01-%02d" % (n + 1)} for n in range(12)]}
        out = store.parse_news(doc, "S", "https://s")
        self.assertEqual(len(out), store.NEWS_PER_SOURCE)
        self.assertEqual([n["title"] for n in out[:2]], ["New", "Old"])
        self.assertEqual({k: out[0][k] for k in ("id", "caption", "tint", "url", "apps", "source", "source_url")},
                         {"id": "New", "caption": "Out now", "tint": "FF8800", "url": "https://n/1", "apps": ["com.x"],
                          "source": "S", "source_url": "https://s"})
        self.assertEqual(out[0]["localized"], {"tr": {"title": "Yeni", "caption": "Çıktı"}})
        self.assertEqual((out[1]["id"], out[1]["url"], out[1]["localized"], out[1]["apps"]), ("o", "", {}, []))
        self.assertEqual(store.parse_news({"apps": []}, "S", "https://s"), [])

    def test_baristores_stories_name_more_apps(self):
        """A story of BariStore's source names every app it is about; another
        source's `baristore` is not read."""
        doc = {"news": [{"title": "New apps", "date": "2026-12-11", "appID": "com.a",
                         "baristore": {"apps": ["com.b", "com.a", " ", 3, "com.c"]}}]}
        self.assertEqual(store.parse_news(doc, "BariStore", store.OWN)[0]["apps"], ["com.a", "com.b", "com.c"])
        self.assertEqual(store.parse_news(doc, "S", "https://s")[0]["apps"], ["com.a"])
        doc["news"][0].update(appID="", baristore={"apps": "com.b"})
        self.assertEqual(store.parse_news(doc, "BariStore", store.OWN)[0]["apps"], [])

    def test_a_source_that_does_not_answer_keeps_its_news(self):
        store.state.write_private(store.state.path("catalog.json"), "[]")
        store.state.write_private(store.state.path("news.json"), json.dumps([
            {"title": "Kept", "date": "2026-01-01", "source_url": "https://a.example/s.json"},
            {"title": "Gone", "date": "2026-01-01", "source_url": "https://b.example/s.json"}]))

        class R:
            ok, status = True, 200

            def json(self):
                return {"name": "b", "apps": [], "news": [{"title": "Fresh", "date": "2026-02-01"}]}

        def get(c, url, accept):
            if url.startswith("https://a.") or url == store.OWN:
                raise http.HttpError("timed out")
            return R()

        saved = store.get
        store.get = get
        try:
            store.save_sources([store.source("https://%s.example/s.json" % n, n) for n in "ab"])
            store.refresh()
        finally:
            store.get = saved
        self.assertEqual([n["title"] for n in store.cached_news()], ["Fresh", "Kept"])


class Portal(unittest.TestCase):
    def test_csr_verifies_with_openssl(self):
        path = os.path.join(helpers.scratch("csr"), "csr.pem")
        with open(path, "w") as f:
            f.write(portal.build_csr(crypto.rsa_generate()))
        out = subprocess.run(["openssl", "req", "-in", path, "-noout", "-verify", "-subject"], capture_output=True,
                             text=True)
        text = out.stdout + out.stderr
        self.assertIn("verify OK", text)
        self.assertIn("SERFIX", text)

    def test_free_and_paid_teams(self):
        team = lambda kind, ms: {"type": kind, "memberships": [{"name": n} for n in ms]}
        self.assertTrue(portal.is_free(team("Individual", ["Xcode Free Provisioning Program"])))
        self.assertTrue(portal.is_free(team("Individual", [])))
        self.assertFalse(portal.is_free(team("Individual", ["Apple Developer Program"])))
        self.assertFalse(portal.is_free(team("Individual", ["Apple Developer Program", "Xcode Free Provisioning Program"])))
        self.assertFalse(portal.is_free(team("Company/Organization", [])))

    def test_reads_are_asked_again(self):
        # Issue 29: what only reads is asked again when the network or
        # Apple's server fails; what changes something is not.
        answers, slept = [], []

        class Reply:
            def __init__(self, status, text):
                self.status, self.text = status, text

            def read(self):
                return self.text

        class Http:
            def post(self, url, headers, body):
                a = answers.pop(0)
                if isinstance(a, Exception):
                    raise a
                return a

        class Gs:
            http = Http()

            def portal_headers(self):
                return type("H", (), {"pairs": lambda self: []})()

            def base_headers(self, json):
                return {}

        account = type("A", (), {"xcode_token": "t", "adsid": "d"})()
        p = portal.Portal(Gs(), account)
        ok = Reply(200, plistlib.dumps({"resultCode": 0, "appIds": []}))
        saved = portal.time.sleep
        portal.time.sleep = slept.append
        try:
            answers[:] = [http.HttpError("timed out"), Reply(503, b"<html>"), ok]
            self.assertEqual(p.call("listAppIds", "T")["appIds"], [])
            self.assertEqual(slept, list(portal.RETRY_WAITS))
            answers[:] = [http.HttpError("timed out")] * 3
            with self.assertRaises(portal.PortalError):
                p.call("listTeams")
            answers[:] = [http.HttpError("timed out"), ok]
            with self.assertRaises(portal.PortalError):
                p.call("addAppId", "T")
            self.assertEqual(len(answers), 1)
        finally:
            portal.time.sleep = saved

    def test_names_are_cleaned(self):
        self.assertEqual(portal.clean_name("LiveContainer+SideStore"), "LiveContainer SideStore")
        self.assertEqual(portal.clean_name("!!!"), "SERFIX App")


class Small(unittest.TestCase):
    def test_long_logs_keep_their_last_lines(self):
        path = os.path.join(helpers.scratch("log"), "log.txt")
        text = "".join("line %d\n" % n for n in range(300000))
        with open(path, "w") as f:
            f.write(text)
        log.trim(path)
        with open(path) as f:
            kept = f.read()
        self.assertTrue(400000 < len(kept) <= log.TRIMMED)
        self.assertTrue(kept.startswith("line ") and kept.endswith("line 299999\n") and text.endswith(kept))

    def test_second_factor_ways(self):
        listed = {"trustedPhoneNumbers": [{"id": 3, "pushMode": "voice", "numberWithDialCode": "+90 (•••) •••-••12"},
                                          {"id": 2, "pushMode": "sms", "nonFTEU": True}],
                  "authenticationType": "hsa2"}
        ways = gsa.ways_of(listed)
        self.assertEqual(ways.numbers, [(3, "+90 (•••) •••-••12", True), (2, "your trusted number", False)])
        self.assertFalse(ways.no_devices)
        nothing = gsa.ways_of({"noTrustedDevices": True})
        self.assertEqual((nothing.numbers, nothing.no_devices), ([], True))
        menu = gsa.prompt(("phone", 2, False), ways, "That code was wrong. Try again.")
        self.assertEqual(menu.message, "That code was wrong. Try again. Enter the code Apple texted to your trusted number.")
        self.assertEqual([v for v, _ in menu.options], ["call:3", "text:2", "call:2", "devices", "again"])
        self.assertEqual(gsa.answer_of("call:3"), ("way", ("phone", 3, True)))
        self.assertEqual(gsa.answer_of("text:2"), ("way", ("phone", 2, False)))
        self.assertEqual(gsa.answer_of("devices"), ("way", gsa.DEVICES))
        self.assertEqual(gsa.answer_of("again"), ("again",))
        self.assertEqual(gsa.answer_of(" 123-456 "), ("code", "123456"))
        refused = {"serviceErrors": [{"code": "-28248", "title": "Verification Failed",
                                      "message": "Verification codes can't be sent to this phone number at this time."}]}
        self.assertEqual(gsa.service_error(refused), (
            "-28248", "Verification Failed: Verification codes can't be sent to this phone number at this time."))
        self.assertIsNone(gsa.service_error(None))

    def test_redirects_chunks_gzip_and_kept_connections(self):
        import gzip
        listener = socket.create_server(("127.0.0.1", 0))
        port = listener.getsockname()[1]

        def serve():
            for connections in (1, 2):
                conn, _ = listener.accept()
                threading.Thread(target=answer, args=(conn, connections), daemon=True).start()

        def answer(conn, connections):
            with conn:
                f = conn.makefile("rb")
                while True:
                    line = f.readline()
                    if not line:
                        break
                    path, length = line.split(b" ")[1].decode(), 0
                    while True:
                        h = f.readline()
                        if h == b"\r\n":
                            break
                        if h.lower().startswith(b"content-length:"):
                            length = int(h.split(b":")[1])
                    body = f.read(length)
                    if path == "/old":
                        conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /new\r\nContent-Length: 0\r\n\r\n")
                    elif path == "/new":
                        packed = gzip.compress(b"hello, unpacked")
                        a, b = packed[:len(packed) // 2], packed[len(packed) // 2:]
                        out = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Encoding: gzip\r\n\r\n"
                        for part in (a, b):
                            out += b"%x\r\n" % len(part) + part + b"\r\n"
                        conn.sendall(out + b"0\r\n\r\n")
                    else:
                        reply = b"%s %d %s" % (body, connections, path.encode())
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(reply) + reply)

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        c = http.Client(timeout=10)
        r = c.get("http://127.0.0.1:%d/old" % port)
        self.assertEqual((r.status, r.text()), (200, "hello, unpacked"))
        r = c.post("http://127.0.0.1:%d/echo" % port, body=b"posted")
        self.assertEqual(r.text(), "posted 1 /echo")        # still the first connection
        r = http.Client(timeout=10, fresh=True).get("http://127.0.0.1:%d/x" % port)
        self.assertEqual(r.text(), " 2 /x")
        t.join(5)
        listener.close()

    def test_a_kept_connection_the_server_dropped(self):
        # One the server (or the network) closed while it was idle is not
        # taken again: a new one is made at once (1.4.0-alpha.5).
        listener = socket.create_server(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        accepted, done = [], threading.Event()

        def serve():
            for n in (1, 2):
                conn, _ = listener.accept()
                accepted.append(n)
                with conn, conn.makefile("rb") as f:
                    while f.readline() not in (b"\r\n", b""):
                        pass
                    reply = b"%d" % n
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\n" + reply)
                    if n == 2:
                        done.wait(5)

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        c = http.Client(timeout=10)
        self.assertEqual(c.get("http://127.0.0.1:%d/a" % port).text(), "1")
        for _ in range(50):
            if len(accepted) == 1 and http._dropped(c._idle[("http", "127.0.0.1", port)][0][0]):
                break
            time.sleep(0.05)
        self.assertTrue(http._dropped(c._idle[("http", "127.0.0.1", port)][0][0]))
        self.assertEqual(c.get("http://127.0.0.1:%d/b" % port).text(), "2")
        self.assertFalse(http._dropped(c._idle[("http", "127.0.0.1", port)][0][0]))
        done.set()
        t.join(5)
        listener.close()


if __name__ == "__main__":
    unittest.main()
