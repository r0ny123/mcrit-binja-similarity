"""HTTP client for the MCRIT REST subset used by Binary Similarity.

Routes match core ``mcrit.client.McritClient``. Each thread reuses one ``requests.Session``, so
connections (and TLS handshakes) are pooled without ever sharing a Session between overlapping
provider visits.
"""

from __future__ import annotations

import random
import re
import threading
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from mcrit_similarity.errors import McritAuthError, McritHttpError, McritUnavailableError

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
# MCRIT looks up each id separately, so keep single requests bounded.
_FUNCTION_BATCH = 500
# A reverse proxy in front of mcritweb answers these while the server restarts or is saturated.
_RETRY_STATUS = frozenset({502, 503, 504})
_RETRY_ATTEMPTS = 3
_RETRY_BASE_DELAY = 0.5
_RETRY_MAX_DELAY = 4.0

_SETTINGS = "Settings > MCRIT Binary Similarity"
URL_HINT = "mcritweb's API URL ends in /api/; a direct MCRIT server's does not."

_LOCAL = threading.local()


def _send(method: str, url: str, **kwargs: Any) -> requests.Response:
    """Perform one HTTP request through the calling thread's Session."""
    session = getattr(_LOCAL, "session", None)
    if session is None:
        session = _LOCAL.session = requests.Session()
    # Authentication is by header only; a cookie set for one server or token must not follow the next.
    session.cookies.clear()
    return session.request(method, url, **kwargs)


def _retry_delay(attempt: int) -> float:
    """Exponential backoff with full jitter, so overlapping visits do not retry in lockstep."""
    return random.uniform(0, min(_RETRY_MAX_DELAY, _RETRY_BASE_DELAY * 2 ** (attempt - 1)))


def is_loopback(url: str) -> bool:
    return urlparse(url).hostname in _LOOPBACK_HOSTS


