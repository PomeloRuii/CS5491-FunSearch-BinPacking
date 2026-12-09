"""Verify static AST policy classifications across archived candidate sources."""

import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    """Run static AST screening on the 16 archived candidates without executing code.

    Verifies that every candidate source file in ``candidates/ledger.json`` matches
    its recorded SHA-256 and static pass/reject status under ``phase3/static_policy.py``.

    Raises:
        AssertionError: If any source hash or static AST outcome differs from the ledger.
    """
    sys.path.insert(0, str(ROOT / 'phase3'))
    import bootstrap3
    from static_policy import validate

    ledger = json.loads((ROOT / 'candidates/ledger.json').read_text(encoding='utf-8'))
    passed = 0
    rejected = 0
    for row in ledger:
        path = ROOT / f'candidates/{row["candidate_id"]:03d}/source.py.txt'
        source = path.read_bytes()
        assert hashlib.sha256(source).hexdigest() == row['source_sha256']
        try:
            validate(source.decode(), row['expected_name'], row['finish_reason'])
        except (ValueError, SyntaxError):
            assert row['status'] == 'static_rejected'
            rejected += 1
        else:
            assert row['status'] == 'static_valid_pending_execution_approval'
            passed += 1
    assert len(ledger) == 16 and passed == 10 and rejected == 6
    print(
        json.dumps(
            {
                'candidates_checked': len(ledger),
                'static_passes': passed,
                'static_rejections': rejected,
            },
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
