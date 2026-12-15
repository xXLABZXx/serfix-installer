"""The page: a small HTTP server on 127.0.0.1 under a random path, the page's
key (other apps and websites on the device can reach a loopback port, but
not guess the path), Host checked against the loopback (no DNS rebinding).
a-Shell's own web view shows it (main.py). A file handed to another app
(Install to LiveContainer) has an address of its own, see `Share`.

iOS takes a suspended app's sockets: a listener that stops answering is
made again on the same port (`Web.watch`, as Open Minis's server did), and
the page, which keeps polling, goes on by itself; a page that went blank
meanwhile is opened again."""

import json
import os
import pkgutil
import re
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import BRANCH, REPOSITORY, ashell, icons, install, state, store, switch
from .device import session as session_mod
from .log import line as log
from .sign import bundle

HEAD_WAIT = 15      # a request's head must come this soon (browsers open connections ahead of need)
BODY_WAIT = 60      # an upload that sends nothing for this long has stopped
PIECE = 4 << 20
# The photos a report may carry (the page's limit too).
PHOTOS = 4
# SERFIX's loopback profile for Clash Mi (docs/loopback.yaml), from the branch this build updates from.
LOOPBACK_PROFILE = "https://raw.githubusercontent.com/%s/%s/docs/loopback.yaml" % (REPOSITORY, BRANCH)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # a-Shell's web view drops a request it no longer needs (a poll cut
        # short when a-Shell goes to the background): no traceback for that.
        import sys
        e = sys.exc_info()[1]
        if not isinstance(e, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout,
                              TimeoutError)):
            log("web: %s" % e)


