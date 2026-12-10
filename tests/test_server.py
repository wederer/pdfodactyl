import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from pdfodactyl.server import make_handler
from pdfodactyl.session import Session


@pytest.fixture
def server(home, quote, tmp_path):
    session = Session([quote], tmp_path / "out")
    ref = []
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(session, ref))
    except PermissionError:
        pytest.skip("this environment does not allow opening a local port")
    ref.append(httpd)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", session
    httpd.shutdown()
    httpd.server_close()


def _open(req):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=30)


def test_page_state_and_apply(server):
    base, session = server
    state = json.load(_open(f"{base}/api/state"))
    doc = state["docs"][0]
    assert doc["candidates"] and doc["pages"][0]["w"] == 595
    png = _open(f"{base}/api/page?doc=0&page=0").read()
    assert png[:4] == b"\x89PNG"
    body = json.dumps({"doc": 0, "enabled": {}, "manual": [], "remember": {"enabled": False}}).encode()
    req = urllib.request.Request(f"{base}/api/apply", body, {"Content-Type": "application/json", "X-Pdfodactyl": "1"})
    result = json.load(_open(req))
    assert result["doc"]["report"]["ok"]
    assert session.docs[0].out.exists()


def test_post_without_custom_header_is_refused(server):
    base, _ = server
    req = urllib.request.Request(f"{base}/api/quit", b"{}", {"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as err:
        _open(req)
    assert err.value.code == 403


def test_lifetime_stops_after_tab_closes_or_long_idle():
    from pdfodactyl.server import Lifetime

    now = [0.0]
    life = Lifetime(clock=lambda: now[0])
    now[0] = 10_000
    assert not life.should_stop()  # nobody opened the page yet: keep waiting
    life.touch(page=True)
    life.closed()
    now[0] += 2
    life.touch()  # a reload came back in time
    now[0] += 10
    assert not life.should_stop()
    life.closed()
    now[0] += Lifetime.GRACE
    assert life.should_stop()

    life = Lifetime(clock=lambda: now[0])
    life.touch(page=True)
    now[0] += Lifetime.IDLE
    assert life.should_stop()
