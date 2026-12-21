"""Real-world accuracy against mcrit.malpedia.io (opt-in: MALPEDIA_API and MCRIT_API_KEY).

Two builds of one family come from Malpedia at run time and never touch the repository. The
plugin analyses them in Binary Ninja and matches them on the built-in server; mcrit.malpedia.io's
own MatcherVs of the same two samples is the reference its best matches must agree with.
"""

from __future__ import annotations

import base64
import gc
import hashlib
import importlib.util
import os
import tempfile
import time
from pathlib import Path

import binaryninja as bn
import pytest
import requests

from mcrit_similarity.errors import McritError
from mcrit_similarity.mcrit.client import McritClient
from mcrit_similarity.mcrit.parse import parse_vs_result, target_functions
from mcrit_similarity.mcrit.samples import match_sample_vs
from tests.conftest import analysed_views
from tests.test_end_to_end import _make_provider, _results, _run_edges

MALPEDIA = "https://malpedia.caad.fkie.fraunhofer.de/api/"
MCRIT = "https://mcrit.malpedia.io/api/"
# A public server can be busy; waiting longer than this is an outage, not a regression.
REFERENCE_TIMEOUT = 300
# (family, older, newer, minimum agreement): unpacked builds years apart. Measured 97 of 101
# and 91 of 110; the server's reports come from an older SMDA, so a few functions differ.
PAIRS = [
    (
        "win.wannacryptor",  # 32-bit, 2016-08-30 and 2017-03-19
        "940a89a5968c18729c8dd7224a256bd32082e235217fb08f180a282d92d0c363",
        "ca29de1dc8817868c93e54b09f557fe14e40083c0955294df5bd91f52ba469c8",
        0.92,
    ),
    (
        "win.qakbot",  # 64-bit, 2021-10-01 and 2023-12-17
        "8d531c722ce200671b48b2b3efe26bf982900979414780f6d4dc52ea7e40d266",
        "84b4b254dabb32aaaf01db7f1660793f830ec9a479b89233413542739ab14b12",
        0.78,
    ),
]

pytestmark = [
    pytest.mark.binaryninja,
    pytest.mark.e2e,
    pytest.mark.skipif(
        "ultimate" not in (bn.core_product() or "").lower(),
        reason="Binary Similarity needs Binary Ninja Ultimate",
    ),
    pytest.mark.skipif(
        not (os.environ.get("MALPEDIA_API") and os.environ.get("MCRIT_API_KEY")),
        reason="set MALPEDIA_API and MCRIT_API_KEY to check against mcrit.malpedia.io",
    ),
]


def _download(sha256: str, folder: Path) -> str:
    response = requests.get(
        f"{MALPEDIA}get/sample/{sha256}/raw",
        headers={"Authorization": f"apitoken {os.environ['MALPEDIA_API']}"},
        timeout=120,
    )
    response.raise_for_status()
    # The answer holds every file Malpedia keeps for the sample, such as a dump beside it.
    for encoded in response.json().values():
        data = base64.b64decode(encoded)
        if hashlib.sha256(data).hexdigest() == sha256:
            path = folder / sha256
            path.write_bytes(data)
            return str(path)
    raise AssertionError(f"Malpedia returned no file with SHA256 {sha256}")


def _reference(older: str, newer: str) -> dict[int, set[int]]:
    """Per newer function, the older functions mcrit.malpedia.io scores best, ties included."""
    client = McritClient(MCRIT, apitoken=os.environ["MCRIT_API_KEY"])
    samples = [client.get_sample_by_sha256(sha) for sha in (newer, older)]
    assert all(samples), "mcrit.malpedia.io no longer holds both samples"
    newer_id, older_id = (sample["sample_id"] for sample in samples if sample)
    deadline = time.monotonic() + REFERENCE_TIMEOUT
    try:
        payload = match_sample_vs(
            client,
            newer_id,
            older_id,
            minhash_threshold=None,
            pichash_size=None,
            band_matches_required=None,
            should_stop=lambda: time.monotonic() > deadline,
        )
    except McritError as exc:
        pytest.skip(f"mcrit.malpedia.io did not answer: {exc}")
    matches = parse_vs_result(payload, max_results=100, target_sample_id=older_id)
    entries = client.get_functions_by_ids([match.target_function_id for match in matches])
    offsets = {fid: offset for fid, (offset, _name) in target_functions(entries).items()}
    best: dict[int, set[int]] = {}
    for match in matches:
        if match.score == match.best_score and match.target_function_id in offsets:
            best.setdefault(match.source_offset, set()).add(offsets[match.target_function_id])
    return best


@pytest.mark.parametrize(("family", "older", "newer", "minimum"), PAIRS, ids=[p[0] for p in PAIRS])
def test_best_matches_agree_with_mcrit_malpedia(family, older, newer, minimum):
    if importlib.util.find_spec("mcrit.config") is None:
        pytest.skip("a Binary Ninja plugin folder named mcrit hides the mcrit package here")
    reference = _reference(older, newer)
    assert len(reference) >= 90, "mcrit.malpedia.io matched fewer functions than it used to"
    best: dict[int, tuple[int, int]] = {}
    # Not tmp_path: pytest keeps those around, and these are live samples.
    with (
        tempfile.TemporaryDirectory() as folder,
        analysed_views(*(_download(sha, Path(folder)) for sha in (older, newer))) as (
            older_view,
            newer_view,
        ),
    ):
        session = None
        provider = _make_provider("builtin", persist_samples=False, family=family)
        older_node = bn.SimilaritySessionNode(older_view)
        newer_node = bn.SimilaritySessionNode(newer_view)
        try:
            session = _run_edges(provider, [(older_node, newer_node)])
            for entity_id, _result_id, result in _results(newer_node):
                source = newer_node.get_entity_function(entity_id)
                target = older_node.get_entity_function(result.target.entity_id)
                if source is None or target is None:
                    continue
                if result.similarity >= best.get(source.start, (-1, 0))[0]:
                    best[source.start] = (result.similarity, target.start)
        finally:
            del session, older_node, newer_node, provider
            gc.collect()
    agreeing = sum(
        1 for source, targets in reference.items() if best.get(source, (0, 0))[1] in targets
    )
    assert agreeing >= minimum * len(reference), (
        f"{agreeing} of {len(reference)} best matches agree with mcrit.malpedia.io "
        f"(the plugin matched {len(best)} functions)"
    )
