import threading
import time
import urllib.request

import pytest

from my_maps import config, server, synthetic

NOW = time.time()


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "mymaps.db")
    monkeypatch.setattr(config, "PIN_STORE", tmp_path / "pins.db")
    monkeypatch.setattr(config, "FOG_PATH", tmp_path / "fog.png")
    return tmp_path


@pytest.fixture()
def pin_store(home):
    path = synthetic.make_pin_store(home / "pins.db", now=NOW)
    return path


@pytest.fixture()
def seeded(home):
    synthetic.ensure_demo_data(home, now=NOW)
    return home


@pytest.fixture()
def live(seeded):
    httpd = server.make_server("127.0.0.1", 0, data_dir=seeded)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield base, seeded
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.con.close()


def get(url: str, method: str = "GET", data: bytes | None = None, headers: dict | None = None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req) as resp:
        return resp.status, resp.headers, resp.read()
