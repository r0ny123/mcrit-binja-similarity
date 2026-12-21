"""The CI script that downloads Binary Ninja for a license serial, without the network."""

import base64
import errno
import http.client
import importlib.util
import io
import json
import os
import ssl
import sys
import urllib.error
import zipfile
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
FLOATING = {"type": "Floating", "serial": "floating-serial", "product": "x"}
USER = {"type": "User", "serial": SERIAL, "product": "Binary Ninja Ultimate"}


def _b64(entries):
    return base64.b64encode(json.dumps(entries).encode()).decode()


def _args(**overrides):
    values = {"serial": None, "license": None}
    values.update(overrides)
    return type("Args", (), values)()


class Response(io.BytesIO):
    def __init__(self, content, length=None):
        super().__init__(content)
        self.headers = {"Content-Length": str(len(content) if length is None else length)}


class FakeService:
    """Answers the link request, then serves the build. Failures queue per request kind."""

    def __init__(self, reply=None, content=b"x" * fetch.MIN_DOWNLOAD, link=(), build=()):
        self.reply = {"ok": True, "url": LINK} if reply is None else reply
        self.content = content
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
        if kind == "link":
            return Response(json.dumps(self.reply).encode())
        return Response(self.content)


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("linux", "x86_64", "linux"),
        ("linux", "aarch64", "linux-arm"),
        ("darwin", "arm64", "macosx"),
        ("win32", "AMD64", "win64"),
    ],
)
def test_default_platform_follows_the_host(system, machine, expected):
    assert fetch.default_platform(system, machine) == expected


def test_serial_comes_from_the_first_non_floating_license():
    serial, entry = fetch.find_license(_args(), {"BN_LICENSE_B64": _b64([FLOATING, USER])})
    assert serial == SERIAL
    assert entry == USER


def test_explicit_serial_wins_over_the_environment():
    env = {"BN_SERIAL": "from-env", "BN_LICENSE_B64": _b64([USER])}
    assert fetch.find_license(_args(serial="given"), env) == ("given", None)
    assert fetch.find_license(_args(), env) == ("from-env", None)


def test_license_file_from_the_headless_variable(tmp_path):
    path = tmp_path / "license.dat"
    path.write_text(json.dumps([USER]))
    assert fetch.find_license(_args(), {"BN_HEADLESS_LICENSE": str(path)})[0] == SERIAL


@pytest.mark.parametrize(
    "env",
    [
        {"BN_LICENSE_B64": "not base64!"},
        {"BN_LICENSE_B64": base64.b64encode(b"not json").decode()},
        {"BN_LICENSE_B64": _b64([FLOATING])},
    ],
)
def test_unusable_licenses_are_refused(env):
    with pytest.raises(fetch.FetchError):
        fetch.find_license(_args(), env)


def test_missing_license_file_names_the_options(tmp_path):
    with pytest.raises(fetch.FetchError, match="BN_LICENSE_B64"):
        fetch.find_license(_args(license=str(tmp_path / "none.dat")), {})


@pytest.mark.parametrize(
    ("days", "warning"),
    [(-1, "has expired"), (5, "expires in 4 days"), (90, None)],
)
def test_expiry_warning(days, warning):
    now = 1_000_000_000
    entry = {"expiresEpoch": str(now + days * 86400 - 1)}
    result = fetch.expiry_warning(entry, now)
    assert result is None if warning is None else warning in result


def test_download_saves_the_build_under_its_own_name(tmp_path):
    service = FakeService()
    path = fetch.download(SERIAL, "linux", True, tmp_path, service, lambda _: None)
    assert path == tmp_path / "binaryninja_linux_stable_ultimate.zip"
    assert path.read_bytes() == service.content
    assert "dev=true" in service.urls[0] and "platform=linux" in service.urls[0]
    assert service.urls[1] == LINK
    assert not list(tmp_path.glob("*.part"))


def test_download_retries_the_link_request(tmp_path):
    link = [
        urllib.error.HTTPError(fetch.SERVICE, 502, "Bad Gateway", Message(), None),
        urllib.error.URLError("reset"),
    ]
    service = FakeService(link=link)
    sleeps = []
    fetch.download(SERIAL, "linux", False, tmp_path / "bn.zip", service, sleeps.append)
    assert sleeps == [5, 10]
    assert (tmp_path / "bn.zip").exists()


@pytest.mark.parametrize(
    "failure",
    [
        Response(b"x" * 20_000, length=1_000_000),  # closed early, without an error
        http.client.IncompleteRead(b"partial"),
        ssl.SSLEOFError("EOF occurred in violation of protocol"),
        TimeoutError("timed out"),
    ],
)
def test_download_retries_a_broken_build_download(tmp_path, failure):
    service = FakeService(build=[failure])
    path = fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert path.read_bytes() == service.content
    assert service.urls.count(LINK) == 2
    assert not list(tmp_path.glob("*.part"))


def test_download_gives_up_after_every_attempt(tmp_path):
    service = FakeService(build=[TimeoutError("timed out")] * fetch.ATTEMPTS)
    with pytest.raises(fetch.FetchError, match="timed out"):
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert service.urls.count(LINK) == fetch.ATTEMPTS


