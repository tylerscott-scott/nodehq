import re
from pathlib import Path


def test_ledger_points_to_existing_regressions() -> None:
    root = Path(__file__).resolve().parents[1]
    ledger = (root / "docs/BUG_LEDGER.md").read_text()
    references = re.findall(r"`(tests/[^:`]+)::(\w+)`", ledger)
    assert references
    for path, name in references:
        source = (root / path).read_text()
        assert re.search(rf"^(?:async )?(?:def|function) {name}\(", source, re.M), (path, name)
