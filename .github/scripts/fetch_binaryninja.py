"""Download Binary Ninja with the serial in $BN_LICENSE_B64 (a base64 license.dat).

    python .github/scripts/fetch_binaryninja.py --platform linux [--dev] --output bn.zip

Same service as Vector35's download_headless.py: it returns a fresh link to the build the
serial is licensed for. The serial is masked in GitHub Actions; neither it nor the link is
printed.
"""

import argparse
import base64
import http.client
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SERVICE = "https://master.binary.ninja/headless-download"
ATTEMPTS = 5


class FetchError(Exception):
    pass


def _entries(license_b64: str) -> list:
    try:
        entries = json.loads(base64.b64decode(license_b64, validate=True))
    except ValueError:
        raise FetchError("BN_LICENSE_B64 is not a base64 license.dat") from None
    return entries if isinstance(entries, list) else [entries]


def serial(license_b64: str) -> str:
    for entry in _entries(license_b64):
        # The service refuses floating licenses.
        if isinstance(entry, dict) and entry.get("type") != "Floating" and entry.get("serial"):
            return entry["serial"]
    raise FetchError("the license has no non-floating serial")


def mask_license(license_b64: str) -> None:
    """GitHub only redacts the secret's base64 form, so register every decoded field too, before
    anything else prints. Masks last for the rest of the job, which the tests also run in."""
    for entry in _entries(license_b64):
        for key, value in entry.items() if isinstance(entry, dict) else ():
            if not isinstance(value, str) or not value or key in ("product", "type"):
                continue
            # A workflow command is one line, so such a value could not be masked.
            if "\n" in value or "\r" in value:
                raise FetchError(f"license field {key!r} spans lines and cannot be masked")
            print(f"::add-mask::{value}", flush=True)


def _open(url, timeout):
    return urllib.request.urlopen(url, timeout=timeout)


def _retry(action, what, sleep):
    """Retries network and 5xx errors. Error messages never include the URL."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return action()
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == ATTEMPTS:
                raise FetchError(f"{what} failed: HTTP {error.code}") from None
        except http.client.InvalidURL:
            raise FetchError(f"{what} failed: malformed link") from None
        except (OSError, http.client.HTTPException) as error:
            if attempt == ATTEMPTS:
                raise FetchError(f"{what} failed: {getattr(error, 'reason', error)}") from None
        print(f"{what} failed, retrying ({attempt + 1}/{ATTEMPTS})", flush=True)
        sleep(5 * 2 ** (attempt - 1))


def download(key, platform, dev, output: Path, opener=None, sleep=None):
    opener, sleep = opener or _open, sleep or time.sleep
    query = urllib.parse.urlencode({"serial": key, "dev": str(dev).lower(), "platform": platform})

    def ask():
        with opener(f"{SERVICE}?{query}", 60) as response:
            return json.loads(response.read())

    result = _retry(ask, "asking for a download link", sleep)
    link = result.get("url") if result.get("ok") else None
    if not isinstance(link, str) or not link.startswith("https://"):
        raise FetchError(f"the download service refused: {result.get('message', 'no reason')}")
    partial = output.with_name(output.name + ".part")

    def save():
        with opener(link, 600) as response, partial.open("wb") as file:
            shutil.copyfileobj(response, file, 1 << 20)
            expected = response.headers.get("Content-Length")
        # read() returns short, without an error, when the server closes early.
        if expected and partial.stat().st_size != int(expected):
            raise ConnectionError("download ended early")

    _retry(save, "downloading Binary Ninja", sleep)
    partial.replace(output)
    print(f"saved {output} ({output.stat().st_size >> 20} MiB)", flush=True)


def main(argv=None, env=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--platform", default="linux", choices=["linux", "linux-arm", "macosx", "win64"]
    )
    parser.add_argument("--dev", action="store_true", help="dev channel instead of stable")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    actions = env.get("GITHUB_ACTIONS") == "true"
    try:
        key = serial(env.get("BN_LICENSE_B64", ""))
        if actions:
            mask_license(env["BN_LICENSE_B64"])
        download(key, args.platform, args.dev, args.output)
    except (FetchError, OSError) as error:
        print(f"{'::error::' if actions else 'error: '}{error}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