def test_a_malformed_link_is_reported_without_its_query(tmp_path):
    service = FakeService(build=[http.client.InvalidURL(f"URL can't contain spaces {LINK}")])
    with pytest.raises(fetch.FetchError, match="malformed") as error:
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert "k=v" not in str(error.value)


def test_a_link_that_is_not_https_is_refused(tmp_path):
    service = FakeService(reply={"ok": True, "url": "ftp://example/bn.zip?k=v"})
    with pytest.raises(fetch.FetchError, match="not https") as error:
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert "k=v" not in str(error.value)


def test_a_full_disk_is_not_retried(tmp_path):
    service = FakeService(build=[OSError(errno.ENOSPC, "No space left on device")])
    with pytest.raises(OSError):
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert service.urls.count(LINK) == 1


def test_download_does_not_retry_a_refusal(tmp_path):
    forbidden = urllib.error.HTTPError(LINK, 403, "Forbidden", Message(), None)
    service = FakeService(build=[forbidden])
    with pytest.raises(fetch.FetchError, match="HTTP 403"):
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert service.urls.count(LINK) == 1


def test_download_reports_the_service_message_without_the_serial(tmp_path):
    service = FakeService(reply={"ok": False, "message": "Invalid serial"})
    with pytest.raises(fetch.FetchError, match="Invalid serial") as error:
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert SERIAL not in str(error.value)


def test_download_refuses_an_error_page(tmp_path):
    service = FakeService(content=b"<html>error</html>")
    with pytest.raises(fetch.FetchError, match="only"):
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert not list(tmp_path.iterdir())


def _zip(path, members):
    with zipfile.ZipFile(path, "w") as bundle:
        for name, mode, *content in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            bundle.writestr(info, content[0] if content else b"")


API = ("binaryninja/python/binaryninja/__init__.py", 0o100644)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no execute bits or symlinks")
def test_install_keeps_execute_bits_and_symlinks(tmp_path):
    archive = tmp_path / "bn.zip"
    _zip(
        archive,
        [
            API,
            ("binaryninja/binaryninja", 0o100755),
            ("binaryninja/libQt6Core.so.6.8.0", 0o100644, b"ELF"),
            ("binaryninja/libQt6Core.so.6", 0o120777, b"libQt6Core.so.6.8.0"),
            ("binaryninja/python3/Qt/plugins", 0o120777, b"../../plugins"),
        ],
    )
    root = fetch.install(archive, tmp_path / "opt")
    assert root == tmp_path / "opt" / "binaryninja"
    assert (root / "binaryninja").stat().st_mode & 0o111
    assert not (root / "python" / "binaryninja" / "__init__.py").stat().st_mode & 0o111
    link = root / "libQt6Core.so.6"
    assert link.is_symlink() and os.readlink(link) == "libQt6Core.so.6.8.0"
    assert link.read_bytes() == b"ELF"
    assert os.readlink(root / "python3" / "Qt" / "plugins") == "../../plugins"
    # Installing again over the same folder replaces the links.
    assert fetch.install(archive, tmp_path / "opt") == root
    assert link.is_symlink()


@pytest.mark.parametrize("member", ["../evil", "/abs", "binaryninja/../../evil"])
def test_install_refuses_unsafe_paths(tmp_path, member):
    archive = tmp_path / "bn.zip"
    _zip(archive, [API, (member, 0o100644)])
    with pytest.raises(fetch.FetchError, match="unsafe"):
        fetch.install(archive, tmp_path / "opt")


@pytest.mark.parametrize(
    "links",
    [
        [("binaryninja/lib.so", b"/etc/passwd")],
        [("binaryninja/lib.so", b"../../../outside")],
        # Each is inside when checked alone; together b leads out through a.
        [("binaryninja/b", b"a/../.."), ("binaryninja/a", b"..")],
    ],
)
def test_install_refuses_links_out_of_the_install(tmp_path, links):
    archive = tmp_path / "bn.zip"
    _zip(archive, [API, *((name, 0o120777, target) for name, target in links)])
    with pytest.raises(fetch.FetchError, match="link out"):
        fetch.install(archive, tmp_path / "opt")


def test_main_masks_the_serial_first_and_never_prints_it_or_the_link(tmp_path, capsys, monkeypatch):
    service = FakeService(build=[TimeoutError("timed out")])
    monkeypatch.setattr(fetch, "_open", service)
    monkeypatch.setattr(fetch.time, "sleep", lambda _: None)
    env = {"GITHUB_ACTIONS": "true", "BN_LICENSE_B64": _b64([USER])}
    assert fetch.main(["--output", str(tmp_path)], env) == 0
    assert LINK in service.urls
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"::add-mask::{SERIAL}"
    assert lines[-1].startswith("saved ")
    assert all(SERIAL not in line and "k=v" not in line for line in lines[1:])


def test_main_reports_a_refusal_as_an_error(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(fetch, "_open", FakeService(reply={"ok": False, "message": "nope"}))
    env = {"GITHUB_ACTIONS": "true", "BN_LICENSE_B64": _b64([USER])}
    assert fetch.main(["--output", str(tmp_path)], env) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "::error::the download service refused: nope"
