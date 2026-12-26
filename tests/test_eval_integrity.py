"""Anti-leakage and dataset integrity tests."""

from __future__ import annotations

import ast
import json
from pathlib import Path

EXPECTED_PROBLEMS = {1, 2, 3, 4, 5, 6, 7, 9, 10}


def test_src_never_imports_eval() -> None:
    src_root = Path("src/agentsearch")
    offenders: list[str] = []
    for py in src_root.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "eval" or alias.name.startswith("eval."):
                        offenders.append(f"{py}:{alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "eval" or mod.startswith("eval."):
                    offenders.append(f"{py}:{mod}")
    assert not offenders, f"src/ must never import eval/: {offenders}"


def test_datasets_have_required_counts_and_valid_fixtures() -> None:
    for split_dir, min_per_prob in [("eval/datasets/v1", 10), ("eval/datasets/v1_heldout", 3)]:
        root = Path(split_dir)
        cases_file = root / "cases.jsonl"
        corpus_file = root / "fixtures" / "corpus.json"
        assert cases_file.exists(), f"Missing {cases_file}"
        assert corpus_file.exists(), f"Missing {corpus_file}"

        cases = [json.loads(line) for line in cases_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        counts: dict[int, int] = {}
        for c in cases:
            p = int(c["problem"])
            counts[p] = counts.get(p, 0) + 1
        assert set(counts.keys()) == EXPECTED_PROBLEMS
        for p in EXPECTED_PROBLEMS:
            assert counts[p] >= min_per_prob, f"{split_dir} problem #{p} has {counts[p]} < {min_per_prob}"

        corpus = json.loads(corpus_file.read_text(encoding="utf-8"))
        for doc in corpus["documents"]:
            fpath = root / "fixtures" / doc["file"]
            assert fpath.exists(), f"Missing fixture file {fpath}"

