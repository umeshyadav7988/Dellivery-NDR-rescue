"""G1: the eval harness over the 300 provided samples and the held-out paraphrases, clean and with TMS faults."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.run_eval import run

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    return [json.loads(l) for l in (ROOT / name).read_text().splitlines() if l.strip()]


@pytest.mark.parametrize("faults", [False, True])
@pytest.mark.parametrize("dataset", ["data/sample_conversations.jsonl", "eval/extra_cases.jsonl"])
def test_eval_all_pass(dataset, faults):
    rep = run(load(dataset), faults=faults)
    failed = rep["failures"]
    assert not failed, [(r["id"], r["failed_checks"]) for r in failed[:5]]
    assert rep["summary"]["outcome_accuracy_pct"] == 100.0
    assert rep["cost"]["inr_per_rescued"] < 10       # finance threshold from the kickoff call
