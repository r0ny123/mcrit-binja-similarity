"""Download a Binary Ninja build for a license serial, as Vector35's download_headless.py does.

    python .github/scripts/fetch_binaryninja.py --platform linux --dev --output "$RUNNER_TEMP"
    python .github/scripts/fetch_binaryninja.py --install /opt   # unzips to /opt/binaryninja

Binary Ninja's download service hands out a fresh, short-lived link for the build that a serial
is licensed for: an Ultimate serial gets the Ultimate build and a headless serial the headless
one. Nothing has to be pasted in or renewed by hand.

The serial comes from, in order: --serial, $BN_SERIAL, a base64 license.dat in $BN_LICENSE_B64,
the license.dat named by --license or $BN_HEADLESS_LICENSE, and Binary Ninja's own license.dat.
Neither the serial nor the download link is printed; in GitHub Actions the serial is masked
before anything else is written. Only the standard library is used, so this runs before
anything is installed.
"""

from __future__ import annotations

import argparse
import base64
import errno
import http.client
import json
import os
import platform as host_platform
import shutil
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

SERVICE = "https://master.binary.ninja/headless-download"
PLATFORMS = ("linux", "linux-arm", "macosx", "win64")
# Anything smaller is an error page, not an installer.
MIN_DOWNLOAD = 8192
# Five tries, 75 seconds apart in all, ride out a dropped connection or a brief outage.
ATTEMPTS = 5
EXPIRY_WARNING_DAYS = 30


class FetchError(Exception):
    pass


class Truncated(ConnectionError):
    """The connection closed before the whole build arrived; worth another try."""


def default_platform(system: str | None = None, machine: str | None = None) -> str:
    system = system or sys.platform
    machine = (machine or host_platform.machine()).lower()
    if system == "darwin":
        return "macosx"
    if system.startswith("win"):
        return "win64"
    return "linux-arm" if machine in ("aarch64", "arm64") else "linux"


def system_license_path() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Binary Ninja" / "license.dat"
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", Path.home())) / "Binary Ninja" / "license.dat"
    return Path.home() / ".binaryninja" / "license.dat"


def license_entry(text: str) -> dict:
    """The first license in a license.dat that is not floating; the service refuses those."""
    try:
        data = json.loads(text)
    except ValueError:
        raise FetchError("the license is not a license.dat (JSON)") from None
    for entry in data if isinstance(data, list) else [data]:
        if isinstance(entry, dict) and entry.get("type") != "Floating" and entry.get("serial"):
            return entry
    raise FetchError("the license has no non-floating serial")


def find_license(args: argparse.Namespace, env: dict[str, str]) -> tuple[str, dict | None]:
    """The serial to download with, and its license entry when one was read."""
    if args.serial:
        return args.serial, None
    if env.get("BN_SERIAL"):
        return env["BN_SERIAL"], None
    if env.get("BN_LICENSE_B64"):
        try:
            text = base64.b64decode(env["BN_LICENSE_B64"], validate=True).decode()
        except ValueError as error:
            raise FetchError("BN_LICENSE_B64 is not a base64 license.dat") from error
        entry = license_entry(text)
        return entry["serial"], entry
    path = Path(args.license or env.get("BN_HEADLESS_LICENSE") or system_license_path())
    if not path.is_file():
        raise FetchError(
            f"no serial: pass --serial, set BN_SERIAL or BN_LICENSE_B64, or add {path}"
        )
    entry = license_entry(path.read_text(encoding="utf-8"))
    return entry["serial"], entry


def expiry_warning(entry: dict | None, now: float | None = None) -> str | None:
    if not entry or not str(entry.get("expiresEpoch", "")).isdigit():
        return None
    days = (int(entry["expiresEpoch"]) - (time.time() if now is None else now)) / 86400
    if days < 0:
        return "the Binary Ninja license has expired"
    if days < EXPIRY_WARNING_DAYS:
        return f"the Binary Ninja license expires in {int(days)} days"
    return None


# Problems on this machine, which another try would not fix.
LOCAL_ERRORS = (FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError)


