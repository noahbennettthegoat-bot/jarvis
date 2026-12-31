#!/usr/bin/env python3
"""
A tiny fake SearxNG server — for developing Jarvis's web tasks with no internet.

Serves SearxNG's JSON shape (``GET /search?format=json&q=…``) with canned
results that mention whatever you searched for, so the whole chain
(plan → ack → search → summarise → report) runs end to end offline.

    python3 scripts/fake_searx.py            # listens on :8888
    JARVIS_SEARX_URL=http://127.0.0.1:8888 python3 -m backend.main

Then say:  "Hey Jarvis, search the web for the best current AI"
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8888

CANNED = {
    "default": [
        {
            "title": "Frontier model roundup",
            "url": "https://example.com/roundup",
            "content": (
                "As of this year the strongest general models are clustered at the "
                "top: GPT-5 leads most public benchmarks, with Claude and Gemini "
                "within a few points. Open-weight models remain roughly a "
                "generation behind the leaders."
            ),
        },
        {
            "title": "Independent benchmark leaderboard",
            "url": "https://example.com/leaderboard",
            "content": "GPT-5 tops the aggregate leaderboard; Claude is second on reasoning and first on coding tasks.",
        },
        {
            "title": "What 'best' means now",
            "url": "https://example.com/best-means",
            "content": "There is no single best model — it depends on the task. For code, Claude and GPT-5 trade places; for cheap local use, open models win.",
        },
    ]
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/search":
            self.send_error(404)
            return
        qs = parse_qs(parsed.query)
        query = (qs.get("q") or [""])[0]
        results = [
            {
                "title": r["title"],
                "url": r["url"],
                "content": f"(for “{query}”) " + r["content"] if query else r["content"],
            }
            for r in CANNED["default"]
        ]
        body = json.dumps({"query": query, "number_of_results": len(results), "results": results}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # keep the console readable
        sys.stderr.write("fake-searx: " + (fmt % args) + "\n")


if __name__ == "__main__":
    print(f"fake SearxNG on http://127.0.0.1:{PORT}/search?format=json&q=…")
    print("Point Jarvis at it with: JARVIS_SEARX_URL=http://127.0.0.1:%d" % PORT)
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
