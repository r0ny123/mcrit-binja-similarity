# MCRIT Binary Similarity for Binary Ninja

[![CI](https://github.com/r0ny123/mcrit-binja-similarity/actions/workflows/ci.yml/badge.svg)](https://github.com/r0ny123/mcrit-binja-similarity/actions/workflows/ci.yml)
[![Binary Ninja integration](https://github.com/r0ny123/mcrit-binja-similarity/actions/workflows/binaryninja.yml/badge.svg)](https://github.com/r0ny123/mcrit-binja-similarity/actions/workflows/binaryninja.yml)
[![Release](https://img.shields.io/github/v/release/r0ny123/mcrit-binja-similarity)](https://github.com/r0ny123/mcrit-binja-similarity/releases)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue)](LICENSE)

Use [MCRIT](https://github.com/familiary/mcrit) code similarity in Binary Ninja's [Binary Similarity](https://docs.binary.ninja/guide/similarity.html) sessions, next to BinDiff and WARP. Match two binaries, review the pairs side by side, and carry names and types across, all from Binary Ninja's own similarity UI.

![Screenshot of an MCRIT match rendered side by side as Pseudo C in Binary Ninja, changed lines in orange, above the session's MCRIT results.](docs/rendered-diff.png)

It works out of the box: MCRIT runs inside Binary Ninja, so you don't need a server.

- Every function in binary B gets its best MCRIT match in binary A, scored 0–255. The confidence drops when two candidates are close.
- **Render** a match side by side in the Graph or Linear view, as disassembly, IL or pseudo-code. Changed lines are orange, removed lines red and added lines green.
- **Apply** a match to copy names, types, variables and comments over.
- Optionally use your own MCRIT server or mcritweb to match against a shared corpus.
- Supports x86, x86_64, aarch64 and 32-bit ARM (ARM and Thumb-2, little-endian).

What changed in each release is in [CHANGELOG.md](CHANGELOG.md). To browse a corpus by family, use the [MCRIT plugin](https://github.com/familiary/mcrit-plugin) sidebar. The two plugins install side by side.

## Install

You need Binary Ninja **Ultimate** 6.0, build 10601 or newer. Binary Similarity is an Ultimate feature, and on other editions the plugin does nothing.

**Extension manager:** go to `Plugins > Manage Extensions`, search for **MCRIT Similarity** and click **Install**, then restart. It also installs `smda`, `requests` and `mcrit`, about 190 MB in total.

**From a clone:**

1. Link the repo into the plugin folder (`Plugins > Open Plugin Folder...` shows where it is):

   ```bash
   git clone https://github.com/r0ny123/mcrit-binja-similarity
   # Linux
   ln -s "$PWD/mcrit-binja-similarity" ~/.binaryninja/plugins/
   # macOS
   ln -s "$PWD/mcrit-binja-similarity" ~/Library/Application\ Support/Binary\ Ninja/plugins/
   ```

   ```bat
   :: Windows
   mklink /J "%APPDATA%\Binary Ninja\plugins\mcrit-binja-similarity" "%CD%\mcrit-binja-similarity"
   ```

2. Open the command palette (`Cmd/Ctrl+P`), run `Install python3 module`, and enter:

   ```text
   smda==7.0.0
   requests
   mcrit==1.18.0
   ```

3. Restart. The log should show `Registered MCRIT Binary Similarity provider`.

## Compare two binaries

1. Go to `File > New Similarity Session` and pick **Quick Setup**.
2. Pick binary A (the reference) and binary B (the one to find matches in).
3. Pick a profile: **Review matches first**, or **Apply matches automatically**.
4. Press **Start**.

Select B's node in the session graph to see its matches. Type `MCRIT` in the search box to see only this plugin's matches. **Render** shows the selected pair, and **Apply** copies the match into B. Placeholder names like `sub_140005480` are never copied.

Quick sanity check: functions with the same name on both sides should match each other.

![Screenshot of a session on the built-in server: the two binaries, MCRIT's matches ranked by similarity, and the log of the upload and match.](docs/session.png)

![Screenshot of a match in the graph view: blocks only the O2 build has in green, changed instructions in orange.](docs/graph-diff.png)

> [!TIP]
> For an MCRIT-only session, remove the other providers under **Configuration** and save it with **Save Current as Profile...**.

## Built-in server or your own

By default MCRIT runs inside Binary Ninja. The first start takes a few seconds, and it gives the same results as an MCRIT server on the same version. It listens only on 127.0.0.1 and accepts only a token generated for each run.

Samples are kept in memory until you quit. To keep them, run **Export Built-in Corpus...** (under `Plugins > MCRIT Similarity`), then set the file under **Built-in corpus** in Settings so it loads at every start. **Import Corpus into Built-in Server...** also loads exports from `mcrit client export`.

To use a server instead, open Settings, search for `mcrit_similarity`, and set:

| Server | Server URL | Also set |
|---|---|---|
| Built-in (default) | `builtin` | nothing |
| MCRIT API | `http://127.0.0.1:8000/` | nothing |
| mcritweb | `https://<host>/api/` | Username and API token |

Then run `Plugins > MCRIT Similarity > Test Server Connection`. The quickest server is [docker-mcrit](https://github.com/familiary/docker-mcrit) (`docker compose up -d`, then the API is on port 8000 and mcritweb on 5000).

> [!NOTE]
> mcritweb needs a contributor or admin token to upload, and it ignores the MinHash threshold, PicHash size and LSH bands. Use the direct API if you need those.

## Settings

They're under **MCRIT Binary Similarity** in Settings. The **MCRIT** group belongs to the MCRIT plugin.

| Setting | What it does |
|---|---|
| Server URL | `builtin`, an MCRIT API URL, or mcritweb's `/api/` URL |
| Username, API token | For mcritweb. The token moves to the system keychain on first use, so the field then reads empty |
| Request timeout | Seconds per HTTP request |
| Built-in corpus | Export file loaded when the built-in server starts |

Each session also has options under **Configuration**:
- Matching: MinHash threshold, PicHash size, Band Matches Required, Max Results and Include Library.
- **Persist Samples** (uploads), with an optional family and version. It's on for local servers and off for remote ones, because an upload sends the binary's disassembly to the server.
- **Apply corpus labels**: names an unnamed function after the target's MCRIT label.
- **Query per node**: when a binary has two or more incoming edges, it queries the corpus once and splits the result per edge. This is slower on a large corpus.

Reports are cached under `<Binary Ninja user folder>/mcrit_similarity/smda_reports`. Delete that folder to clear the cache.

## Troubleshooting

| Problem | Fix |
|---|---|
| `requires Binary Ninja Ultimate 6.0+` | Binary Similarity needs Ultimate. |
| No results, or requests fail | Check the URL: mcritweb needs the trailing `/api/`, the direct API does not. Raise *Request timeout* for slow uploads. |
| `403` | The token is wrong, or it can't upload. Uploads need contributor or admin rights. |
| `applied different matching parameters` | mcritweb ignored your matching settings. Use the direct API. |
| Certificate errors with a private CA | Set `REQUESTS_CA_BUNDLE` before starting Binary Ninja. |
| No matches across architectures | Expected: MCRIT only matches within one architecture. |
| Render says `no SMDA report is cached` | Run the session again. |
| `the module named mcrit at … is something else` | A plugin folder named `mcrit` hides the package. Rename it. |
| A Configuration option has no effect | Binary Ninja 6.0 only applies options set in the dialog that added MCRIT. Remove MCRIT, add it again, then set the options. |

Also see Binary Ninja's [similarity guide](https://docs.binary.ninja/guide/similarity.html#troubleshooting). For anything else, [open an issue](https://github.com/r0ny123/mcrit-binja-similarity/issues/new/choose). Report security issues as described in [SECURITY.md](SECURITY.md).

## Headless

[`examples/headless_mcrit.py`](examples/headless_mcrit.py) runs a session from a script, using the server set in Settings:

```bash
PYTHONPATH="/Applications/Binary Ninja.app/Contents/Resources/python" \
    .venv/bin/python examples/headless_mcrit.py reference-binary match-binary
```

## Development

```bash
python -m venv .venv && source .venv/bin/activate
python -m pip install -e ".[dev]"
ruff format . && ruff check . && ty check
python -m pytest tests                                                  # stub API, no license needed
MCRIT_TEST_REAL_BINARYNINJA=1 python -m pytest tests                    # real headless Binary Ninja
MCRIT_TEST_REAL_BINARYNINJA=1 MCRIT_TEST_E2E=1 python -m pytest tests -m e2e   # plus a throwaway MCRIT server
```

For the real runs, link Binary Ninja's API into the venv first (`scripts/install_api.py` in its install folder). `MCRIT_E2E_SERVER_URL` points the e2e tests at your own server, and they reset it, so never use one with data you care about. `MCRIT_E2E_STORAGE=mongodb` runs them on MongoDB instead. With `MALPEDIA_API` and `MCRIT_API_KEY` set, they also check match accuracy on two Malpedia families against mcrit.malpedia.io; the samples go to a temporary folder only.

Maintained by [r0ny123](https://github.com/r0ny123). Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

[GPL-3.0-only](LICENSE), matching the MCRIT projects it works with. The plugin talks to MCRIT over REST, or runs the `mcrit` package it installs as a dependency, and contains none of its code.

| Component | License | Use |
|---|---|---|
| [SMDA](https://github.com/danielplohmann/smda) | BSD-2-Clause | dependency |
| [Requests](https://github.com/psf/requests) | Apache-2.0 | dependency |
| [MCRIT](https://github.com/familiary/mcrit) | GPL-3.0 | dependency, built-in server |
| [zlib](https://www.zlib.net/) 1.3.1 | [zlib License](tests/fixtures/zlib_License.txt) | test binaries in `tests/fixtures/` |

Binary Ninja is proprietary software by Vector 35 and is not part of this repository.
