"""Guard: the held-out seed (spec D8) is never used during development.

The seed is READ FROM THE SPEC (docs/specs/m03-simulator.md, line D8), not written here:
- the spec is the single source of truth, so if D8 names a new seed this guard follows it;
- this file never contains the number, so scanning tests/ can't trip on the guard itself.

Scanned: src/, tests/, scripts/ (every text file). NOT scanned: evals/, where M9 will use
the seed for final scores; docs/, which records it; uv.lock and other root files.
A match is the number as a whole token (no letter, digit or underscore on either side),
so hex hashes and UUIDs that merely contain the digits don't count.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "specs" / "m03-simulator.md"
SCANNED = ("src", "tests", "scripts")


def held_out_seed() -> str:
    match = re.search(r"^- D8 Seeds:.*?held-out seed (\d+)", SPEC.read_text(), re.MULTILINE)
    assert match, f"no held-out seed found in D8 of {SPEC}; update this guard with the spec"
    return match.group(1)


def uses_of(seed: str) -> list[str]:
    token = re.compile(rf"(?<![0-9A-Za-z_]){seed}(?![0-9A-Za-z_])")
    hits: list[str] = []
    for folder in SCANNED:
        for path in sorted((ROOT / folder).rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:  # binary file: can't hold a seed we'd run
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                if token.search(line):
                    hits.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")
    return hits


def test_the_spec_names_a_held_out_seed() -> None:
    assert held_out_seed().isdigit()


def test_held_out_seed_is_not_used_in_src_tests_or_scripts() -> None:
    hits = uses_of(held_out_seed())

    assert not hits, "held-out seed (spec D8) used during development:\n" + "\n".join(hits)
