"""One-command local server for Rate Explorer.

    python serve.py            -> http://127.0.0.1:8765/<newest rate_explorer_vXX.html> (opens your browser)
    python serve.py --port 9000 --no-open

Serves this folder only, on this computer only (127.0.0.1). Ctrl+C to stop.
"""
from __future__ import annotations

import argparse
import functools
import glob
import http.server
import os
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))


class Handler(http.server.SimpleHTTPRequestHandler):
    def guess_type(self, path):
        if path.endswith((".gz", ".enc")):
            return "application/octet-stream"      # raw bytes; the page decompresses / decrypts itself
        if path.endswith(".webmanifest"):
            return "application/manifest+json"
        return super().guess_type(path)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    pages = sorted(glob.glob(os.path.join(HERE, "rate_explorer_v*.html")))
    page = os.path.basename(pages[-1]) if pages else ""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), functools.partial(Handler, directory=HERE))
    url = f"http://127.0.0.1:{a.port}/{page}"
    print(f"Rate Explorer: {url}\nCtrl+C to stop.", flush=True)
    if not a.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
