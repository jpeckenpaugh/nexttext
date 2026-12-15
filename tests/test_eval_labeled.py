"""Tests for labeled sentence-pair evaluation and backend/version reporting."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "labeled_pairs.json"
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import eval_labeled  # noqa: E402


def test_labeled_fixture_has_edit_unchanged_and_ambiguous_cases():
    """The fixture must cover all three categories and valid rationales."""

    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    pairs = data["pairs"]
    assert len(pairs) >= 15
    categories = {pair["category"] for pair in pairs}
    assert {"edit", "leave_unchanged", "ambiguous"}.issubset(categories)
    ambiguous = [pair for pair in pairs if pair["category"] == "ambiguous"]
    assert ambiguous
    for pair in ambiguous:
        assert "expected" not in pair
        assert pair["rationale"]
    assert any(pair.get("proper_nouns") for pair in pairs)


def test_labeled_eval_default_path_and_optional_backend_status(tmp_path):
    """The evaluation runs the default path and reports unavailable backends."""

    output = tmp_path / "labeled.json"
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "eval_labeled.py"),
            "--strategies",
            "default",
            "nlp",
            "semantic",
            "--no-install-size",
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=environment,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "nexttext.labeled_eval.v1"
    assert report["fixture"]["pair_count"] == len(
        json.loads(FIXTURE.read_text(encoding="utf-8"))["pairs"]
    )
    assert any("LanguageTool" in note for note in report["notes"])
    default = report["strategies"]["default"]
    assert default["available"] is True
    assert default["skipped"] is False
    assert default["edit_correctness"] == {
        "scored_pairs": 17,
        "correct_edits": 5,
        "unwanted_edits": 7,
        "missed_edits": 0,
        "correct_unchanged": 5,
    }
    assert default["ambiguous_cases_count"] == 4
    assert default["latency"]["milliseconds_per_pair"] is not None
    for name in ("nlp", "semantic"):
        strategy = report["strategies"][name]
        if strategy["skipped"]:
            assert strategy["available"] is False
            assert strategy["skip_reason"]
            assert strategy["skipped_cases"] == report["fixture"]["pair_count"]
            assert strategy["edit_correctness"]["scored_pairs"] == 0
            assert strategy["latency"]["milliseconds_per_pair"] is None
            assert strategy["cases"] == []
        else:
            assert strategy["available"] is True
            assert strategy["skipped_cases"] == 0
            assert strategy["edit_correctness"]["scored_pairs"] == 17


def test_unavailable_backend_is_skipped_never_scored(monkeypatch):
    """A missing backend must be reported skipped, not scored via fallback."""

    pairs = eval_labeled._load_fixture(FIXTURE)["pairs"]
    monkeypatch.setattr(
        eval_labeled,
        "_backend_probe",
        lambda name: (
            False,
            "forced missing backend for test",
            {"backend": name, "available": False},
        ),
    )
    result = eval_labeled._evaluate_strategy("nlp", pairs, warmup=0)
    assert result["skipped"] is True
    assert result["available"] is False
    assert result["skip_reason"] == "forced missing backend for test"
    assert result["skipped_cases"] == len(pairs)
    assert result["edit_correctness"] == {
        "scored_pairs": 0,
        "correct_edits": 0,
        "unwanted_edits": 0,
        "missed_edits": 0,
        "correct_unchanged": 0,
    }
    assert result["latency"] == {
        "rewrite_seconds": None,
        "milliseconds_per_pair": None,
    }
    assert result["cases"] == []
    assert result["ambiguous_cases"] == []


def test_backend_info_helpers_report_versions_without_loading():
    """Backend info helpers expose package/model metadata for reports."""

    import nexttext.nlp as nlp
    import nexttext.semantic as semantic

    nlp_info = nlp.backend_info(probe=False)
    assert nlp_info["backend"] == "spacy"
    assert nlp_info["model"] == "en_core_web_sm"
    for key in ("version", "model_version", "available"):
        assert key in nlp_info

    semantic_info = semantic.backend_info(probe=False)
    assert semantic_info["backend"] == "fastembed"
    assert semantic_info["model"] == "BAAI/bge-small-en-v1.5"
    for key in (
        "version",
        "onnxruntime_version",
        "selector_revision",
        "available",
    ):
        assert key in semantic_info


def test_measure_install_size_script_reports_separate_footprint(tmp_path):
    """The install-size script reports package and model-cache sizes separately."""

    output = tmp_path / "install-size.json"
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "measure_install_size.py"),
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=environment,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "nexttext.install_size.v1"
    for package in ("nexttext", "spacy", "fastembed", "language-tool-python"):
        assert package in report["packages"]
        assert isinstance(report["packages"][package]["installed"], bool)
    assert isinstance(report["package_total_bytes"], int)
    assert isinstance(report["model_cache_total_bytes"], int)
    assert report["total_bytes"] == (
        report["package_total_bytes"] + report["model_cache_total_bytes"]
    )
