"""Guards that only matter when Shunkan is reachable by someone else.

All of them are inert on a default localhost run, which is why they need
tests: nothing in normal use would ever notice them regressing.
"""

from __future__ import annotations

import os
import stat

import pytest
from fastapi.testclient import TestClient

from shunkan.server import create_app

TOKEN = "test-token-value"


@pytest.fixture
def guarded():
    """An app built the way `shunkan serve` builds it for a non-loopback bind.

    "testserver" is in the allow-list because TestClient hardcodes it as the
    Host on websocket handshakes regardless of base_url. Host refusal gets its
    own test rather than being tangled into every other one.
    """
    app = create_app(access_token=TOKEN,
                     allowed_hosts=("myhost", "127.0.0.1", "testserver"))
    with TestClient(app, base_url="http://myhost") as c:
        yield c


@pytest.fixture
def plain():
    with TestClient(create_app()) as c:
        yield c


def test_default_app_is_wide_open_on_purpose(plain):
    """A localhost run must not need a token. If this starts failing, the
    guards stopped being opt-in and every normal user just got locked out."""
    assert plain.get("/api/status").status_code == 200


def test_api_requires_the_token_when_one_is_set(guarded):
    assert guarded.get("/api/status").status_code == 401
    assert guarded.get("/api/status", headers={"X-Shunkan-Token": TOKEN}).status_code == 200
    assert guarded.get(f"/api/status?t={TOKEN}").status_code == 200


def test_a_wrong_token_is_refused(guarded):
    assert guarded.get("/api/status", headers={"X-Shunkan-Token": "nope"}).status_code == 401


def test_compare_survives_non_ascii():
    """hmac.compare_digest raises UnicodeEncodeError on a non-ASCII str, which
    would turn a junk token into an unhandled 500 instead of a clean refusal.
    Tested directly because httpx will not put a non-ASCII byte in a header."""
    from shunkan.server.api import _same_secret

    assert _same_secret("ü", TOKEN) is False
    assert _same_secret(TOKEN, TOKEN) is True


def test_unknown_host_is_refused():
    """Rebinding defence: a page that has DNS-rebound to this port is
    same-origin, so only the Host allow-list stops it."""
    app = create_app(access_token=TOKEN, allowed_hosts=("myhost",))
    with TestClient(app, base_url="http://myhost") as c:
        assert c.get("/api/status", headers={"Host": "evil.example",
                                             "X-Shunkan-Token": TOKEN}).status_code == 403


def test_cross_origin_writes_are_refused(guarded):
    """A DNS-rebound page is same-origin, so CORS never fires and these
    bodyless POSTs are CORS-simple. The Origin check is the only thing here."""
    r = guarded.post("/api/portfolio/margin",
                     headers={"X-Shunkan-Token": TOKEN, "Origin": "http://evil.example"})
    assert r.status_code == 403


def test_the_tick_socket_is_gated_too(guarded):
    """Starlette's HTTP middleware never sees a websocket scope, so the route
    guards itself. This socket carries the licensed exchange tape, so an
    ungated one is a redistribution problem and not only a security one."""
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with guarded.websocket_connect("/ws/ticks"):
            pass
    with guarded.websocket_connect(f"/ws/ticks?t={TOKEN}") as ws:
        assert ws is not None


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")
def test_credentials_are_written_owner_only(tmp_path, monkeypatch):
    import shunkan.data.brokers as brokers

    target = tmp_path / "credentials.json"
    monkeypatch.setattr(brokers, "CREDENTIALS_FILE", target)
    monkeypatch.setattr(brokers, "ensure_dirs", lambda: None, raising=False)
    brokers.save_credentials("zerodha", api_key="k", api_secret="s")

    assert target.exists()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))  # no half-written file left behind


def test_no_broker_response_body_is_formatted_into_an_error():
    """Those bodies are the session payload on a 200, carrying public_token
    and refresh_token, and the error reaches a browser toast."""
    import pathlib
    src = pathlib.Path(brokers_path()).read_text()
    assert "resp.text[:200]" not in src


def brokers_path():
    import shunkan.data.brokers as brokers
    return brokers.__file__


# -- in-app broker setup ------------------------------------------------------


