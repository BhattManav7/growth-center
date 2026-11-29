"""Vercel entry point (Python runtime, WSGI). Every /api/* request is rewritten here by vercel.json.

All logic lives in server.handle_request, shared with the local server, so behaviour is identical in both places.
Static files (public/) are served by Vercel's CDN, not by this function.
"""
import os
import sys
from http import HTTPStatus
from urllib.parse import parse_qs, urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm  # noqa: E402
import gc_server as server  # noqa: E402

llm.load_env()


def _route(environ):
    """Original request path. Vercel normally preserves it; the rewrite also passes it as ?route= as a fallback."""
    path = environ.get("PATH_INFO", "") or ""
    qs = parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True)
    route = (qs.pop("route", [None]) or [None])[0]
    if (not path.startswith("/api/") or path.rstrip("/").endswith("/api/index") or path.endswith("/api/index.py")) and route:
        path = route if route.startswith("/") else "/" + route
    clean = urlencode([(k, v) for k, vs in qs.items() for v in vs])
    return path + ("?" + clean if clean else "")


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    try:
        n = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        n = 0
    body = environ["wsgi.input"].read(n) if n else b""
    status, ctype, data = server.handle_request(method, _route(environ), body)
    start_response(f"{status} {HTTPStatus(status).phrase}", [("Content-Type", ctype), ("Content-Length", str(len(data))), ("Cache-Control", "no-store")])
    return [data]
