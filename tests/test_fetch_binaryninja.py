"""The CI script that downloads Binary Ninja for a license serial, without the network."""

import base64
import http.client
import importlib.util
import io
import json
import ssl
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "fetch_binaryninja", ROOT / ".github" / "scripts" / "fetch_binaryninja.py"
)
assert _spec is not None and _spec.loader is not None
fetch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetch)

SERIAL = "0123456789abcdef0123456789abcdef"
LINK = "https://master.binary.ninja/download-installer/binaryninja_linux_stable_ultimate.zip?k=v"
USER = {"type": "User", "serial": SERIAL}
FLOATING = {"type": "Floating", "serial": "floating"}
BUILD = b"x" * 10_000


def _b64(entries):
    return base64.b64encode(json.dumps(entries).encode()).decode()


class Response(io.BytesIO):
    def __init__(self, content, length=None):
        super().__init__(content)
        self.headers = {"Content-Length": str(len(content) if length is None else length)}


class FakeService:
    """Answers the link request, then serves the build; failures queue per request."""

    def __init__(self, reply=None, link=(), build=()):
        self.reply = {"ok": True, "url": LINK} if reply is None else reply
        self.failures = {"link": list(link), "build": list(build)}
        self.urls = []

    def __call__(self, url, timeout):
        self.urls.append(url)
        kind = "link" if url.startswith(fetch.SERVICE) else "build"
        if self.failures[kind]:
            failure = self.failures[kind].pop(0)
            if isinstance(failure, Response):
                return failure
            raise failure
        return Response(json.dumps(self.reply).encode() if kind == "link" else BUILD)


def _download(tmp_path, service, sleeps=None):
    output = tmp_path / "bn.zip"
    fetch.download(
        SERIAL, "linux", True, output, service, (sleeps if sleeps is not None else []).append
    )
    return output


def test_serial_is_the_first_non_floating_license():
    assert fetch.serial(_b64([FLOATING, USER])) == SERIAL


@pytest.mark.parametrize("value", ["", "not base64!", base64.b64encode(b"{").decode()])
def test_unreadable_licenses_are_refused(value):
    with pytest.raises(fetch.FetchError, match="not a base64 license"):
        fetch.serial(value)


def test_a_floating_license_is_refused():
    with pytest.raises(fetch.FetchError, match="non-floating"):
        fetch.serial(_b64([FLOATING]))


def test_download(tmp_path):
    service = FakeService()
    assert _download(tmp_path, service).read_bytes() == BUILD
    assert "dev=true" in service.urls[0] and "platform=linux" in service.urls[0]
    assert service.urls[1] == LINK
    assert not list(tmp_path.glob("*.part"))


def test_the_link_request_is_retried(tmp_path):
    bad_gateway = urllib.error.HTTPError(fetch.SERVICE, 502, "Bad Gateway", Message(), None)
    sleeps = []
    _download(tmp_path, FakeService(link=[bad_gateway, urllib.error.URLError("reset")]), sleeps)
    assert sleeps == [5, 10]


@pytest.mark.parametrize(
    "failure",
    [
        Response(BUILD[:9000], length=len(BUILD)),  # closed early, without an error
        http.client.IncompleteRead(b"partial"),
        ssl.SSLEOFError("EOF"),
        TimeoutError("timed out"),
    ],
)
def test_a_broken_build_download_is_retried(tmp_path, failure):
    service = FakeService(build=[failure])
    assert _download(tmp_path, service).read_bytes() == BUILD
    assert service.urls.count(LINK) == 2


def test_it_gives_up_after_every_attempt(tmp_path):
    service = FakeService(build=[TimeoutError("timed out")] * fetch.ATTEMPTS)
    with pytest.raises(fetch.FetchError, match="timed out"):
        _download(tmp_path, service)


def test_a_refusal_is_not_retried(tmp_path):
    forbidden = urllib.error.HTTPError(LINK, 403, "Forbidden", Message(), None)
    service = FakeService(build=[forbidden])
    with pytest.raises(fetch.FetchError, match="HTTP 403"):
        _download(tmp_path, service)
    assert service.urls.count(LINK) == 1


@pytest.mark.parametrize(
    ("service", "message"),
    [
        (FakeService(reply={"ok": False, "message": "Invalid serial"}), "Invalid serial"),
        (FakeService(reply={"ok": True, "url": "ftp://x/bn.zip?k=v"}), "refused"),
        (FakeService(build=[http.client.InvalidURL(f"no spaces: {LINK}")]), "malformed"),
    ],
)
def test_errors_never_carry_the_serial_or_the_link(tmp_path, service, message):
    with pytest.raises(fetch.FetchError, match=message) as error:
        _download(tmp_path, service)
    assert SERIAL not in str(error.value) and "k=v" not in str(error.value)


def test_main_masks_the_license_before_printing_anything(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(fetch, "_open", FakeService(build=[TimeoutError("timed out")]))
    monkeypatch.setattr(fetch.time, "sleep", lambda _: None)
    user = {**USER, "product": "Binary Ninja Ultimate", "email": "a@b.c", "count": 1}
    env = {"GITHUB_ACTIONS": "true", "BN_LICENSE_B64": _b64([user])}
    assert fetch.main(["--output", str(tmp_path / "bn.zip")], env) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == [f"::add-mask::{SERIAL}", "::add-mask::a@b.c"]
    assert lines[-1].startswith("saved ")
    assert all(SERIAL not in line and "k=v" not in line for line in lines[1:])


def test_a_license_field_that_cannot_be_masked_stops_the_run(tmp_path, capsys):
    env = {"GITHUB_ACTIONS": "true", "BN_LICENSE_B64": _b64([{**USER, "name": "a\nb"}])}
    assert fetch.main(["--output", str(tmp_path / "bn.zip")], env) == 1
    assert "a\nb" not in capsys.readouterr().out
