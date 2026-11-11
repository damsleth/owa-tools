from types import SimpleNamespace

import pytest

from owa_core.errors import AuthExpiredError, UsageError
from owa_swodp import session


class FakeProcess:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout):
        return 0


class FakeCdp:
    def __init__(self, port, url):
        self.closed = False

    def call(self, method, params=None, **kwargs):
        if method == "Runtime.evaluate":
            return {"result": {"value": {"user": "user@example.invalid", "token": "fake-gck"}}}
        if method == "Network.getCookies":
            return {"cookies": [{"name": "fake", "value": "cookie"}]}
        return {}

    def close(self):
        self.closed = True


def test_profile_dirs_are_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OWA_SWODP_CONFIG_DIR", str(tmp_path))
    assert session.profile_dir("prod") == tmp_path / "edge-profile"
    assert session.profile_dir("uat") == tmp_path / "edge-profile-uat"
    with pytest.raises(UsageError):
        session.profile_dir("dev")


def test_capture_returns_in_memory_credentials_and_terminates(tmp_path, monkeypatch):
    process = FakeProcess()
    monkeypatch.setenv("OWA_SWODP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(session, "find_free_port", lambda: 1234)
    monkeypatch.setattr(session, "launch_edge", lambda *a, **k: process)
    monkeypatch.setattr(
        session, "find_tab", lambda *a, **k: {"webSocketDebuggerUrl": "ws://localhost/devtools/page/1"}
    )
    monkeypatch.setattr(session, "CdpSession", FakeCdp)
    captured = session.capture("prod")
    assert captured.user == "user@example.invalid"
    assert captured.cookie_header == "fake=cookie"
    assert process.terminated is True
    assert tmp_path.stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "edge-profile").stat().st_mode & 0o777 == 0o700