def _retry[T](action: Callable[[], T], what: str, sleep: Callable[[float], None]) -> T:
    """Retries network errors and server errors; a refusal from the service is final."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return action()
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == ATTEMPTS:
                raise FetchError(f"{what} failed: HTTP {error.code}") from None
        except LOCAL_ERRORS:
            raise
        except http.client.InvalidURL:
            # Its message quotes the signed query.
            raise FetchError(f"{what} failed: the download link is malformed") from None
        # URLError, timeouts, resets, TLS errors and Truncated are OSErrors; IncompleteRead and
        # a bad status line are HTTPExceptions. None of their messages carry the URL.
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                raise
            if attempt == ATTEMPTS:
                reason = getattr(error, "reason", None) or error
                raise FetchError(f"{what} failed: {reason}") from None
        log(f"{what} failed, retrying (attempt {attempt + 1} of {ATTEMPTS})")
        sleep(5 * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


def _open(url: str, timeout: float) -> BinaryIO:
    request = urllib.request.Request(url, headers={"User-Agent": "fetch_binaryninja"})
    return urllib.request.urlopen(request, timeout=timeout)


def download(
    serial: str,
    target: str,
    dev: bool,
    output: Path,
    opener: Callable[[str, float], BinaryIO] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Path:
    opener = opener or _open
    sleep = sleep or time.sleep
    query = urllib.parse.urlencode({"serial": serial, "dev": str(dev).lower(), "platform": target})

    def ask() -> bytes:
        with opener(f"{SERVICE}?{query}", 60) as response:
            return response.read()

    reply = _retry(ask, "asking for a download link", sleep)
    try:
        result = json.loads(reply)
    except ValueError:
        raise FetchError("the download service did not answer with JSON") from None
    if not isinstance(result, dict) or not result.get("ok") or not result.get("url"):
        message = result.get("message") if isinstance(result, dict) else None
        raise FetchError(f"the download service refused: {message or 'no reason given'}")
    link = result["url"]
    if not isinstance(link, str) or not link.startswith("https://"):
        raise FetchError("the download service answered with a link that is not https")
    name = Path(urllib.parse.urlparse(link).path).name or f"binaryninja-{target}"
    path = output / name if output.is_dir() else output
    partial = path.with_name(path.name + ".part")

    def save() -> int:
        with opener(link, 600) as response, partial.open("wb") as file:
            # read() returns short, without an error, when the server closes early.
            shutil.copyfileobj(response, file, 1 << 20)
            headers = getattr(response, "headers", None)
            expected = headers.get("Content-Length") if headers is not None else None
        size = partial.stat().st_size
        if expected is not None and expected.isdigit() and size != int(expected):
            raise Truncated(f"got {size} of {expected} bytes")
        return size

    log(f"downloading {name}")
    size = _retry(save, f"downloading {name}", sleep)
    if size < MIN_DOWNLOAD:
        partial.unlink()
        raise FetchError(f"downloading {name} returned only {size} bytes")
    partial.replace(path)
    log(f"saved {path} ({size // (1 << 20)} MiB)")
    return path


def _inside(directory: Path, path: str) -> bool:
    root = os.path.realpath(directory)
    return os.path.commonpath([root, os.path.realpath(os.path.join(root, path))]) == root


def install(archive: Path, directory: Path) -> Path:
    """Unpacks a Linux zip, which holds one binaryninja folder, into directory.

    zipfile on its own would drop the execute bits and write each symlink (the Qt libraries,
    PySide6's plugins) as a text file, so both are restored here, links last.
    """
    if not zipfile.is_zipfile(archive):
        raise FetchError(f"{archive.name} is not a zip; only Linux builds can be installed")
    links = []
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            if info.filename.startswith("/") or not _inside(directory, info.filename):
                raise FetchError(f"{archive.name} has an unsafe path: {info.filename}")
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                links.append((info.filename, bundle.read(info).decode()))
                continue
            bundle.extract(info, directory)
            if not info.is_dir() and mode & 0o111:
                (directory / info.filename).chmod(stat.S_IMODE(mode))
    for name, target in links:
        link = directory / name.rstrip("/")
        if os.path.isabs(target) or not _inside(
            directory, os.path.join(os.path.dirname(name), target)
        ):
            raise FetchError(f"{archive.name} has a link out of the install: {name}")
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink() or link.is_file():
            link.unlink()
        link.symlink_to(target)
    # Each target was checked alone; one link can still lead through another, so check where
    # every link ends up now that all of them exist.
    for name, _ in links:
        if not _inside(directory, name.rstrip("/")):
            raise FetchError(f"{archive.name} has a link out of the install: {name}")
    root = directory / "binaryninja"
    if not (root / "python" / "binaryninja").is_dir():
        raise FetchError(f"{archive.name} did not unpack to {root} with its Python API")
    return root


def log(message: str) -> None:
    print(message, flush=True)


def main(argv: list[str] | None = None, env: dict[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--serial", help="serial number; prefer $BN_SERIAL, which stays unlisted")
    parser.add_argument("--license", help="path to a license.dat")
    parser.add_argument("--platform", choices=PLATFORMS, default=default_platform())
    parser.add_argument("--dev", action="store_true", help="download the dev channel")
    parser.add_argument("--output", type=Path, default=Path.cwd(), help="file or folder")
    parser.add_argument("--install", type=Path, help="unzip a Linux build into this folder")
    args = parser.parse_args(argv)
    env = dict(os.environ) if env is None else env
    try:
        serial, entry = find_license(args, env)
        if env.get("GITHUB_ACTIONS") == "true":
            print(f"::add-mask::{serial}", flush=True)
        warning = expiry_warning(entry)
        if warning:
            log(f"::warning::{warning}" if env.get("GITHUB_ACTIONS") == "true" else warning)
        path = download(serial, args.platform, args.dev, args.output)
        if args.install:
            args.install.mkdir(parents=True, exist_ok=True)
            log(f"installed {install(path, args.install)}")
    except (FetchError, OSError) as error:
        prefix = "::error::" if env.get("GITHUB_ACTIONS") == "true" else "error: "
        log(f"{prefix}{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
