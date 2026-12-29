"""Keep regression references in the bug ledger executable."""

from pathlib import Path
import re


def test_bug_ledger_references() -> None:
    ledger = Path("docs/BUG_LEDGER.md").read_text(encoding="utf-8")
    references = re.findall(r"`(tests/[^:`]+)::(\w+)`", ledger)
    assert references
    for path, name in references:
        source = Path(path).read_text(encoding="utf-8")
        assert re.search(rf"\b(?:def|function) {name}\(", source), (path, name)
