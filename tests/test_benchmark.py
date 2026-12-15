"""Smoke tests for the reproducible benchmark harness."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROFILE = ROOT / "benchmarks" / "profiles" / "default-offline.json"


def _run_benchmark(*args):
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "benchmark_coco.py"), *args],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=environment,
        check=False,
    )


def test_benchmark_runs_offline_without_grammar_backend(tmp_path):
    """The harness should produce a report from a checked-in caption sample."""

    captions = tmp_path / "captions.json"
    captions.write_text(
        json.dumps(
            {
                "provenance": {
                    "dataset": "test-sample",
                    "selection": "unit test",
                },
                "captions": [
                    "A man helped her.",
                    "A woman repaired the car.",
                    "Neutral text.",
                ],
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "report.json"
    result = _run_benchmark(
        "--captions-file",
        str(captions),
        "--grammar",
        "off",
        "--strategy",
        "default",
        "--sample-size",
        "3",
        "--output",
        str(output),
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "nexttext.benchmark.v2"
    assert report["sample_size"] == 3
    assert report["provenance"]["dataset"] == "test-sample"
    strategy = report["strategies"]["default"]
    assert strategy["changed_captions"] == 2
    fluency = strategy["fluency_checks"]["languagetool"]
    assert fluency["checked"] is False
    assert fluency["backend"] == "off"
    assert report["fluency_backend"]["backend"] == "off"
    assert report["skipped_strategies"] == {}


def test_benchmark_requires_existing_caption_file(tmp_path):
    """A missing caption file should be a clean usage error."""

    result = _run_benchmark(
        "--captions-file",
        str(tmp_path / "missing.json"),
        "--grammar",
        "off",
    )
    assert result.returncode == 2
    assert "not found" in result.stderr


def test_default_offline_profile_is_consumed_and_reproduces_output(tmp_path):
    """The checked-in profile supplies defaults and expected deterministic output."""

    profile = json.loads(DEFAULT_PROFILE.read_text(encoding="utf-8"))
    output = tmp_path / "profile-report.json"
    result = _run_benchmark(
        "--profile",
        str(DEFAULT_PROFILE),
        "--output",
        str(output),
    )
    assert result.returncode == 0, result.stderr
    assert "Profile expectations satisfied." in result.stdout
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["profile"] == profile["name"]
    assert report["schema"] == "nexttext.benchmark.v2"
    assert report["sample_size"] == profile["expected"]["sample_size"] == 250
    assert report["fluency_backend"]["backend"] == "off"
    assert report["similarity_backend"]["backend"] == "off"
    strategy = report["strategies"]["default"]
    assert strategy["changed_captions"] == 79
    assert strategy["outputs_sha256"] == profile["expected"]["strategies"]["default"][
        "outputs_sha256"
    ]
    assert strategy["fluency_checks"]["languagetool"]["checked"] is False
    # The profile must override the parser's network/LanguageTool-heavy defaults.
    assert report["skipped_strategies"] == {}
    assert report["measurement"]["warmup_captions"] == 0


def test_profile_mismatch_fails_with_nonzero_exit(tmp_path):
    """A profile expectation mismatch must fail the run, independently of timing."""

    data = json.loads(DEFAULT_PROFILE.read_text(encoding="utf-8"))
    data["expected"]["strategies"]["default"]["changed_captions"] = 78
    profile = tmp_path / "mismatch.json"
    profile.write_text(json.dumps(data), encoding="utf-8")
    output = tmp_path / "mismatch-report.json"
    result = _run_benchmark(
        "--profile",
        str(profile),
        "--output",
        str(output),
    )
    assert result.returncode == 3
    assert "profile expectation failed" in result.stderr
    assert "changed_captions" in result.stderr


def test_explicit_cli_flag_overrides_profile_default(tmp_path):
    """Explicit CLI flags take precedence over profile parser defaults."""

    output = tmp_path / "override.json"
    result = _run_benchmark(
        "--profile",
        str(DEFAULT_PROFILE),
        "--sample-size",
        "5",
        "--output",
        str(output),
    )
    # The profile's expected sample_size=250 is intentionally not met here, but
    # the report must show that the explicit CLI value overrode the profile.
    assert result.returncode == 3
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["sample_size"] == 5
    assert report["strategies"]["default"]["changed_captions"] != 79
