"""The page's server on Linux, with the real App: the key and the Host it
answers to, Add IPA's upload, a file shared with LiveContainer, a task
refused while another runs, exports saved when the page has no share
sheet, Install to LiveContainer without the device, the iOS version, a
Shortcut's task taken by the running store only while it is in front.

    python3 -I tests/test_web.py"""

import http.client
import json
import os
import plistlib
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from baristore import app as app_mod, state, web  # noqa: E402

KEY = "a" * 32


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(state.home(), exist_ok=True)
        cls.app = app_mod.App()
        cls.port = free_port()
        cls.quit = threading.Event()
        cls.web = web.Web(cls.app, cls.port, KEY, cls.quit.set)
        cls.web.start()

    @classmethod
    def tearDownClass(cls):
        cls.web.stop()

    def request(self, method, path, body=None, host=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": host or "127.0.0.1:%d" % self.port}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def action(self, **request):
        r, data = self.request("POST", "/%s/api/action" % KEY, json.dumps(request).encode(),
                               headers={"Content-Type": "application/json"})
        return json.loads(data)

    def test_key_and_host(self):
        r, data = self.request("GET", "/%s/" % KEY)
        self.assertEqual(r.status, 200)
        self.assertIn(b"Picture in Picture", data)
        self.assertEqual(self.request("GET", "/%s/" % KEY, host="localhost:%d" % self.port)[0].status, 200)
        self.assertEqual(self.request("GET", "/%s/" % KEY, host="evil.example:%d" % self.port)[0].status, 403)
        self.assertEqual(self.request("GET", "/%s/" % ("b" * 32))[0].status, 404)
        r, _ = self.request("GET", "/%s" % KEY)
        self.assertEqual((r.status, r.getheader("Location")), (301, "/%s/" % KEY))
        r, data = self.request("GET", "/%s/api/ping" % KEY)
        self.assertEqual(json.loads(data)["busy"], False)
        self.assertTrue(self.web.answers())

    def test_upload_and_share(self):
        src = os.path.join(helpers.scratch("web"), "A.ipa")
        info = plistlib.dumps({"CFBundleIdentifier": "com.example.a", "CFBundleExecutable": "A",
                               "CFBundleDisplayName": "Example", "CFBundleShortVersionString": "1.0"})
        helpers.make_ipa(src, [("Payload/A.app/Info.plist", info, 0o644),
                               ("Payload/A.app/A", helpers.macho(0x4000), 0o755),
                               ("Payload/A.app/big.bin", os.urandom(5 << 20), 0o644)])
        with open(src, "rb") as f:
            data = f.read()
        r, body = self.request("POST", "/%s/api/upload" % KEY, data)
        got = json.loads(body)
        self.assertTrue(got["ok"], got)
        self.assertEqual((got["name"], got["bundle_id"], got["version"], got["size"]),
                         ("Example", "com.example.a", "1.0", len(data)))
        self.assertTrue(os.path.isfile(got["path"]))
        # Install to LiveContainer of an added IPA: LiveContainer downloads it from this address.
        share = web.Share(got["path"])
        try:
            url = share.url()
            self.assertTrue(url.startswith("http://127.0.0.1:%d/share/" % self.port))
            r, served = self.request("GET", url[len("http://127.0.0.1:%d" % self.port):])
            self.assertEqual((r.status, served), (200, data))
            # The server's thread marks it done after its last write, which the client may read first.
            until = time.monotonic() + 5
            while not share.done() and time.monotonic() < until:
                time.sleep(0.01)
            self.assertTrue(share.done())
            self.assertEqual(share.sent(), len(data))
        finally:
            share.close()
        self.assertEqual(self.request("GET", url[len("http://127.0.0.1:%d" % self.port):])[0].status, 404)

    def test_not_an_ipa(self):
        before = set(os.listdir(state.path("ipas"))) if os.path.isdir(state.path("ipas")) else set()
        r, body = self.request("POST", "/%s/api/upload" % KEY, b"not a zip" * 100)
        self.assertFalse(json.loads(body)["ok"])
        self.assertEqual(set(os.listdir(state.path("ipas"))), before)

    def test_one_task_at_a_time(self):
        release = threading.Event()
        self.assertTrue(self.app.spawn("Holding", {"action": "update", "bundle_id": "com.x"},
                                       lambda a: release.wait(10) and "held"))
        try:
            # The app it is about, whose icon the page shows with the task.
            self.assertEqual({k: self.app.snapshot()["task"][k] for k in ("action", "app")},
                             {"action": "update", "app": "com.x"})
            got = self.action(action="refresh_all")
            self.assertEqual(got, {"ok": False, "message": web.BUSY})
            got = self.action(action="app_options", bundle_id="x", name="X", increased_memory=True)
            self.assertFalse(got["ok"])
        finally:
            release.set()
        for _ in range(100):
            if not self.app.busy():
                break
            threading.Event().wait(0.05)
        self.action(action="dismiss")
        self.assertEqual(self.action(action="nonsense")["ok"], False)

    def test_livecontainer_without_the_device(self):
        # Off Wi-Fi or without LocalDevVPN LiveContainer's sources cannot be
        # read: it downloads the app itself (1.4.0).
        from baristore import store
        from baristore.device import session
        app = {"name": "X"}
        version = {"url": "https://s.example/x.ipa", "source_url": "https://s.example/s.json"}
        opened = []
        saved = store.sources, self.app._version, self.app.lc_sources, self.app.open_livecontainer
        self.addCleanup(lambda: (setattr(store, "sources", saved[0]), setattr(self.app, "_version", saved[1]),
                                 setattr(self.app, "lc_sources", saved[2]),
                                 setattr(self.app, "open_livecontainer", saved[3])))
        store.sources = lambda: [{"url": "https://s.example/s.json", "name": "S"}]
        self.app._version = lambda key, index: (app, version)

        def unreachable():
            raise session.NoRoute(session.NO_VPN)
        self.app.lc_sources = unreachable
        self.app.open_livecontainer = opened.append
        self.assertEqual(self.app.lc_install("x", 0), "LiveContainer downloads and installs X.")
        self.app.lc_sources = lambda: []
        self.assertIn("in its Sources now", self.app.lc_install("x", 0))
        self.assertEqual(opened, ["livecontainer://install?url=https%3A%2F%2Fs.example%2Fx.ipa",
                                  "livecontainer://source?url=https%3A%2F%2Fs.example%2Fs.json"])

    def test_certificates_kept_for_offline(self):
        # The list Apple gave last shows off Wi-Fi too (1.4.0-alpha.5); signing
        # out forgets it.
        from baristore.apple import portal
        listed = [{"serial": "AB12", "name": "iPhone Developer"}]

        class Cert:
            def __init__(self, d):
                self.d = d

            def json(self):
                return self.d

        class FakePortal:
            def __init__(self, *a):
                pass

            def certificate_list(self, team):
                return [Cert(d) for d in listed]
        saved = portal.Portal, self.app.apple, self.app.team
        self.addCleanup(lambda: (setattr(portal, "Portal", saved[0]), setattr(self.app, "apple", saved[1]),
                                 setattr(self.app, "team", saved[2])))
        portal.Portal = FakePortal
        self.app.apple = lambda: (None, None)
        self.app.team = lambda: type("Team", (), {"id": "TEAM"})()
        self.assertEqual(self.action(action="kept_certificates"), {"ok": True})
        self.assertEqual(self.action(action="certificates")["list"], listed)
        kept = self.action(action="kept_certificates")
        self.assertEqual(kept["list"], listed)
        self.assertLessEqual(abs(kept["at"] - time.time()), 5)
        self.app.sign_out()
        self.assertEqual(self.app.kept_certificates(), {})

    def test_ios_version(self):
        # Setup refuses below iOS 27: SystemVersion.plist, else the Darwin version.
        import io
        from baristore import ashell
        real_open, real_uname = getattr(ashell, "open", None), ashell.os.uname
        term = os.environ.get("TERM_PROGRAM")

        def restore():
            if real_open is None:
                del ashell.open
            else:
                ashell.open = real_open
            ashell.os.uname = real_uname
            os.environ.pop("TERM_PROGRAM", None)
            if term is not None:
                os.environ["TERM_PROGRAM"] = term
            ashell.ios_version.cache_clear()
        self.addCleanup(restore)

        def version(plist, darwin="26.2.0", term="a-Shell"):
            def fake_open(path, mode="r"):
                if plist is None:
                    raise FileNotFoundError(path)
                return io.BytesIO(plistlib.dumps(plist))
            ashell.open = fake_open
            ashell.os.uname = lambda: type("U", (), {"release": darwin})()
            os.environ["TERM_PROGRAM"] = term
            ashell.ios_version.cache_clear()
            return ashell.ios_version()
        self.assertEqual(version({"ProductName": "iPhone OS", "ProductVersion": "27.2.1"}), "27.2.1")
        self.assertEqual(version({"ProductName": "iPadOS", "ProductVersion": "26.4"}), "26.4")
        self.assertIsNone(version({"ProductName": "macOS", "ProductVersion": "27.0"}))
        self.assertEqual(version(None, "26.2.0"), "27")
        self.assertEqual(version(None, "25.0.0"), "26")
        self.assertEqual(version(None, "24.1.0"), "18")
        self.assertIsNone(version(None, term="xterm"))

    def test_hidden_and_cancel(self):
        before = self.app.hidden_at
        r, _ = self.request("POST", "/%s/api/hidden" % KEY, b"")
        self.assertEqual(r.status, 204)
        self.assertGreater(self.app.hidden_at, before)
        self.assertTrue(self.action(action="cancel")["ok"])
        self.assertTrue(self.app.cancelled.is_set())
        self.app.cancelled.clear()

    def test_opened_when_the_page_went_hidden(self):
        # isForeground run from Python's thread answers 0 (in front) every time: the page's beacon decides.
        from baristore import ashell
        saved = ashell._run
        ashell._run = lambda args, timeout=10, data=None: 0
        try:
            sent = time.time()
            hidden = lambda: sent + 1 if time.time() > sent + 0.6 else 0.0
            self.assertTrue(ashell.open_url("livecontainer://x", hidden))
            started = time.monotonic()
            self.assertFalse(ashell.open_url("livecontainer://x", lambda: 0.0))
            self.assertGreater(time.monotonic() - started, 3.5)
        finally:
            ashell._run = saved

    def test_reports_open_as_github_issues(self):
        import urllib.parse
        from types import SimpleNamespace
        from baristore import ashell, doctor
        from baristore.apple import gsa
        gsa.Account(email="jane.doe@example.com", first_name="Jane", last_name="Doe").save()
        state.write_private(state.path("team"), "ABCDE12345\nJane Doe\nfree")
        saved = doctor.flow.load_record, self.app.open_app, ashell.copy
        doctor.flow.load_record = lambda: SimpleNamespace(peer=SimpleNamespace(name="Jane's iPhone", model="iPhone14,5",
                                                                               udid="0000"))
        opened, copied = [], []
        self.app.open_app = lambda url: opened.append(url) or True
        ashell.copy = lambda text: copied.append(text) or True
        try:
            with open(state.path("serfix.log"), "w") as f:
                f.write("".join("line %d: paired with Jane's iPhone, jane.doe@example.com; Developer Mode on\n" % i
                                for i in range(400)))

            def parts(url):
                self.assertTrue(url.startswith(doctor.ISSUES + "?"))
                self.assertLessEqual(len(url), doctor.URL_LIMIT)
                return dict(urllib.parse.parse_qsl(url.split("?", 1)[1]))

            url, whole, cut = doctor.issue(self.app, "bug", "  It  stops ", "Pairing stops at 3 of 5.", True)
            q = parts(url)
            self.assertEqual((q["title"], q["labels"]), ("[Bug] It stops", "bug"))
            self.assertEqual(cut, doctor.LOG)
            self.assertNotIn("photo", q["body"])
            for text in (q["body"], whole):
                self.assertNotIn("jane.doe@example.com", text)
                self.assertNotIn("Jane's iPhone", text)
                self.assertIn("Developer Mode", text)
            self.assertIn("line 399: paired with [hidden]", q["body"])
            self.assertNotIn("line 210:", q["body"])
            self.assertTrue("line 210:" in whole, "the whole report has the lines the link left out")
            self.assertIn("SERFIX %s" % doctor.VERSION, q["body"].split("<details>")[0])
            url, _, cut = doctor.issue(self.app, "bug", "", "It stops.", False)
            self.assertFalse(cut)
            self.assertNotIn("<details>", parts(url)["body"])
            self.assertEqual(parts(url)["title"], "[Bug] It stops.")
            url, _, cut = doctor.issue(self.app, "idea", "Dark icons", "Please " + "很" * 3000, True)
            self.assertEqual(cut, doctor.ALL)
            self.assertEqual(parts(url), {"title": "[Feature Request] Dark icons", "body": doctor.PASTE,
                                          "labels": "enhancement"})
            got = self.action(action="report", kind="bug", title="It stops", text="At 3 of 5.", logs=True)
            self.assertEqual((got["ok"], got["opened"]), (True, True))
            self.assertIn("too long", got["message"])
            self.assertTrue("line 210:" in copied[-1])
            # Photos the page copied: the issue says to paste them, and a cut log does not go over them.
            copied.clear()
            got = self.action(action="report", kind="bug", title="It stops", text="At 3 of 5.", logs=True, photos=2)
            self.assertEqual((got["opened"], got["copied"], copied), (True, False, []))
            self.assertNotIn("too long", got["message"])
            self.assertIn("the 2 photos side by side.", parts(opened[-1])["body"].split("<details>")[0])
            got = self.action(action="report", kind="idea", title="Dark icons", text="Please " + "很" * 3000, photos=1)
            self.assertTrue(got["copied"] and "Paste the photo SERFIX copied here." in copied[-1])
            self.assertFalse(self.action(action="report", kind="idea", title=" ", text="")["ok"])
        finally:
            doctor.flow.load_record, self.app.open_app, ashell.copy = saved
            for name in ("account.plist", "team", "serfix.log"):
                os.remove(state.path(name))

    def test_languages(self):
        # The page's catalogs, under the key like the page; no other file of the package.
        r, data = self.request("GET", "/%s/lang/tr.json" % KEY)
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "application/json; charset=utf-8"))
        self.assertEqual(json.loads(data)["Language"], "Dil")
        self.assertEqual(self.request("GET", "/%s/lang/xx.json" % KEY)[0].status, 404)
        self.assertEqual(self.request("GET", "/%s/lang/../web.py" % KEY)[0].status, 404)
        self.assertEqual(self.request("GET", "/lang/tr.json")[0].status, 404)

    def test_pictures_too_big_come_back_smaller(self):
        """Without Pillow (a-Shell mini) a picture is served as it is, not kept by the browser, until the page sends
        a copy that fits back (/api/picture); then that copy is served, kept by the browser."""
        import urllib.parse
        from baristore import icons, png
        url = "https://example.com/icon.png"
        path = icons._path(url, icons.ICON)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        big, small = png.encode(512, 512, bytes(512 * 512 * 3)), png.encode(120, 120, bytes(120 * 120 * 3))
        with open(path, "wb") as f:
            f.write(big)
        icon = "/%s/icon?u=%s" % (KEY, urllib.parse.quote(url, safe=""))
        r, data = self.request("GET", icon)
        self.assertEqual((r.status, data, r.getheader("Cache-Control")), (200, big, "no-store"))
        picture = "/%s/api/picture?u=%s&s=%d" % (KEY, urllib.parse.quote(url, safe=""), icons.ICON)
        self.assertEqual(self.request("POST", picture, big)[0].status, 400)
        self.assertEqual(self.request("POST", "/%s/api/picture?u=x&s=120" % KEY, small)[0].status, 400)
        self.assertEqual(self.request("POST", picture, small)[0].status, 204)
        r, data = self.request("GET", icon)
        self.assertEqual((data, r.getheader("Cache-Control")), (small, "private, max-age=604800"))
        self.assertEqual(self.request("POST", picture, small)[0].status, 400)    # it fits already

    def test_save_export(self):
        import base64
        got = self.action(action="save_export", name="SERFIX-Pairing.plist",
                          base64=base64.b64encode(b"<plist/>").decode())
        self.assertTrue(got["ok"])
        self.assertIn("a-Shell › SERFIX › SERFIX-Pairing.plist", got["message"])
        with open(os.path.join(state.exports(), "SERFIX-Pairing.plist"), "rb") as f:
            self.assertEqual(f.read(), b"<plist/>")
        self.assertFalse(self.action(action="save_export", name="../evil.txt", base64="AA==")["ok"])

    def test_certificate_for_another_baristore(self):
        # Export to BariStore on another device: the same .p12 named .bscert, which AirDrop does not hand to
        # Settings as a profile (owner, 1.4.3); saved where Files shows it when the page has no share sheet.
        import base64
        from baristore.apple import portal as portal_mod
        from baristore.sign import p12
        ident, _, _ = helpers.identity()
        self.app.signing_cert = lambda serial="": portal_mod.DevCert(ident.leaf, ident.key, "1A2B", "")
        try:
            f = self.app.export_certificate(True)
            plain = self.app.export_certificate()
        finally:
            del self.app.signing_cert
        self.assertEqual((f["name"], f["type"]), ("SERFIX-Certificate.bscert", "application/octet-stream"))
        self.assertEqual((plain["name"], plain["type"]), ("SERFIX-Certificate.p12", "application/x-pkcs12"))
        self.assertEqual(p12.open_p12(base64.b64decode(f["base64"]), f["password"])[0], ident.leaf)
        got = self.action(action="save_export", name=f["name"], base64=f["base64"])
        self.assertTrue(got["ok"])
        self.assertIn("SERFIX-Certificate.bscert", got["message"])

    def test_watch_makes_a_hung_listener_again(self):
        # A listener that takes connections but never answers (each check hangs until its timeout).
        w = web.Web(self.app, free_port(), KEY, lambda: None)
        w.every, w.late = 0.2, 0.6
        made = []
        w.server = type("S", (), {"shutdown": lambda s: None, "server_close": lambda s: None})()
        w.answers = lambda: threading.Event().wait(0.4)
        w.start = lambda: (made.append(1), w.stopped.set())
        t = threading.Thread(target=w.watch, daemon=True)
        t.start()
        t.join(10)
        web.Share.port = self.port
        self.assertEqual(made, [1])

    def test_no_listener_made_again_once_stopped(self):
        # An update stops the listener: a check making it again then would keep the next build off the port.
        w = web.Web(self.app, free_port(), KEY, lambda: None)
        w.start()
        w.stop()
        w.make_again()
        web.Share.port = self.port
        self.assertFalse(w.answers())

    def watch_through(self, waits, answers, asked=0.0, left=0.0):
        """Web.watch over a fake listener: its waits last as `waits` says (a long one is a-Shell stopped), then
        it ends. How often it made the listener again, the pages it opened, the page's address."""
        w = web.Web(self.app, free_port(), KEY, lambda: None)
        w.every, w.late = 0.05, 0.3
        w.asked_at, w.left_at = asked, left
        made, opened, lasting = [], [], iter(waits)
        w.server = type("S", (), {"shutdown": lambda s: None, "server_close": lambda s: None})()
        w.answers = lambda: answers(w)
        w.start = lambda: made.append(1)

        class Waits:
            def is_set(self):
                return False

            def wait(self, _):
                d = next(lasting, None)
                if d is not None:
                    time.sleep(d)
                return d is None
        w.stopped = Waits()
        saved = web.ashell.show_page
        web.ashell.show_page = opened.append
        try:
            w.watch()
        finally:
            web.ashell.show_page = saved
            web.Share.port = self.port
        return len(made), opened, w.url()

    def test_listener_made_again_at_once_after_a_stop(self):
        # iOS took the listener while a-Shell was stopped: made again at the first miss, not a check later.
        self.assertEqual(self.watch_through([0.5, 0.05], lambda w: False)[0], 1)
        # Otherwise two misses in a row.
        self.assertEqual(self.watch_through([0.05], lambda w: False)[0], 0)
        self.assertEqual(self.watch_through([0.05, 0.05, 0.05], lambda w: False)[0], 1)

    def test_a_blank_page_opened_again(self):
        # Back in front, a-Shell reloads the page before the listener answers: a page iOS ended stays blank,
        # and asks for nothing. Opened again once.
        now = time.time()
        _, opened, url = self.watch_through([0.5, 0.05, 0.05], lambda w: True, asked=now)
        self.assertEqual(opened, [url])
        # Stopped again before the next check: judged at the check after it.
        _, opened, url = self.watch_through([0.5, 0.5, 0.05, 0.05], lambda w: True, asked=now)
        self.assertEqual(opened, [url])

        # The page asks for something after a-Shell came back: it is there.
        def asks(w):
            w.asked_at = time.time()
            return True
        self.assertEqual(self.watch_through([0.5, 0.05], asks, asked=now)[1], [])
        # It was left (a-Shell's terminal) before a-Shell was stopped, or never there.
        self.assertEqual(self.watch_through([0.5, 0.05], lambda w: True, asked=now, left=now + 0.01)[1], [])
        self.assertEqual(self.watch_through([0.5, 0.05], lambda w: True)[1], [])
        # No stop, no page opened.
        self.assertEqual(self.watch_through([0.05, 0.05], lambda w: True, asked=now - 60)[1], [])

    def test_the_page_there_or_left(self):
        before = time.time()
        self.request("GET", "/%s/api/ping" % KEY)
        self.request("POST", "/%s/api/hidden" % KEY, b"")
        self.assertLess(self.web.asked_at, before)          # the watch's checks and a beacon are not the page
        self.request("GET", "/%s/api/state" % KEY)
        self.assertGreaterEqual(self.web.asked_at, before)
        self.assertLess(self.web.left_at, self.web.asked_at)
        r, _ = self.request("POST", "/%s/api/hidden?left" % KEY, b"")
        self.assertEqual(r.status, 204)
        self.assertGreaterEqual(self.web.left_at, self.web.asked_at)

    def test_front_while_the_page_is_shown(self):
        # Shown, the page asks for the state every 0.9 s; hidden (a Picture in Picture) it says so, and the beacon
        # on going hidden ends it at once.
        ping = lambda: json.loads(self.request("GET", "/%s/api/ping" % KEY)[1])["front"]
        self.request("POST", "/%s/api/hidden" % KEY, b"")
        self.request("GET", "/%s/api/state?hidden" % KEY)
        self.assertFalse(ping())
        self.request("GET", "/%s/api/state" % KEY)
        self.assertTrue(ping())
        self.request("POST", "/%s/api/hidden" % KEY, b"")
        self.assertFalse(ping())
        self.request("GET", "/%s/api/state" % KEY)
        self.web.shown_at -= 3.5            # no ask for 3.5 s: a-Shell is not in front
        self.assertFalse(ping())

    def test_a_shortcut_task_goes_to_the_store_only_in_front(self):
        # owner, 1.4.1: a-Shell mini left in the app switcher, its store took the Refresh all Shortcut's task, iOS
        # stopped it, and the Shortcut said "The operation took too long"; the store refreshed once opened again.
        import contextlib
        import io
        from baristore import main

        class Elsewhere(main.Running):
            """The store as a-Shell's extension sees it: in another process."""
            def ask(self, path, body=None, timeout=4):
                answer = super().ask(path, body, timeout)
                if path == "api/ping" and answer:
                    answer["pid"] = -1
                return answer
        running = Elsewhere(self.port, KEY)
        saved = app_mod.App.refresh_all
        app_mod.App.refresh_all = lambda a: "Refreshed there." if a is self.app else "Refreshed here."

        def refresh():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main.refresh(*main.task_store(running))
            return code, out.getvalue().strip()
        try:
            self.request("POST", "/%s/api/hidden" % KEY, b"")
            self.assertEqual(main.task_store(running), (None, False))
            self.assertEqual(refresh(), (0, "Refreshed here."))
            self.request("GET", "/%s/api/state" % KEY)
            self.assertEqual(main.task_store(running), (running, False))
            self.assertEqual(refresh(), (0, "Refreshed there."))
            self.app.dismiss_task()
            # Execute Long Command runs the command in a-Shell itself: a store there runs as long as it does.
            self.request("POST", "/%s/api/hidden" % KEY, b"")
            here = main.Running(self.port, KEY)
            self.assertEqual(main.task_store(here), (here, False))
            self.assertEqual(refresh(), (0, "Refreshed here."))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main.refresh(*main.task_store(here)), 0)
            self.assertEqual(self.app.snapshot()["task"]["step"], "Refreshed there.")
            self.app.dismiss_task()
            self.assertTrue(self.app.busy_lock.acquire(blocking=False))
            try:
                for shown in (True, False):
                    if not shown:
                        self.request("POST", "/%s/api/hidden" % KEY, b"")
                    self.assertTrue(main.task_store(running)[1])
                    self.assertEqual(refresh(), (1, "Couldn't refresh the apps. SERFIX is busy with another task."))
            finally:
                self.app.busy_lock.release()
        finally:
            app_mod.App.refresh_all = saved

    def test_progress_for_execute_long_command(self):
        # owner, 1.4.1: Execute Long Command took too long as well; iOS may end one that reports no progress.
        import contextlib
        import io
        from baristore import ashell, main
        sent, answer = [], [True]
        saved = ashell.progress, app_mod.App.refresh_all, main.progress

        def refresh_all(a):
            for n in range(3):
                a.step("Signing again: %d of 3" % (n + 1))
                time.sleep(1.1)
            return "Apps refreshed."
        ashell.progress = lambda done, total, text="": sent.append((done, total, text)) or answer[0]
        app_mod.App.refresh_all = refresh_all
        try:
            main.progress = main.Progress(True)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main.refresh(None, False), 0)
            self.assertEqual(out.getvalue().strip(), "Apps refreshed.")
            self.assertGreaterEqual(len(sent), 3)
            counts = [d for d, _, _ in sent]
            self.assertEqual(counts, sorted(set(counts)))                      # it only grows
            self.assertTrue(all(t == main.Progress.TOTAL and 0 < d < t for d, t, _ in sent))
            self.assertIn("Signing again: 2 of 3", [text for _, _, text in sent])
            # Where a-Shell takes no progress (its extension), it is not asked again; nor for a command typed.
            sent.clear()
            answer[0] = False
            main.progress = main.Progress(True)
            with contextlib.redirect_stdout(io.StringIO()):
                main.refresh(None, False)
            self.assertEqual(len(sent), 1)
            sent.clear()
            main.progress = main.Progress(False)
            with contextlib.redirect_stdout(io.StringIO()):
                main.refresh(None, False)
            self.assertEqual(sent, [])
        finally:
            ashell.progress, app_mod.App.refresh_all, main.progress = saved

    def test_progress_text_is_plain_words(self):
        # ios_system joins a command's arguments and splits them again: no quotes, nothing a shell reads.
        from baristore import ashell
        ran, saved = [], ashell._run
        ashell._run = lambda args, timeout=10, data=None: ran.append(args) or 0
        try:
            self.assertTrue(ashell.progress(5, 100, "Couldn't sign \"Aidoku\": 40% <done> | $x"))
            self.assertEqual(ran[-1], ["progress", "5/100", "Couldn’t", "sign", "Aidoku", ":", "40%", "done", "x"])
            ashell.progress(6, 100, "Uygulamalar yenileniyor: 2 / 3")
            self.assertEqual(ran[-1], ["progress", "6/100", "Uygulamalar", "yenileniyor:", "2", "/", "3"])
        finally:
            ashell._run = saved

    def test_a_stopped_store_is_not_waited_for(self):
        # iOS stopped a-Shell: its listener still takes the connection (the kernel's backlog), nothing answers.
        from baristore import main
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(8)
            started = time.monotonic()
            self.assertEqual(main.task_store(main.Running(s.getsockname()[1], KEY)), (None, False))
            self.assertLess(time.monotonic() - started, 2.5)

    def test_the_same_port_after_a_restart(self):
        # The page's last answers leave its port's connections in TIME_WAIT: the next build still gets the port.
        from baristore import main
        port = free_port()
        w = web.Web(self.app, port, KEY, lambda: None)
        w.start()
        for _ in range(3):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/%s/api/ping" % KEY, headers={"Host": "127.0.0.1:%d" % port})
            c.getresponse().read()
            c.close()
        w.stop()
        web.Share.port = self.port          # the store's own server again
        self.assertEqual(main.free_port(port), port)

    def test_listener_made_again(self):
        # As when iOS took a suspended a-Shell's sockets: the old listener is gone, a new one answers.
        self.web.server.shutdown()
        self.web.server.server_close()
        self.assertFalse(self.web.answers())
        self.web.start()
        self.assertTrue(self.web.answers())


if __name__ == "__main__":
    unittest.main()
