"""Shared helpers for the v4 test modules (not collected by pytest)."""

import json
import urllib.error
import urllib.request


def call(base, method, path, body=None, token=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method)
    if data:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-Friend-Token", token)
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def joined(base, code, name):
    status, body = call(base, "POST", "/f/join", {"invite_code": code, "name": name})
    assert status == 200
    return body["member_token"]
