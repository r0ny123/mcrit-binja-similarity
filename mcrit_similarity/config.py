"""Provider configuration. Parsing is Binary Ninja-free so tests can cover it."""

from __future__ import annotations

from dataclasses import dataclass, replace

from mcrit_similarity.builtin import BUILTIN, is_builtin

DEFAULT_SERVER = BUILTIN
DEFAULT_TIMEOUT = 30
DEFAULT_MINHASH_THRESHOLD = 50
DEFAULT_PICHASH_SIZE = 10
DEFAULT_BAND_MATCHES = 2
DEFAULT_MAX_RESULTS = 5

# Inclusive (minimum, maximum) for each numeric setting, shared by parsing and the settings schema.
NUMBER_RANGES = {
    "timeout": (1, 3600),
    "minhash_threshold": (0, 100),
    "pichash_size": (0, 1000),
    "band_matches_required": (1, 64),
    "max_results": (1, 50),
}

_STRINGS = ("username", "api_token", "family", "version", "builtin_corpus")
_FLAGS = ("include_library", "persist_samples", "apply_corpus_labels", "query_per_node")

GROUP = "mcrit_similarity"
PROVIDER_SETTINGS_ID = "mcrit-similarity"


@dataclass(frozen=True)
class ProviderConfig:
    server: str = DEFAULT_SERVER
    username: str = ""
    api_token: str = ""
    timeout: int = DEFAULT_TIMEOUT
    minhash_threshold: int = DEFAULT_MINHASH_THRESHOLD
    pichash_size: int = DEFAULT_PICHASH_SIZE
    band_matches_required: int = DEFAULT_BAND_MATCHES
    max_results: int = DEFAULT_MAX_RESULTS
    include_library: bool = True
    persist_samples: bool = True
    apply_corpus_labels: bool = False
    query_per_node: bool = False
    family: str = ""
    version: str = ""
    builtin_corpus: str = ""


def _as_int(value: object, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _as_str(value: object, default: str = "") -> str:
    return default if value is None else str(value)


def config_from_values(
    values: dict[str, object], defaults: ProviderConfig | None = None
) -> ProviderConfig:
    base = defaults or ProviderConfig()
    server = _as_str(values.get("server"), base.server).strip() or base.server
    if is_builtin(server):
        server = BUILTIN
    elif not server.endswith("/"):
        server += "/"
    text = {key: _as_str(values.get(key), getattr(base, key)).strip() for key in _STRINGS}
    flags = {key: _as_bool(values.get(key), getattr(base, key)) for key in _FLAGS}
    numbers = {
        key: _as_int(values.get(key), getattr(base, key), *r) for key, r in NUMBER_RANGES.items()
    }
    return replace(base, server=server, **text, **flags, **numbers)