def test_setup_never_returns_the_secret(tmp_path, monkeypatch):
    """The whole point of this endpoint is that the secret goes in and nothing
    comes back out. A response that echoed it would put it in browser history,
    devtools and any proxy in between."""
    import shunkan.data.brokers as brokers

    monkeypatch.setattr(brokers, "CREDENTIALS_FILE", tmp_path / "credentials.json")
    monkeypatch.setattr(brokers, "ensure_dirs", lambda: None, raising=False)
    with TestClient(create_app()) as c:
        r = c.post("/api/broker/setup",
                   json={"api_key": "abc123key", "api_secret": "supersecretvalue"})
        assert r.status_code in (200, 400)   # 400 only if the app is offline
        body = r.text
        assert "supersecretvalue" not in body
        assert "abc123key" not in body


def test_setup_rejects_a_mangled_paste(monkeypatch, tmp_path):
    """A truncated paste or a stray space is the common way this goes wrong,
    and it fails later and more confusingly at the token exchange."""
    import shunkan.data.brokers as brokers
    import shunkan.server.api as api_mod

    monkeypatch.setattr(brokers, "CREDENTIALS_FILE", tmp_path / "credentials.json")
    monkeypatch.setattr(api_mod, "is_offline", lambda: False)
    with TestClient(create_app()) as c:
        for bad in ({"api_key": "", "api_secret": "x" * 20},
                    {"api_key": "abc123key", "api_secret": ""},
                    {"api_key": "abc 123", "api_secret": "x" * 20},
                    {"api_key": "ab", "api_secret": "x" * 20}):
            assert c.post("/api/broker/setup", json=bad).status_code == 400, bad
        # and a well-formed pair is accepted
        assert c.post("/api/broker/setup",
                      json={"api_key": "abc123key",
                            "api_secret": "x" * 24}).status_code == 200


def test_setup_is_behind_the_token_gate(guarded):
    """It writes a credential, so it must not be reachable unauthenticated
    when the server is exposed."""
    r = guarded.post("/api/broker/setup",
                     json={"api_key": "abc123key", "api_secret": "x" * 20})
    assert r.status_code == 401


def test_oauth_catcher_binds_loopback_on_a_normal_host(monkeypatch):
    """It accepts a request_token off the wire, so on a host it must not be
    reachable from the LAN even for the seconds it lives."""
    import pathlib

    import shunkan.data.brokers as brokers

    monkeypatch.setattr(pathlib.Path, "exists", lambda self: False)
    monkeypatch.setattr(pathlib.Path, "read_text",
                        lambda self, *a, **k: (_ for _ in ()).throw(OSError()))
    assert brokers._catcher_bind() == "127.0.0.1"


def test_oauth_catcher_binds_all_interfaces_in_a_container(monkeypatch, tmp_path):
    """Docker forwards a published port to eth0, never to the container's
    loopback. A catcher on 127.0.0.1 inside a container is unreachable, and
    Kite's redirect dies with a dropped connection after a successful login."""
    import pathlib

    import shunkan.data.brokers as brokers

    real_exists = pathlib.Path.exists

    def fake_exists(self):
        return True if str(self) == "/.dockerenv" else real_exists(self)

    monkeypatch.setattr(pathlib.Path, "exists", fake_exists)
    assert brokers._catcher_bind() == "0.0.0.0"


# -- the OAuth callback page --------------------------------------------------


def test_callback_never_redirects_off_loopback():
    """That page is reached with a request_token in its own URL. An
    unvalidated redirect would hand the token to whatever host was asked for."""
    from shunkan.data.brokers import _safe_return_to

    fallback = "http://127.0.0.1:8720/"
    for hostile in ("https://evil.example/steal",
                    "http://127.0.0.1.evil.example/",
                    "javascript:alert(1)",
                    "//evil.example",
                    "",
                    None):
        assert _safe_return_to(hostile) == fallback, hostile

    # loopback in any spelling, on any port, is honoured
    assert _safe_return_to("http://localhost:9999/x") == "http://localhost:9999/"
    assert _safe_return_to("http://127.0.0.1:8731/") == "http://127.0.0.1:8731/"


def test_callback_page_returns_you_to_the_terminal():
    from shunkan.data.brokers import _callback_page

    page = _callback_page(True, "http://127.0.0.1:8731/").decode()
    assert "http://127.0.0.1:8731/" in page
    assert "http-equiv=\"refresh\"" in page      # works even without script
    assert "window.close()" in page              # closes only if it is a popup
    assert "location.replace" in page            # otherwise navigates back


def test_callback_page_says_so_when_the_login_failed():
    from shunkan.data.brokers import _callback_page

    page = _callback_page(False).decode()
    assert "No request_token" in page
    assert "location.replace" not in page   # do not bounce away from an error