def test_capture_times_out_without_identity(tmp_path, monkeypatch):
    class GuestCdp(FakeCdp):
        def call(self, method, params=None, **kwargs):
            if method == "Runtime.evaluate":
                return {"result": {"value": {"user": "guest", "token": None}}}
            return super().call(method, params, **kwargs)

    monkeypatch.setenv("OWA_SWODP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(session, "find_free_port", lambda: 1234)
    monkeypatch.setattr(session, "launch_edge", lambda *a, **k: FakeProcess())
    monkeypatch.setattr(
        session, "find_tab", lambda *a, **k: {"webSocketDebuggerUrl": "ws://localhost/devtools/page/1"}
    )
    monkeypatch.setattr(session, "CdpSession", GuestCdp)
    with pytest.raises(AuthExpiredError, match="not authenticated"):
        session.capture("prod", timeout=0)


def test_find_edge_and_launch_arguments(tmp_path, monkeypatch):
    monkeypatch.delenv("OWA_EDGE_PATH", raising=False)
    monkeypatch.setattr(session.os.path, "isfile", lambda path: True)
    monkeypatch.setattr(session.os, "access", lambda *a: True)
    # Edge Dev wins, as in owa-piggy, whose sidecar prod shares.
    assert session.find_edge().endswith("Microsoft Edge Dev")
    monkeypatch.setenv("OWA_EDGE_PATH", "/opt/edge")
    assert session.find_edge() == "/opt/edge"
    monkeypatch.delenv("OWA_EDGE_PATH")

    seen = {}
    monkeypatch.setattr(
        session.subprocess,
        "Popen",
        lambda args, **kwargs: seen.update(args=args, kwargs=kwargs) or SimpleNamespace(),
    )
    session.launch_edge(tmp_path, 9222, headless=True, url="https://example.invalid")
    assert "--headless=new" in seen["args"]
    assert "--remote-debugging-address=127.0.0.1" in seen["args"]


def test_launch_visible_and_missing_edge(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "find_edge", lambda: None)
    with pytest.raises(UsageError, match="not found"):
        session.launch_edge(tmp_path, 1, headless=False, url="https://example.invalid")
    monkeypatch.setattr(session, "find_edge", lambda: "/fake/edge")
    seen = {}
    monkeypatch.setattr(
        session.subprocess,
        "Popen",
        lambda args, **kwargs: seen.update(args=args) or SimpleNamespace(),
    )
    session.launch_edge(tmp_path, 1, headless=False, url="https://example.invalid")
    assert "--window-position=100,100" in seen["args"]


def test_terminate_kills_after_timeout():
    class SlowProcess(FakeProcess):
        def wait(self, timeout):
            raise session.subprocess.TimeoutExpired("edge", timeout)

        def kill(self):
            self.killed = True

    process = SlowProcess()
    session._terminate(process)
    assert process.killed is True


def test_capture_rejects_empty_cookies(tmp_path, monkeypatch):
    class NoCookies(FakeCdp):
        def call(self, method, params=None, **kwargs):
            if method == "Network.getCookies":
                return {"cookies": []}
            return super().call(method, params, **kwargs)

    monkeypatch.setenv("OWA_SWODP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(session, "find_free_port", lambda: 1234)
    monkeypatch.setattr(session, "launch_edge", lambda *a, **k: FakeProcess())
    monkeypatch.setattr(
        session, "find_tab", lambda *a, **k: {"webSocketDebuggerUrl": "ws://localhost/devtools/page/1"}
    )
    monkeypatch.setattr(session, "CdpSession", NoCookies)
    with pytest.raises(AuthExpiredError, match="no session cookies"):
        session.capture("prod")


def test_prod_uses_the_broker_sidecar_that_declares_swodp(tmp_path, monkeypatch):
    from owa_core.auth import BrokerProfile

    monkeypatch.delenv("OWA_SWODP_CONFIG_DIR", raising=False)
    sidecar = tmp_path / "swon" / "edge-profile"
    rows = [
        BrokerProfile("nc", False, True, True),
        BrokerProfile("swon", True, True, True, services=("owa", "swodp"), edge_dir=str(sidecar)),
    ]
    monkeypatch.setattr(session, "get_profiles", lambda **kw: rows)
    assert session.profile_dir("prod") == sidecar
    # UAT never shares: it is a separate instance with its own sign-in.
    assert session.profile_dir("uat").name == "edge-profile-uat"
    monkeypatch.setattr(session, "get_profiles", lambda **kw: rows[:1])
    assert session.profile_dir("prod").name == "edge-profile"


def test_sidecar_lock_is_the_brokers_flock(tmp_path):
    import fcntl
    import os

    with session.sidecar_lock(tmp_path):
        fd = os.open(tmp_path / ".owa-lock", os.O_RDWR)
        try:
            with pytest.raises(OSError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)


def test_pin_session_cookies_gives_only_session_cookies_an_expiry():
    """setup's sign-in lives in session cookies (JSESSIONID, ESTSAUTH) that
    Edge Dev drops at the next launch unless they carry an expiry."""

    class Cdp:
        def __init__(self):
            self.set = []

        def call(self, method, params=None):
            if method == "Network.getAllCookies":
                return {"cookies": [
                    {"name": "JSESSIONID", "value": "x", "domain": "swodp.example.com", "path": "/", "session": True},
                    {"name": "ESTSAUTH", "value": "y", "domain": ".login.example.com", "path": "/", "session": True},
                    {"name": "kept", "value": "z", "domain": "a.example.com", "path": "/", "session": False},
                ]}
            self.set.append(params)
            return {"success": True}

    cdp = Cdp()
    session.pin_session_cookies(cdp)
    assert [c["name"] for c in cdp.set] == ["JSESSIONID", "ESTSAUTH"]
    assert cdp.set[0]["url"] == "https://swodp.example.com/" and "domain" not in cdp.set[0]
    assert cdp.set[1]["domain"] == ".login.example.com"
    assert all(c["expires"] > 0 for c in cdp.set)
