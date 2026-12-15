#!/usr/bin/env python3
"""Evaluate labeled sentence pairs through the default, nlp, and semantic paths.

The fixture records reviewer expectations and rationale for edit, leave-unchanged,
and ambiguous cases.  Reviewer judgments are not ground truth; ambiguous cases
are reported separately and are not scored in the four edit-correctness counts.

Optional backends are probed explicitly.  If spaCy or the semantic embedding
stack is unavailable, that strategy is recorded as skipped with a reason and a
``skipped_cases`` count instead of being scored through the library's runtime
fallback path.  Latency and install size are reported separately from edit
correctness, and LanguageTool is not used here.

Examples:
    python tools/eval_labeled.py --strategies default
    python tools/eval_labeled.py --output /tmp/labeled.json
    python tools/eval_labeled.py --require-all --output /tmp/labeled.json
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
_TOOLS = Path(__file__).resolve().parent
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from measure_install_size import measure_install_size  # noqa: E402

import nexttext  # noqa: E402

SCHEMA = "nexttext.labeled_eval.v1"
DEFAULT_FIXTURE = "tests/fixtures/labeled_pairs.json"
DEFAULT_STRATEGIES = ("default", "nlp", "semantic")


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the labeled evaluation and return a process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)
    fixture_path = _resolve_fixture(Path(args.pairs))
    fixture = _load_fixture(fixture_path)
    pairs = fixture["pairs"]
    strategies = args.strategies or list(DEFAULT_STRATEGIES)
    for strategy in strategies:
        if strategy not in DEFAULT_STRATEGIES:
            raise ValueError(
                f"unknown strategy {strategy!r}; expected one of "
                f"{', '.join(DEFAULT_STRATEGIES)}"
            )
    report = evaluate(
        pairs,
        fixture=fixture,
        fixture_path=fixture_path,
        strategies=strategies,
        warmup=args.warmup,
        include_install_size=not args.no_install_size,
    )
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote {output_path}")
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(_render_markdown(report), encoding="utf-8")
        print(f"Wrote {report_path}")
    print(_summary_text(report))

    if args.require_all:
        skipped = [
            name
            for name, result in report["strategies"].items()
            if result["skipped"]
        ]
        if skipped:
            print(
                "required backends were skipped: " + ", ".join(skipped),
                file=sys.stderr,
            )
            return 4
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""

    parser = argparse.ArgumentParser(
        description=(
            "Evaluate labeled sentence pairs through nexttext strategies "
            "without scoring fallback backends."
        ),
    )
    parser.add_argument(
        "--pairs",
        default=DEFAULT_FIXTURE,
        help=f"labeled-pair JSON fixture (default: {DEFAULT_FIXTURE})",
    )
    parser.add_argument(
        "--strategies",
        nargs="+",
        default=list(DEFAULT_STRATEGIES),
        help="strategies to evaluate: default, nlp, semantic",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=1,
        help="number of leading pairs to run before timing (default: 1)",
    )
    parser.add_argument(
        "--output",
        help="write the machine-readable JSON report to this path",
    )
    parser.add_argument(
        "--report",
        help="write a Markdown summary to this path",
    )
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="exit nonzero if any requested optional backend is skipped",
    )
    parser.add_argument(
        "--no-install-size",
        action="store_true",
        help="skip the install-size inventory block",
    )
    return parser


def _resolve_fixture(path: Path) -> Path:
    """Resolve a fixture path relative to the current directory or repo root."""

    if path.exists():
        return path
    candidate = ROOT / path
    if candidate.exists():
        return candidate
    raise FileNotFoundError(f"labeled-pair fixture not found: {path}")


def _load_fixture(path: Path) -> Dict[str, Any]:
    """Load and lightly validate the labeled-pair fixture."""

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    pairs = data.get("pairs")
    if not isinstance(pairs, list) or not pairs:
        raise ValueError(f"{path} must contain a non-empty 'pairs' list")
    seen = set()
    for index, pair in enumerate(pairs):
        if not isinstance(pair, dict):
            raise ValueError(f"{path}: pair {index} must be an object")
        pair_id = pair.get("id")
        if not isinstance(pair_id, str) or not pair_id:
            raise ValueError(f"{path}: pair {index} needs a string 'id'")
        if pair_id in seen:
            raise ValueError(f"{path}: duplicate pair id {pair_id!r}")
        seen.add(pair_id)
        if not isinstance(pair.get("input"), str):
            raise ValueError(f"{path}: pair {pair_id!r} needs a string 'input'")
        if not isinstance(pair.get("rationale"), str):
            raise ValueError(f"{path}: pair {pair_id!r} needs a 'rationale'")
        if not isinstance(pair.get("category"), str):
            raise ValueError(f"{path}: pair {pair_id!r} needs a 'category'")
        if not _is_ambiguous(pair):
            for strategy in DEFAULT_STRATEGIES:
                _expected_for_pair(pair, strategy)
    return data


def _is_ambiguous(pair: Dict[str, Any]) -> bool:
    """Return whether a pair is marked as a reviewer-judgment ambiguous case."""

    return pair.get("category") == "ambiguous" or bool(pair.get("ambiguous"))


def _expected_for_pair(pair: Dict[str, Any], strategy: str) -> str:
    """Return the reviewer-expected output for one pair and strategy."""

    expected = pair.get("expected")
    if isinstance(expected, str):
        return expected
    if isinstance(expected, dict):
        if strategy in expected and isinstance(expected[strategy], str):
            return expected[strategy]
        if "all" in expected and isinstance(expected["all"], str):
            return expected["all"]
    raise ValueError(
        f"pair {pair.get('id')!r} needs an expected output for strategy "
        f"{strategy!r}"
    )


def _acceptable_for_pair(
    pair: Dict[str, Any],
    strategy: str,
) -> Optional[List[str]]:
    """Return optional acceptable outputs for an ambiguous pair."""

    acceptable = pair.get("acceptable")
    if isinstance(acceptable, list):
        return [str(item) for item in acceptable]
    if isinstance(acceptable, dict):
        value = acceptable.get(strategy)
        if isinstance(value, list):
            return [str(item) for item in value]
        if isinstance(value, str):
            return [value]
    return None


def _backend_probe(strategy: str) -> Tuple[bool, Optional[str], Dict[str, Any]]:
    """Check, without using runtime fallback, whether a strategy can run."""

    if strategy == "default":
        return True, None, {
            "backend": "lexical",
            "strategy": "default",
            "version": nexttext.__version__,
            "available": True,
        }
    from nexttext import nlp, semantic

    if strategy == "nlp":
        info = nlp.backend_info(probe=True)
        return bool(info.get("available")), info.get("skip_reason"), info
    info = semantic.backend_info(probe=True)
    return bool(info.get("available")), info.get("skip_reason"), info


def _rewrite_one(
    strategy: str,
    text: str,
    proper_nouns: FrozenSet[str],
) -> str:
    """Run one pair through the requested backend without fallback scoring."""

    lexicon = nexttext.default_lexicon()
    if strategy == "default":
        return str(
            nexttext.debias(
                [text],
                proper_nouns=proper_nouns,
                strategy="default",
                lexicon=lexicon,
            )[0]
        )
    if strategy == "nlp":
        from nexttext import nlp

        return nlp.debias_text(text, lexicon, proper_nouns).text
    if strategy == "semantic":
        from nexttext import semantic

        return semantic.debias_text(text, lexicon, proper_nouns).text
    raise ValueError(f"unknown strategy {strategy!r}")


def _evaluate_strategy(
    name: str,
    pairs: Sequence[Dict[str, Any]],
    warmup: int,
) -> Dict[str, Any]:
    """Evaluate identical pairs for one strategy, or report it as skipped."""

    available, reason, backend_info = _backend_probe(name)
    if not available:
        return {
            "strategy": name,
            "requested": True,
            "available": False,
            "skipped": True,
            "skip_reason": reason or "backend unavailable",
            "skipped_cases": len(pairs),
            "edit_correctness": {
                "scored_pairs": 0,
                "correct_edits": 0,
                "unwanted_edits": 0,
                "missed_edits": 0,
                "correct_unchanged": 0,
            },
            "ambiguous_cases_count": 0,
            "latency": {
                "rewrite_seconds": None,
                "milliseconds_per_pair": None,
            },
            "backend_info": backend_info,
            "cases": [],
            "ambiguous_cases": [],
        }

    for index in range(max(0, min(warmup, len(pairs)))):
        pair = pairs[index]
        _rewrite_one(
            name,
            pair["input"],
            frozenset(pair.get("proper_nouns", [])),
        )

    counts = {
        "scored_pairs": 0,
        "correct_edits": 0,
        "unwanted_edits": 0,
        "missed_edits": 0,
        "correct_unchanged": 0,
    }
    cases: List[Dict[str, Any]] = []
    ambiguous_cases: List[Dict[str, Any]] = []
    started = time.perf_counter()
    for pair in pairs:
        source = pair["input"]
        proper_nouns = frozenset(pair.get("proper_nouns", []))
        actual = _rewrite_one(name, source, proper_nouns)
        if _is_ambiguous(pair):
            acceptable = _acceptable_for_pair(pair, name)
            ambiguous_cases.append(
                {
                    "id": pair["id"],
                    "category": pair["category"],
                    "input": source,
                    "actual": actual,
                    "acceptable": acceptable,
                    "matches_acceptable": (
                        None if acceptable is None else actual in acceptable
                    ),
                    "rationale": pair["rationale"],
                    "outcome": "ambiguous_unscored",
                }
            )
            continue
        expected = _expected_for_pair(pair, name)
        counts["scored_pairs"] += 1
        if actual == expected:
            if actual != source:
                counts["correct_edits"] += 1
                outcome = "correct_edit"
            else:
                counts["correct_unchanged"] += 1
                outcome = "correct_unchanged"
        elif actual != source:
            counts["unwanted_edits"] += 1
            outcome = "unwanted_edit"
        else:
            counts["missed_edits"] += 1
            outcome = "missed_edit"
        cases.append(
            {
                "id": pair["id"],
                "category": pair["category"],
                "input": source,
                "expected": expected,
                "actual": actual,
                "outcome": outcome,
                "rationale": pair["rationale"],
            }
        )
    elapsed = time.perf_counter() - started
    return {
        "strategy": name,
        "requested": True,
        "available": True,
        "skipped": False,
        "skip_reason": None,
        "skipped_cases": 0,
        "edit_correctness": counts,
        "ambiguous_cases_count": len(ambiguous_cases),
        "latency": {
            "rewrite_seconds": elapsed,
            "milliseconds_per_pair": (
                elapsed * 1000.0 / len(pairs) if pairs else None
            ),
        },
        "backend_info": backend_info,
        "cases": cases,
        "ambiguous_cases": ambiguous_cases,
    }


def evaluate(
    pairs: Sequence[Dict[str, Any]],
    *,
    fixture: Dict[str, Any],
    fixture_path: Path,
    strategies: Sequence[str],
    warmup: int = 1,
    include_install_size: bool = True,
) -> Dict[str, Any]:
    """Run all requested strategies on the identical labeled pairs."""

    from nexttext import nlp, semantic

    try:
        relative_fixture = str(fixture_path.resolve().relative_to(ROOT))
    except ValueError:
        relative_fixture = str(fixture_path)
    report: Dict[str, Any] = {
        "schema": SCHEMA,
        "nexttext_version": nexttext.__version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "executable": sys.executable,
        },
        "fixture": {
            "path": relative_fixture,
            "schema": fixture.get("schema"),
            "provenance": fixture.get("provenance"),
            "pair_count": len(pairs),
        },
        "notes": [
            "Reviewer expectations and rationales in the fixture are reviewer "
            "judgments, not ground truth.",
            "Ambiguous cases are reported separately and are not scored in "
            "correct/unwanted/missed/unchanged counts.",
            "Optional backends that are unavailable are recorded as skipped "
            "with skipped_cases; fallback output is never scored as the "
            "requested backend.",
            "LanguageTool fluency is not part of this edit-correctness report; "
            "see tools/benchmark_coco.py for separate LanguageTool metrics.",
            "Latency and install size are environment-dependent and reported "
            "separately from edit correctness.",
        ],
        "backends": {
            "nlp": nlp.backend_info(probe=True),
            "semantic": semantic.backend_info(probe=True),
        },
        "strategy_order": list(strategies),
        "strategies": {},
    }
    if include_install_size:
        report["install_size"] = measure_install_size()
    else:
        report["install_size"] = None
    for name in strategies:
        report["strategies"][name] = _evaluate_strategy(name, pairs, warmup)
    return report


def _summary_text(report: Dict[str, Any]) -> str:
    """Render a short human-readable summary."""

    lines = [
        f"nexttext {report['nexttext_version']} labeled evaluation",
        f"fixture: {report['fixture']['path']} ({report['fixture']['pair_count']} pairs)",
        "",
        (
            "strategy    status    correct  unwanted  missed  unchanged  "
            "ambiguous  skipped  ms/pair"
        ),
    ]
    for name in report["strategy_order"]:
        result = report["strategies"][name]
        counts = result["edit_correctness"]
        latency = result["latency"].get("milliseconds_per_pair")
        timing = f"{latency:.2f}" if latency is not None else "n/a"
        status = "skipped" if result["skipped"] else "ran"
        lines.append(
            f"{name:<11} {status:<9} {counts['correct_edits']:>7} "
            f"{counts['unwanted_edits']:>9} {counts['missed_edits']:>7} "
            f"{counts['correct_unchanged']:>10} "
            f"{result['ambiguous_cases_count']:>10} "
            f"{result['skipped_cases']:>8} {timing:>8}"
        )
        if result["skipped"]:
            lines.append(f"  skip reason: {result['skip_reason']}")
    return "\n".join(lines)


def _render_markdown(report: Dict[str, Any]) -> str:
    """Render a Markdown summary of the labeled evaluation."""

    lines = [
        f"# nexttext {report['nexttext_version']} labeled evaluation",
        "",
        f"Generated: `{report['generated_at']}`",
        "",
        f"- Fixture: `{report['fixture']['path']}` "
        f"({report['fixture']['pair_count']} pairs)",
        "- Fixture expectations are reviewer judgments, not ground truth.",
        "- Correct edits, unwanted edits, missed edits, and correct unchanged "
        "counts come only from labeled pairs; LanguageTool fluency is reported "
        "separately in `tools/benchmark_coco.py`.",
        "",
        "## Edit correctness",
        "",
        "| Strategy | Status | Correct edits | Unwanted edits | Missed edits | "
        "Correct unchanged | Ambiguous (unscored) | Skipped cases |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in report["strategy_order"]:
        result = report["strategies"][name]
        counts = result["edit_correctness"]
        status = "skipped" if result["skipped"] else "ran"
        lines.append(
            f"| {name} | {status} | {counts['correct_edits']} | "
            f"{counts['unwanted_edits']} | {counts['missed_edits']} | "
            f"{counts['correct_unchanged']} | "
            f"{result['ambiguous_cases_count']} | {result['skipped_cases']} |"
        )
    lines.extend(
        [
            "",
            "## Latency (separate from correctness)",
            "",
            "| Strategy | Rewrite seconds | ms/pair |",
            "| --- | ---: | ---: |",
        ]
    )
    for name in report["strategy_order"]:
        latency = report["strategies"][name]["latency"]
        seconds = latency.get("rewrite_seconds")
        ms = latency.get("milliseconds_per_pair")
        lines.append(
            f"| {name} | "
            f"{'n/a' if seconds is None else f'{seconds:.4f}'} | "
            f"{'n/a' if ms is None else f'{ms:.2f}'} |"
        )
    lines.extend(["", "## Backend versions", ""])
    for name in report["strategy_order"]:
        result = report["strategies"][name]
        info = result["backend_info"]
        if result["skipped"]:
            lines.append(f"- `{name}`: skipped — {result['skip_reason']}")
            continue
        lines.append(f"- `{name}`: `{json.dumps(info, sort_keys=True)}`")
    install = report.get("install_size")
    if install:
        lines.extend(
            [
                "",
                "## Install size (separate from correctness)",
                "",
                f"- Package files: {install['package_total_bytes']} bytes",
                f"- Model caches: {install['model_cache_total_bytes']} bytes",
            ]
        )
        for name, info in install["packages"].items():
            if info["installed"]:
                lines.append(
                    f"  - `{name}=={info['version']}`: "
                    f"{info['installed_bytes']} bytes"
                )
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, FileNotFoundError) as error:
        print(f"labeled evaluation error: {error}", file=sys.stderr)
        raise SystemExit(2)
