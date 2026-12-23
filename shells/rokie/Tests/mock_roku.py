#!/usr/bin/env python3
"""Mock Roku ECP server for Rokie CI tests.

Serves device-info / apps XML shaped like a real Roku and records every
keypress/launch/search path it receives to a log file the test harness reads.
Usage: mock_roku.py <port> <logfile>
"""
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18060
LOG = sys.argv[2] if len(sys.argv) > 2 else "/tmp/rokie-mock.log"

DEVICE_INFO = """<?xml version="1.0" encoding="UTF-8" ?>
<device-info>
  <udn>mock-udn-1234</udn>
  <serial-number>X00000MOCK01</serial-number>
  <device-id>MOCKDEVICE01</device-id>
  <vendor-name>Roku</vendor-name>
  <model-number>4802X</model-number>
  <model-name>Roku Ultra</model-name>
  <friendly-device-name>Living Room Roku</friendly-device-name>
  <software-version>14.1.4</software-version>
  <network-type>wifi</network-type>
  <power-mode>PowerOn</power-mode>
  <ecp-setting-mode>enabled</ecp-setting-mode>
  <is-tv>false</is-tv>
  <is-stick>false</is-stick>
  <supports-suspend>true</supports-suspend>
</device-info>
"""

APPS = """<?xml version="1.0" encoding="UTF-8" ?>
<apps>
  <app id="12" type="appl" version="5.2.100">Netflix</app>
  <app id="13" type="appl" version="8.1.0">Prime Video</app>
  <app id="837" type="appl" version="2.22.110005091">YouTube</app>
  <app id="tvinput.hdmi1" type="tvin" version="1.0.0">HDMI 1</app>
</apps>
"""


class Handler(BaseHTTPRequestHandler):
    def _record(self):
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(
                f"{self.command} {self.path} "
                f"host={self.headers.get('Host')} "
                f"content-length={self.headers.get('Content-Length')}\n"
            )

    def _send(self, body, content_type="text/xml; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._record()
        if self.path.startswith("/query/device-info"):
            body = DEVICE_INFO
            # ?mode=limited|disabled|permissive simulates the Roku OS
            # 14.1+ Network access setting in device-info.
            for mode in ("limited", "disabled", "permissive"):
                if f"mode={mode}" in self.path:
                    body = body.replace(
                        "<ecp-setting-mode>enabled</ecp-setting-mode>",
                        f"<ecp-setting-mode>{mode}</ecp-setting-mode>",
                    )
            self._send(body)
        elif self.path == "/query/apps":
            self._send(APPS)
        elif self.path == "/query/active-app":
            self._send('<active-app><app id="12">Netflix</app></active-app>')
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        self._record()
        # Strict firmware simulation: a POST with no Content-Length
        # header at all is rejected (411). Rokie must send curl -d ''
        # style requests with an explicit empty body.
        if self.headers.get("Content-Length") is None:
            self.send_response(411)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        # Simulate Limited Network access: control endpoints 403 while
        # queries still answer. Tests use the Info key for this.
        if self.path == "/keypress/Info":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    open(LOG, "w").close()
    print(f"mock roku on {PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