class Share:
    """A file handed to another app on this device by address (Install to
    LiveContainer: LiveContainer downloads it like any other IPA). Served at
    /share/<128-bit random>/<file name> to whoever asks 127.0.0.1 for it,
    without the page's key, until closed."""

    shares = {}
    lock = threading.Lock()
    port = 0

    def __init__(self, path):
        self.path, self.size = path, os.path.getsize(path)
        self.id = os.urandom(16).hex()
        self.name = os.path.basename(path)
        self.bytes, self.whole = 0, False
        with Share.lock:
            Share.shares[self.id] = self

    def url(self):
        return "http://127.0.0.1:%d/share/%s/%s" % (Share.port, self.id, self.name)

    def sent(self):
        return self.bytes

    def done(self):
        return self.whole

    def close(self):
        with Share.lock:
            Share.shares.pop(self.id, None)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"       # every answer closes its connection
    timeout = HEAD_WAIT

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body=b"", kind="text/plain", cache="no-store", extra=()):
        body = body.encode() if isinstance(body, str) else body
        try:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout, TimeoutError):
            pass

    def _json(self, value):
        self._send(200, json.dumps(value), "application/json")

    def _route(self):
        """(route, query) for a request with the page's key, else None (and
        the answer sent)."""
        web = self.server.web
        host = self.headers.get("Host") or ""
        if host not in ("127.0.0.1:%d" % web.port, "localhost:%d" % web.port):
            self._send(403)
            return None
        rest = self.path.lstrip("/")
        key, slash, route = rest.partition("/")
        if key != web.key:
            self._send(404)
            return None
        if not slash:
            # The page's address without its last '/': the page's own
            # addresses are relative to it.
            self._send(301, extra=[("Location", "/%s/" % web.key)])
            return None
        route, _, query = ("/" + route).partition("?")
        if route not in ("/api/ping", "/api/hidden"):
            web.asked_at = time.time()      # the page is there (Web.watch)
        return route, query

    def _body(self, most):
        n = int(self.headers.get("Content-Length") or 0)
        if n > most:
            self._send(413)
            return None
        self.connection.settimeout(BODY_WAIT)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        if self.path.startswith("/share/") and (self.headers.get("Host") or "").startswith(("127.0.0.1:",
                                                                                            "localhost:")):
            return self._share(self.path[len("/share/"):])
        r = self._route()
        if r is None:
            return
        route, query = r
        app = self.server.web.app
        if route == "/":
            return self._send(200, pkgutil.get_data(__package__, "page.html"), "text/html; charset=utf-8")
        if route in ("/logo.png", "/icon.png"):
            # icon.png: the logo without its corners, for a Shortcut on the Home Screen (iOS rounds it).
            # The PNG, else its base64 text copy, else the SVG logo.
            try:
                return self._send(200, pkgutil.get_data(__package__, route[1:]), "image/png",
                                  "private, max-age=604800")
            except OSError:
                pass
            try:
                import base64
                return self._send(200, base64.b64decode(pkgutil.get_data(__package__, route[1:] + ".b64")),
                                  "image/png", "private, max-age=604800")
            except OSError:
                pass
            try:
                return self._send(200, pkgutil.get_data(__package__, "logo.svg"), "image/svg+xml",
                                  "private, max-age=604800")
            except OSError:
                return self._send(404)
        if re.fullmatch(r"/lang/[a-z]{2}(-Hant)?\.json", route):
            # The page's texts in a language (page.html, useLanguage); the page asks again after an update.
            try:
                return self._send(200, pkgutil.get_data(__package__, route[1:]), "application/json; charset=utf-8")
            except OSError:
                return self._send(404)
        if route == "/icon":
            q = urllib.parse.parse_qs(query)
            url = (q.get("u") or [""])[0]
            try:
                size = int((q.get("s") or [icons.ICON])[0])
                data = icons.get(store.client(), url, size)
            except ValueError:
                return self._send(404)
            # One bigger than its size (no Pillow) is not kept by the browser: the page sends a smaller copy
            # back, which is what it gets the next time.
            cache = "private, max-age=604800" if icons.fits(data, size) else "no-store"
            return self._send(200, data, icons.kind(data), cache)
        if route == "/api/ping":
            from .app import boot_id
            return self._json({"boot": boot_id(), "busy": app.busy(), "front": self.server.web.front(),
                               "pid": os.getpid()})
        if route == "/api/state":
            if query != "hidden":
                self.server.web.shown_at = time.time()
            return self._json(dict(app.snapshot(), loopback_profile=LOOPBACK_PROFILE))
        if route == "/api/catalog":
            return self._json(app.catalog())
        self._send(404)

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        route, query = r
        app = self.server.web.app
        if route.startswith("/api/upload-icon"):
            # A picture for an app's icon (the page sends it square, 512 px).
            body = self._body(4 << 20)
            if body is None:
                return
            try:
                name = icons.save_custom_icon(body)
                return self._json({"ok": True, "icon": name, "url": icons.custom_icon_url(name)})
            except (ValueError, OSError) as e:
                return self._json({"ok": False, "message": str(e)})
        if route.startswith("/api/upload"):
            return self._json(self._upload())
        if route == "/api/picture":
            # The page's smaller copy of a picture served bigger than its size (icons.keep_small).
            q = urllib.parse.parse_qs(query)
            body = self._body(icons.MAX_BYTES)
            if body is None:
                return
            try:
                icons.keep_small((q.get("u") or [""])[0], int((q.get("s") or [icons.ICON])[0]), body)
            except (ValueError, OSError):
                return self._send(400)
            return self._send(204)
        if route == "/api/hidden":
            # The page went hidden (a beacon): another app came in front (ashell.open_url);
            # "left": it was left, for a-Shell's terminal or a reload (Web.watch).
            self._body(1 << 10)
            app.hidden_at = time.time()
            if query == "left":
                self.server.web.left_at = app.hidden_at
            return self._send(204)
        if route == "/api/switch":
            # Setup's "Switching from another version?": the switch file's
            # text (or a file found in a-Shell's folder) and its password.
            body = self._body(switch.MOST + (1 << 20))
            if body is None:
                return
            try:
                request = json.loads(body or b"null")
            except ValueError:
                request = None
            return self._json(switch_in(app, request if isinstance(request, dict) else {}))
        body = self._body(1 << 20)
        if body is None:
            return
        if route == "/api/action":
            try:
                request = json.loads(body or b"null")
            except ValueError:
                request = None
            return self._json(action(app, request if isinstance(request, dict) else {}, self.server.web))
        self._send(404)

    def _upload(self):
        """Add IPA: the page sends the file's bytes as the request body. They
        go straight to ~/.serfix/ipas/ (never all in memory), 4 MiB at a
        time, then the app inside is read for the install sheet."""
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {"ok": False, "message": "The file is empty."}
        started = time.monotonic()
        d = state.path("ipas")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "added-%s.ipa" % os.urandom(6).hex())
        self.connection.settimeout(BODY_WAIT)
        received, failure = 0, None
        with open(path, "wb") as f:
            while received < n:
                try:
                    piece = self.rfile.read(min(PIECE, n - received))
                except OSError:
                    piece = b""
                if not piece:
                    failure = "Sending stopped before the end."
                    break
                try:
                    f.write(piece)
                except OSError:
                    failure = "Cannot save the file (is the device full?)."
                    break
                received += len(piece)
        if failure:
            os.remove(path)
            return {"ok": False, "message": failure}
        try:
            info = bundle.peek(path)
        except bundle.BundleError as e:
            os.remove(path)
            return {"ok": False, "message": str(e)}
        log("upload: %s %s (%d MB in %.1f s)" % (info.id, info.version, n // 1000000, time.monotonic() - started))
        return {"ok": True, "path": path, "name": info.name, "bundle_id": info.id, "version": info.version,
                "size": n, "icon_url": icons.ipa_icon_url(path),
                "info": {"extensions": info.extensions, "removable": info.removable}}

    def _share(self, rest):
        """A share's address answered with the file, a mebibyte at a time."""
        with Share.lock:
            share = Share.shares.get(rest.split("/", 1)[0])
        if share is None:
            return self._send(404)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(share.size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            done = 0
            share.bytes = 0
            with open(share.path, "rb") as f:
                while done < share.size:
                    piece = f.read(1 << 20)
                    if not piece:
                        break
                    self.wfile.write(piece)
                    done += len(piece)
                    share.bytes = done
            self.wfile.flush()
            if done == share.size:
                share.whole = True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout, TimeoutError):
            pass


class Web:
    """The page's server at 127.0.0.1:`port`, under `key`."""

    every, late = 3, 8      # watch: seconds between checks; a check this late means a-Shell was stopped
    shown = 3               # front: the page asks for the state every 0.9 s while it is shown

    def __init__(self, app, port, key, on_quit):
        self.app, self.port, self.key, self.quit = app, port, key, on_quit
        self.server = None
        self.stopped = threading.Event()
        self.guard = threading.Lock()       # the listener is made again (watch) or closed (stop), never both
        self.asked_at = self.left_at = 0.0      # the page's last request (not a beacon), its last leaving
        self.shown_at = 0.0                     # the page's last ask for the state while it was shown
        Share.port = port

    def start(self):
        """Raises OSError when the port cannot be taken."""
        self.server = Server(("127.0.0.1", self.port), Handler)
        self.server.web = self
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True,
                         name="web").start()

    def stop(self):
        """Closes the listener for good: a check of `watch` making it again
        meanwhile closes it here, or sees it stopped and makes none (a
        listener left on the port would keep the next build off it)."""
        self.stopped.set()
        with self.guard:
            if self.server is not None:
                self.server.shutdown()
                self.server.server_close()

    def url(self):
        return "http://127.0.0.1:%d/%s/" % (self.port, self.key)

    def front(self):
        """Whether the page is shown (a-Shell in front): it asked for the
        state while shown in the last 3 s, and did not go hidden since.
        Behind another app, iOS stops a-Shell within seconds (main.py:
        a Shortcut's task goes to the running store only while it is in
        front, or runs in the command's process)."""
        return time.time() - self.shown_at < self.shown and self.shown_at > self.app.hidden_at

    def answers(self):
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=3) as s:
                s.sendall(("GET /%s/api/ping HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % (self.key, self.port)).encode())
                return s.recv(16).startswith(b"HTTP/1.0 200")
        except OSError:
            return False

    def watch(self):
        """Asks its own address every 3 s; two misses in a row make the
        listener again (iOS takes a suspended app's sockets), and one after
        a-Shell was stopped. Coming back in front, a-Shell reloads the page
        at once, before the listener is made again: a page iOS ended
        meanwhile stayed blank (owner, 1.3.5: a white page until a-Shell was
        left and opened again). So a page that was there when a-Shell was
        stopped, and asks nothing until the next check, is opened again."""
        misses, last, back = 0, time.time(), 0.0
        while not self.stopped.wait(self.every):
            stopped = time.time() - last > self.late       # late by far: a-Shell was stopped
            if back and not stopped and self.asked_at < back:
                log("web: the page asked for nothing since a-Shell came back: opening it again")
                ashell.show_page(self.url())
            back = 0.0
            if stopped:
                misses = 1          # a miss now is the stop's: made again at once
                if self.asked_at > self.left_at:
                    back = time.time()
            answered = self.answers()
            last = time.time()      # after the check: one that hung is not a gap
            if answered:
                misses = 0
                continue
            misses += 1
            log("web: the page's address did not answer (%d)" % misses)
            if misses >= 2:
                self.make_again()
                misses = 0

    def make_again(self):
        with self.guard:
            if self.stopped.is_set():
                return
            log("web: making the page's listener again")
            try:
                self.server.shutdown()
                self.server.server_close()
            except OSError:
                pass
            for _ in range(20):
                try:
                    self.start()
                    return
                except OSError:
                    if self.stopped.wait(0.5):
                        return


def _s(r, k):
    v = r.get(k)
    return v if isinstance(v, str) else ""


def _int(r, k):
    v = r.get(k)
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _reuse(app, r):
    """The install sheet's App ID choice: one picked from the list, or a
    custom one typed (checked, the team appended)."""
    custom = _s(r, "custom_id")
    pick = app.custom_app_id(custom) if custom.strip() else (_s(r, "reuse_id") or None)
    return install.Reuse(pick, r.get("reuse_extensions") is True)


def _options(r):
    return install.Options(r.get("remove_extensions") is True, r.get("increased_memory") is True, _s(r, "icon"),
                           main_profile=r.get("main_profile") is True)


BUSY = "SERFIX is busy with another task: try again once it ends."


def switch_in(app, r):
    from .app import TaskError
    log("page: switch_in")
    try:
        done = app.switch_in(_s(r, "text"), _s(r, "password"), _s(r, "path"))
    except TaskError as e:
        log("switch: %s" % e)
        return {"ok": False, "message": str(e)}
    except Exception as e:
        log("switch: failed: %r" % e)
        return {"ok": False, "message": "The switch failed: %s" % (str(e) or type(e).__name__)}
    done["ok"] = True
    return done


def action(app, r, web):
    from . import doctor
    from .app import TaskError
    name = _s(r, "action")
    ok = lambda message="": {"ok": True, "message": message}
    if name != "answer":
        log("page: %s" % name)

    def started(title, job, retry=True, renew=True):
        # retry: True (this request again), False, or the request to send instead.
        if not app.spawn(title, r if retry is True else retry or None, job, renew):
            return {"ok": False, "message": BUSY}
        return ok("started")

    try:
        if name == "check":
            from .pairing import flow
            if flow.load_record() is None:
                app.check_route()
            else:
                app.device(wait=False)
                # What is on the device (whether LiveContainer is, for one).
                try:
                    app.load_device_apps()
                except Exception:
                    pass
            return ok("connected")
        if name == "pair":
            return started("Pairing", lambda a: a.pair())
        if name == "login":
            email, password = _s(r, "email"), _s(r, "password")
            if not email or not password:
                return {"ok": False, "message": "Enter your Apple ID email and password"}
            return started("Signing in", lambda a: a.login(email, password), retry=False, renew=False)
        if name == "enterprise":
            try:
                return ok(app.use_enterprise(_s(r, "p12"), _s(r, "password"), _s(r, "profile")))
            except TaskError as e:
                return {"ok": False, "message": str(e)}
        if name == "enterprise_stop":
            app.stop_enterprise(_s(r, "serial"))
            return ok("stopped")
        if name == "sign_out":
            app.sign_out()
            return ok("signed out")
        if name == "answer":
            value = r.get("value")
            app.answer(_int(r, "id"), value if isinstance(value, str) else None)
            return ok()
        if name == "cancel":
            app.cancelled.set()
            return ok("cancelling")
        if name == "dismiss":
            app.dismiss_task()
            return ok()
        if name == "catalog_refresh":
            app.refresh_catalog()
            return ok()
        if name == "source_add":
            app.add_source(_s(r, "url"))
            return ok("added")
        if name == "source_remove":
            app.remove_source(_s(r, "url"))
            return ok("removed")
        if name == "install":
            key, index, reuse, opts, signer = _s(r, "key"), _int(r, "version"), _reuse(app, r), _options(r), \
                _s(r, "signer")
            return started("Installing %s" % _s(r, "name"), lambda a: a.install_version(key, index, opts, reuse, signer))
        if name == "install_local":
            path, reuse, opts, signer = _s(r, "path"), _reuse(app, r), _options(r), _s(r, "signer")
            return started("Installing %s" % _s(r, "name"), lambda a: a.install_local(path, opts, reuse, signer))
        if name == "lc_install":
            key, index = _s(r, "key"), _int(r, "version")
            return started("%s to LiveContainer" % _s(r, "name"), lambda a: a.lc_install(key, index))
        if name == "lc_install_local":
            path = _s(r, "path")
            return started("%s to LiveContainer" % _s(r, "name"), lambda a: a.lc_install_local(path))
        if name == "app_options":
            bid, title = _s(r, "bundle_id"), _s(r, "name")
            icon = r.get("icon") if isinstance(r.get("icon"), str) else None
            if app.busy():
                return {"ok": False, "message": BUSY}
            if app.set_app_options(bid, r.get("increased_memory") is True, icon):
                return started("Signing %s again" % title, lambda a: a.sign_again(bid),
                               {"action": "sign_again", "bundle_id": bid, "name": title})
            return ok("Saved: %s gets it with its next update." % title)
        if name == "sign_again":
            bid = _s(r, "bundle_id")
            return started("Signing %s again" % _s(r, "name"), lambda a: a.sign_again(bid))
        if name == "clear_cache":
            return ok(app.clear_cache())
        if name == "clear_ipas":
            return ok(app.clear_ipas())
        if name == "cache_size":
            cache, ipas = app.cache_sizes()
            return {"ok": True, "cache": cache, "ipas": ipas}
        if name == "refresh":
            bid = _s(r, "bundle_id")
            return started("Refreshing %s" % _s(r, "name"), lambda a: a.refresh_app(bid))
        if name == "refresh_all":
            return started("Refreshing all apps", lambda a: a.refresh_all())
        if name == "delete":
            bid = _s(r, "bundle_id")
            return started("Deleting %s" % _s(r, "name"), lambda a: a.delete_app(bid))
        if name == "jit":
            bid, script = _s(r, "bundle_id"), _s(r, "script") or None
            if r.get("lc") is True:
                return started("JIT for %s" % _s(r, "name"), lambda a: a.enable_jit_lc(bid, script))
            return started("JIT for %s" % _s(r, "name"), lambda a: a.enable_jit(bid, script))
        if name == "lc_apps":
            try:
                app.load_lc_apps()
            except Exception as e:
                return {"ok": False, "message": str(e)}
            return ok()
        if name == "lc_open":
            if app.open_app("livecontainer://livecontainer-launch?bundle-name=" + install.percent_encode(_s(r, "folder"))):
                return ok("opened")
            return {"ok": False, "message": "LiveContainer did not open. Is it installed and trusted (Settings › General › "
                                            "VPN & Device Management)?"}
        if name == "script_add":
            from .device import jsjit
            try:
                return {"ok": True, "id": jsjit.add(_s(r, "name"), _s(r, "text"))}
            except (ValueError, OSError) as e:
                return {"ok": False, "message": str(e)}
        if name == "script_remove":
            from .device import jsjit
            sid = _s(r, "id")
            jsjit.remove(sid)
            m = state.settings()["jit_scripts"]
            state.save_settings({"jit_scripts": {k: v for k, v in m.items() if v != sid}})
            return ok("removed")
        if name == "app_ids":
            app.load_app_ids()
            return ok()
        if name == "check_self_update":
            app.check_self_update()
            return ok()
        if name == "check_updates":
            app.check_updates()
            return ok()
        if name == "ipa_info":
            return {"ok": True, "info": app.ipa_info(_s(r, "key"), _int(r, "version"))}
        if name == "set_channel":
            return ok(app.set_channel(_s(r, "bundle_id"), _s(r, "channel")))
        if name == "anisette":
            return ok(app.set_anisette(_s(r, "url")))
        if name == "anisette_add":
            return ok(app.add_anisette(_s(r, "url")))
        if name == "anisette_remove":
            app.remove_anisette(_s(r, "url"))
            return ok("removed")
        if name == "update_app":
            bid = _s(r, "bundle_id")
            return started("Updating %s" % _s(r, "name"), lambda a: a.update_app(bid))
        if name == "update_all":
            return started("Updating apps", lambda a: a.update_all())
        if name == "update":
            return started("Updating SERFIX", lambda a: a.update())
        if name == "place_pairing":
            bid = _s(r, "bundle_id")
            return started("Pairing file", lambda a: a.place_pairing(bid))
        if name == "switch_files":
            return {"ok": True, "files": switch.found()}
        if name == "export_pairing":
            return {"ok": True, "file": app.export_pairing()}
        if name == "save_export":
            return ok(app.save_export(_s(r, "name"), _s(r, "base64")))
        if name == "certificates":
            return {"ok": True, "list": app.certificates()}
        if name == "kept_certificates":
            return {"ok": True, **app.kept_certificates()}
        if name == "revoke_certificate":
            serial = _s(r, "serial")
            return started("Revoking a certificate", lambda a: a.revoke_certificate(serial))
        if name == "export_certificate":
            bscert = r.get("bscert") is True

            def export(a):
                f = a.export_certificate(bscert)
                a.offer_next({"label": "Share the file", "share": f})
                return "%s is ready. Its password:" % f["name"]
            return started("Exporting the certificate", export)
        if name == "import_certificate":
            data, password = _s(r, "base64"), _s(r, "password")
            return started("Importing a certificate", lambda a: a.import_certificate(data, password), retry=False)
        if name == "lc_certificate":
            return started("Certificate for LiveContainer", lambda a: a.lc_certificate())
        if name == "settings":
            state.save_settings(r.get("settings") if isinstance(r.get("settings"), dict) else {})
            return ok("saved")
        if name == "report":
            photos = r.get("photos") if type(r.get("photos")) is int and 0 <= r["photos"] <= PHOTOS else 0
            opened, message, copied = app.report("bug" if _s(r, "kind") == "bug" else "idea", _s(r, "title"),
                                                 _s(r, "text"), r.get("logs") is True, photos)
            return {"ok": True, "opened": opened, "message": message, "copied": copied}
        if name == "log":
            return ok(doctor.report(app, False))
        if name == "checks":
            return ok(doctor.report(app, True))
        if name == "reset":
            app.reset()
            return ok("reset")
        if name == "copy":
            from . import ashell
            return ok("Copied." if ashell.copy(_s(r, "text")) else "")
        if name == "open_shortcuts":
            return ok("opened" if app.open_app("shortcuts://") else "")
        if name == "clashmi_profile":
            # Clash Mi's own link for a profile (its SchemeHandler's install-config): it opens its Add Profile with ours.
            link = "clashmi://install-config?" + urllib.parse.urlencode({"url": LOOPBACK_PROFILE, "name": "SERFIX"})
            return ok("opened" if app.open_app(link) else "")
        if name == "open_link":
            # A source's news or an app's page, in Safari: a link in a-Shell's
            # web view would replace the store's page.
            url = _s(r, "url")
            if not re.fullmatch(r"https?://[^\s]+", url):
                raise ValueError("not a web address")
            return ok("opened" if app.open_app(url) else "")
        if name == "quit":
            threading.Thread(target=lambda: (time.sleep(0.3), web.quit()), daemon=True).start()
            return ok("bye")
        return {"ok": False, "message": "unknown action %s" % name}
    except Exception as e:
        if not isinstance(e, (TaskError, ValueError, RuntimeError, OSError, session_mod.Searching)):
            log("page: %s failed: %r" % (name, e))
        return {"ok": False, "message": str(e) or type(e).__name__}
