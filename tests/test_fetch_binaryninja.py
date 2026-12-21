"""The CI script that downloads Binary Ninja for a license serial, without the network."""

import base64
import importlib.util
import io
import json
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


class FakeService:
    """Answers the link request, then serves the build; failures are queued per URL kind."""

    def __init__(self, reply=None, content=b"x" * fetch.MIN_DOWNLOAD, failures=()):
        self.reply = {"ok": True, "url": LINK} if reply is None else reply
        self.content = content
        self.failures = list(failures)
        self.urls = []

    def __call__(self, url, timeout):
        self.urls.append(url)
        if self.failures:
            raise self.failures.pop(0)
        if url.startswith(fetch.SERVICE):
            return io.BytesIO(json.dumps(self.reply).encode())
        return io.BytesIO(self.content)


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
    [{"BN_LICENSE_B64": "not base64!"}, {"BN_LICENSE_B64": _b64([FLOATING])}],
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


def test_download_retries_server_and_network_errors(tmp_path):
    failures = [
        urllib.error.HTTPError(fetch.SERVICE, 502, "Bad Gateway", Message(), None),
        urllib.error.URLError("reset"),
    ]
    service = FakeService(failures=failures)
    sleeps = []
    fetch.download(SERIAL, "linux", False, tmp_path / "bn.zip", service, sleeps.append)
    assert sleeps == [2, 4]
    assert (tmp_path / "bn.zip").exists()


def test_download_does_not_retry_a_refusal(tmp_path):
    forbidden = urllib.error.HTTPError(LINK, 403, "Forbidden", Message(), None)
    service = FakeService(failures=[forbidden])
    with pytest.raises(fetch.FetchError, match="HTTP 403"):
        fetch.download(SERIAL, "linux", False, tmp_path, service, lambda _: None)
    assert len(service.urls) == 1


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
        for name, mode in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            bundle.writestr(info, b"")


def test_install_unpacks_and_keeps_execute_bits(tmp_path):
    archive = tmp_path / "bn.zip"
    _zip(
        archive,
        [("binaryninja/python/binaryninja/__init__.py", 0o644), ("binaryninja/binaryninja", 0o755)],
    )
    root = fetch.install(archive, tmp_path / "opt")
    assert root == tmp_path / "opt" / "binaryninja"
    assert (root / "binaryninja").stat().st_mode & 0o111


@pytest.mark.parametrize("member", ["../evil", "/abs"])
def test_install_refuses_unsafe_paths(tmp_path, member):
    archive = tmp_path / "bn.zip"
    _zip(archive, [(member, 0o644)])
    with pytest.raises(fetch.FetchError, match="unsafe"):
        fetch.install(archive, tmp_path / "opt")


def test_main_masks_the_serial_first_and_never_prints_it_or_the_link(tmp_path, capsys, monkeypatch):
    service = FakeService(reply={"ok": False, "message": "nope"})
    monkeypatch.setattr(fetch, "_open", service)
    env = {"GITHUB_ACTIONS": "true", "BN_LICENSE_B64": _b64([USER])}
    assert fetch.main(["--output", str(tmp_path)], env) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"::add-mask::{SERIAL}"
    assert all(SERIAL not in line and LINK not in line for line in lines[1:])
    assert lines[-1] == "::error::the download service refused: nope"
