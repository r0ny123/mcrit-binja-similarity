"""Copy the == pins in pyproject.toml to requirements.txt, plugin.json and the README.

Dependabot only bumps pyproject.toml and requirements.txt. Run with --check to only report.
"""

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Where each file lists a pin: a requirements line, a JSON string, the README's install step.
PATTERNS = {
    "requirements.txt": r"^(){name}==\S+()$",
    "plugin.json": r'(")\b{name}==[^"\s]+(")',
    "README.md": r"^(   ){name}==\S+()$",
}


def synced(root=ROOT):
    """The new text of every file whose pins differ from pyproject.toml."""
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    pins = [p for p in project["dependencies"] if re.fullmatch(r"[\w.-]+==\S+", p)]
    changes = {}
    for file, pattern in PATTERNS.items():
        old = text = (root / file).read_text(encoding="utf-8")
        missing = []
        for pin in pins:
            regex = pattern.format(name=re.escape(pin.split("==")[0]))
            text, found = re.subn(regex, lambda m, pin=pin: m[1] + pin + m[2], text, flags=re.M)
            if not found:
                missing.append(pin)
        if missing:
            sys.exit(f"{file}: no line to update for {', '.join(missing)}")
        if text != old:
            changes[file] = text
    return changes


def main(argv=None, root=ROOT):
    check = "--check" in (sys.argv[1:] if argv is None else argv)
    changes = synced(root)
    for file, text in changes.items():
        if not check:
            (root / file).write_text(text, encoding="utf-8")
        print(f"{file} {'differs from' if check else 'updated to'} the pins in pyproject.toml")
    return 1 if check and changes else 0


if __name__ == "__main__":
    sys.exit(main())