class McritClient:
    def __init__(
        self,
        mcrit_server: str,
        apitoken: str | None = None,
        username: str | None = None,
        timeout: float | None = 30,
    ) -> None:
        url = (mcrit_server or "").strip()
        if not url:
            raise McritUnavailableError("MCRIT server URL is empty")
        self.mcrit_server = url if url.endswith("/") else url + "/"
        try:
            parsed = urlparse(self.mcrit_server)
            valid = parsed.scheme in ("http", "https") and bool(parsed.hostname)
        except ValueError:
            valid = False
        if not valid:
            raise McritUnavailableError(
                f"MCRIT server URL must start with http:// or https://, got {mcrit_server!r}"
            )
        if parsed.username or parsed.password:
            raise McritAuthError(
                "Do not put credentials in the server URL; use the Username and API token settings."
            )
        if apitoken and parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS:
            raise McritAuthError(
                f"Cannot transmit API token over unencrypted HTTP to non-loopback host '{parsed.hostname}'. "
                "Use HTTPS to protect credentials."
            )
        self.timeout = timeout if timeout and timeout > 0 else None
        self.headers: dict[str, str] = {}
        if apitoken:
            self.headers["apitoken"] = apitoken
        if username:
            self.headers["username"] = username

    def _url(self, path: str) -> str:
        return urljoin(self.mcrit_server, path.lstrip("/"))

    def _request(self, method: str, path: str, retry: bool = False, **kwargs: Any) -> Any:
        """Perform one request.

        ``retry`` is for reads only: a retried write could duplicate work, and an attempt
        re-sends ``kwargs`` verbatim, so a body must be replayable. A timeout is never retried:
        the caller already waited the configured time and has no say between attempts.
        """
        kwargs.setdefault("headers", self.headers)
        kwargs.setdefault("timeout", self.timeout)
        kwargs.setdefault("allow_redirects", False)
        attempts = _RETRY_ATTEMPTS if retry else 1
        for attempt in range(1, attempts + 1):
            last = attempt == attempts
            try:
                response = _send(method, self._url(path), **kwargs)
            except requests.ConnectionError as exc:
                # ConnectTimeout is both, and belongs with the timeouts.
                if last or isinstance(exc, requests.Timeout):
                    raise self._unavailable(exc) from exc
                time.sleep(_retry_delay(attempt))
                continue
            except requests.RequestException as exc:
                raise self._unavailable(exc) from exc
            if not last and response.status_code in _RETRY_STATUS:
                time.sleep(_retry_delay(attempt))
                continue
            return self._handle_response(response)
        # Unreachable: the last attempt always returns or raises. Here for the type checker.
        raise McritUnavailableError("MCRIT request failed: retries exhausted")

    def _unavailable(self, exc: requests.RequestException) -> McritUnavailableError:
        """Say what to change for a request that got no HTTP answer; the cause stays chained."""
        where = f"Cannot reach MCRIT at {self.mcrit_server}"
        if isinstance(exc, requests.Timeout):
            limit = f" within {self.timeout:g} s" if self.timeout else ""
            return McritUnavailableError(
                f"{where}: no answer{limit}. Check the server URL, or if the server is just "
                f"slow, raise Request timeout in {_SETTINGS}."
            )
        if isinstance(exc, requests.exceptions.SSLError):
            return McritUnavailableError(
                f"{where}: TLS failed. Check the http/https scheme and the server's certificate."
            )
        if isinstance(exc, requests.exceptions.ProxyError):
            return McritUnavailableError(
                f"{where}: the HTTP(S) proxy failed. Check the proxy settings."
            )
        if isinstance(exc, requests.ConnectionError):
            errno = re.search(r"\[Errno -?\d+\] ([^\"')]+)", str(exc))
            cause = f" ({errno.group(1).strip()})" if errno else ""
            return McritUnavailableError(
                f"{where}{cause}. Check the server URL and that the server is running."
            )
        return McritUnavailableError(f"MCRIT request to {self.mcrit_server} failed: {exc}")

    def _handle_response(self, response: requests.Response) -> Any:
        status = response.status_code
        if status in (401, 403):
            raise McritAuthError(
                f"MCRIT at {self.mcrit_server} rejected the request (HTTP {status}); check API "
                f"token and Username in {_SETTINGS}. Uploading samples through mcritweb "
                "requires a contributor or admin token."
            )
        if status in (301, 302, 303, 307, 308):
            raise McritHttpError(
                f"MCRIT at {self.mcrit_server} redirected the request (HTTP {status}) to "
                f"{response.headers.get('Location') or '?'}; check the server URL. {URL_HINT}"
            )
        if status in (404, 410):
            return None
        if status == 400:
            detail = "Bad Request"
            try:
                body = response.json()
                if isinstance(body, dict):
                    detail = body.get("message") or body.get("error") or str(body)
            except Exception:
                detail = getattr(response, "text", None) or detail
            raise McritHttpError(f"MCRIT rejected request (HTTP 400): {str(detail)[:500]}")
        if status >= 500:
            raise McritHttpError(f"MCRIT server error HTTP {status}")
        if status not in (200, 202):
            raise McritHttpError(f"Unexpected MCRIT status HTTP {status}")

        try:
            payload = response.json()
        except ValueError as exc:
            raise McritHttpError(
                f"{self.mcrit_server} did not answer with JSON, so it is not an MCRIT API URL. "
                f"{URL_HINT}"
            ) from exc
        if not isinstance(payload, dict):
            return payload
        if payload.get("status") == "failed":
            data = payload.get("data")
            detail = payload.get("message") or (
                data.get("message") if isinstance(data, dict) else None
            )
            raise McritHttpError(f"MCRIT reported a failure: {detail or 'no details'}")
        # 202 job envelopes sometimes omit status=successful
        return (
            payload.get("data")
            if payload.get("status") == "successful" or "data" in payload
            else payload
        )

    def get_version(self) -> str | None:
        data = self._request("GET", "version", retry=True)
        if isinstance(data, dict):
            version = data.get("version")
            return str(version) if version is not None else None
        return None

    def get_sample_by_sha256(self, sample_sha256: str) -> dict[str, Any] | None:
        data = self._request("GET", f"samples/sha256/{sample_sha256}", retry=True)
        return data if isinstance(data, dict) else None

    def add_report(self, smda_report: Any) -> dict[str, Any]:
        payload = smda_report.toDict() if hasattr(smda_report, "toDict") else smda_report
        data = self._request("POST", "samples", json=payload)
        if data is None:
            raise McritHttpError(f"{self.mcrit_server} has no MCRIT samples route. {URL_HINT}")
        if not isinstance(data, dict) or "sample_info" not in data:
            raise McritHttpError("MCRIT addReport did not return sample_info")
        return data

    def get_job_data(self, job_id: str) -> dict[str, Any] | None:
        data = self._request("GET", f"jobs/{job_id}", retry=True)
        return data if isinstance(data, dict) else None

    def get_result(self, result_id: str) -> Any:
        return self._request("GET", f"results/{result_id}", retry=True)

    def get_result_for_job(self, job_id: str) -> Any:
        return self._request("GET", f"jobs/{job_id}/result", retry=True)

    def get_jobs(self, method: str, sample_id: int) -> list[dict[str, Any]]:
        """Every job of ``method`` whose first argument is ``sample_id``."""
        data = self._request(
            "GET", "jobs", retry=True, params={"method": method, "sample_ids": str(sample_id)}
        )
        return [job for job in data if isinstance(job, dict)] if isinstance(data, list) else []

    def export_corpus(self) -> dict[str, Any]:
        data = self._request("GET", "export", params={"compress": "true"})
        if not isinstance(data, dict):
            raise McritHttpError("MCRIT export returned no data")
        return data

    def import_corpus(self, body: bytes) -> dict[str, Any]:
        data = self._request("POST", "import", data=body)
        # MCRIT answers null when the export's shingler or MinHash configuration differs.
        if not isinstance(data, dict):
            raise McritHttpError(
                "MCRIT refused the import: the export comes from an incompatible MCRIT configuration"
            )
        return data

    def get_functions_by_ids(self, function_ids: list[int]) -> dict[int, dict[str, Any]]:
        """Function entries without xcfg. The body is comma-separated ids, as MCRIT expects."""
        mapped: dict[int, dict[str, Any]] = {}
        for start in range(0, len(function_ids), _FUNCTION_BATCH):
            chunk = function_ids[start : start + _FUNCTION_BATCH]
            body = ",".join(str(int(function_id)) for function_id in chunk)
            data = self._request("POST", "functions", retry=True, data=body)
            if not isinstance(data, dict):
                continue
            for key, value in data.items():
                try:
                    mapped[int(key)] = value
                except (TypeError, ValueError):
                    continue
        return mapped

    def request_matches_for_sample_vs(
        self,
        sample_id: int,
        other_sample_id: int,
        minhash_threshold: int | None = None,
        pichash_size: int | None = None,
        band_matches_required: int | None = None,
        force_recalculation: bool = False,
    ) -> Any:
        return self._request(
            "GET",
            f"matches/sample/{sample_id}/{other_sample_id}",
            params=_matching_params(
                minhash_threshold, pichash_size, band_matches_required, force_recalculation
            ),
        )

    def request_matches_for_sample(
        self,
        sample_id: int,
        minhash_threshold: int | None = None,
        pichash_size: int | None = None,
        band_matches_required: int | None = None,
        force_recalculation: bool = False,
    ) -> Any:
        """MatcherSample: one sample against the whole corpus, same result format as MatcherVs."""
        return self._request(
            "GET",
            f"matches/sample/{sample_id}",
            params=_matching_params(
                minhash_threshold, pichash_size, band_matches_required, force_recalculation
            ),
        )


def _matching_params(
    minhash_threshold: int | None,
    pichash_size: int | None,
    band_matches_required: int | None,
    force_recalculation: bool,
) -> dict[str, Any]:
    params = {
        "minhash_score": minhash_threshold,
        "pichash_size": pichash_size,
        "band_matches_required": band_matches_required,
        "force_recalculation": True if force_recalculation else None,
    }
    return {key: value for key, value in params.items() if value is not None}
