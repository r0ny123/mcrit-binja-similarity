"""The script that copies Dependabot's pin bumps into plugin.json and the README."""

import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "sync_pins", ROOT / ".github" / "scripts" / "sync_pins.py"
)
assert _spec is not None and _spec.loader is not None
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

FILES = ("pyproject.toml", "requirements.txt", "plugin.json", "README.md")


@pytest.fixture
def repo(tmp_path):
    for name in FILES:
        shutil.copy(ROOT / name, tmp_path / name)
    return tmp_path


def _bump(repo, old, new, files=("pyproject.toml", "requirements.txt")):
    """What Dependabot does: bump one pin in pyproject.toml and requirements.txt only."""
    for name in files:
        path = repo / name
        text = path.read_text()
        assert old in text, name
        path.write_text(text.replace(old, new))


def _pin(name):
    return next(
        p
        for p in sync.tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
            "dependencies"
        ]
        if p.startswith(name + "==")
    )


def test_the_repository_is_in_sync():
    assert sync.synced(ROOT) == {}


def test_a_bump_reaches_plugin_json_and_the_readme(repo):
    old = _pin("mcrit")
    _bump(repo, old, "mcrit==99.0.0")
    before = {name: (repo / name).read_text() for name in FILES}
    assert sync.main(["--check"], repo) == 1
    assert sync.main([], repo) == 0
    for name in ("plugin.json", "README.md"):
        after = (repo / name).read_text()
        assert "mcrit==99.0.0" in after and old not in after
        # Nothing else in the file changed.
        assert after == before[name].replace(old, "mcrit==99.0.0")
    assert (repo / "requirements.txt").read_text() == before["requirements.txt"]
    assert sync.main(["--check"], repo) == 0


def test_check_reports_without_writing(repo, capsys):
    _bump(repo, _pin("smda"), "smda==99.1.1")
    plugin = (repo / "plugin.json").read_text()
    assert sync.main(["--check"], repo) == 1
    assert (repo / "plugin.json").read_text() == plugin
    assert "plugin.json differs" in capsys.readouterr().out


def test_a_requirements_file_dependabot_missed_is_fixed_too(repo):
    _bump(repo, _pin("smda"), "smda==99.1.1", files=("pyproject.toml",))
    sync.main([], repo)
    assert "smda==99.1.1" in (repo / "requirements.txt").read_text()


def test_names_that_share_a_prefix_are_left_alone(repo):
    readme = repo / "README.md"
    readme.write_text(readme.read_text() + "\n   mcrit-plugin==1.0\n")
    _bump(repo, _pin("mcrit"), "mcrit==99.0.0")
    sync.main([], repo)
    assert "\n   mcrit-plugin==1.0\n" in readme.read_text()


def test_a_pin_with_no_line_to_update_fails_loudly(repo):
    readme = repo / "README.md"
    readme.write_text(readme.read_text().replace("\n   smda==", "\n  smda=="))
    with pytest.raises(SystemExit, match="README.md: no line to update for smda=="):
        sync.synced(repo)
