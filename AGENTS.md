# Working on NodeHQ

Read [the bug ledger](docs/BUG_LEDGER.md) first, before fixing a bug or reviewing a change.
Reviewers must check the lessons learned and look for repeat causes in related features and failure paths.

Every bug fix must add a regression test and add or update one ledger row. Reuse the ID for the same bug.
For a distinct bug, increment the highest numeric ID and keep the `BUG-001` format.
Record the Denver date, symptom, cause, fixing PR number and exact `file::test`.
Open the PR to get its number, then fill it in before merging. Use synthetic examples only.

Run `pytest -q tests/test_bug_ledger.py tests/test_no_private_data.py` and
`REQUIRE_E2E=1 ./scripts/test.sh`. See [Pull requests](CONTRIBUTING.md#pull-requests).
