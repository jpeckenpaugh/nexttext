"""Reproducible COCO + LanguageTool benchmark for ``nexttext``.

The script streams person-related MS-COCO captions, caches a deterministic
sample on disk, rewrites every caption with one or more strategies, and checks
the original and rewritten text with LanguageTool.

Rewrite output, cost, determinism, and optional similarity are reported
separately from LanguageTool fluency counts.  LanguageTool is a grammar /
fluency proxy, not a measure of edit correctness; labeled sentence-pair
correctness lives in ``tools/eval_labeled.py``.

A JSON profile can supply parser defaults and expected output checks::

    python tools/benchmark_coco.py \
        --profile benchmarks/profiles/default-offline.json

Examples:
    # Fetch (or reuse) 1,000 captions and compare the lexical and NLP paths.
    python tools/benchmark_coco.py --sample-size 1000 \
        --strategy default --strategy nlp \
        --output benchmarks/results/0.3.0.json

    # Re-run the checked-in provenance sample without network access.
    python tools/benchmark_coco.py \
        --captions-file tests/fixtures/coco_captions_sample.json \
        --grammar local --strategy default --strategy nlp

LanguageTool runs locally and requires Java.  Pass ``--grammar public`` to use
the public LanguageTool API, or ``--grammar off`` to measure rewrites only.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import nexttext  # noqa: E402

PERSON_KEYWORDS = [
    "man",
    "woman",
    "boy",
    "girl",
    "person",
    "men",
    "women",
    "boys",
    "girls",
    "people",
    "he",
    "she",
    "him",
    "her",
    "kid",
    "child",
]


SCHEMA = "nexttext.benchmark.v2"
PROFILE_SCHEMA = "nexttext.benchmark_profile.v1"
_PROFILE_SETTINGS = frozenset(
    {
        "captions_file",
        "sample_size",
        "strategy",
        "grammar",
        "similarity",
        "similarity_model",
        "warmup",
        "cache_dir",
        "dataset",
        "split",
        "refresh",
        "output",
        "report",
    }
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the benchmark and return a process exit code."""

    args = _parse_args(argv)
    captions, provenance = _load_captions(args)
    if args.sample_size is not None:
        captions = captions[: args.sample_size]
        provenance["evaluated_size"] = len(captions)

    strategies = args.strategy or ["default", "nlp"]
    checker, checker_info = _build_checker(args.grammar)
    similarity, similarity_info = _build_similarity(
        args.similarity, args.similarity_model
    )
    baseline = _check_all(checker, captions)
    original_vectors = (
        _embed_all(similarity, captions) if similarity is not None else None
    )

    results: Dict[str, Any] = {}
    skipped: Dict[str, Any] = {}
    for name in strategies:
        available, reason, info = _strategy_availability(name)
        if not available:
            skipped[name] = {
                "strategy": name,
                "skipped": True,
                "skip_reason": reason,
                "skipped_cases": len(captions),
                "backend_info": info,
            }
            print(f"Skipping strategy {name!r}: {reason}")
            continue
        if args.warmup:
            nexttext.debias(captions[: args.warmup], strategy=name)
        print(f"Evaluating strategy {name!r} on {len(captions)} captions...")
        started = time.perf_counter()
        rewritten = nexttext.debias(captions, strategy=name)
        rewrite_seconds = time.perf_counter() - started
        results[name] = _score(
            captions,
            rewritten,
            baseline,
            checker,
            strategy=name,
            rewrite_seconds=rewrite_seconds,
            similarity=similarity,
            original_vectors=original_vectors,
            similarity_info=similarity_info,
        )

    report = {
        "schema": SCHEMA,
        "nexttext_version": nexttext.__version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "profile": args.profile_name,
        "environment": _environment_info(),
        "provenance": provenance,
        "sample_size": len(captions),
        "rewrite_backends": _rewrite_backends_info(
            strategies, skipped, results
        ),
        "fluency_backend": checker_info,
        "similarity_backend": similarity_info,
        "measurement": {
            "warmup_captions": args.warmup,
            "timing": "rewrite wall-clock after warm-up",
            "determinism": "SHA-256 of newline-joined outputs",
            "edit_correctness": (
                "not measured here; run tools/eval_labeled.py for labeled "
                "sentence-pair edit correctness"
            ),
            "language_tool": (
                "fluency proxy only, reported separately from edit correctness"
            ),
        },
        "strategies": results,
        "skipped_strategies": skipped,
    }

    if checker is not None:
        checker.close()

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote {output_path}")

    print(_summary_text(report))

    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(_render_markdown(report), encoding="utf-8")
        print(f"Wrote {report_path}")

    failures = _check_expectations(report, args.expected)
    if failures:
        for failure in failures:
            print(f"profile expectation failed: {failure}", file=sys.stderr)
        return 3
    if args.expected:
        print("Profile expectations satisfied.")
    return 0


def _parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    """Parse CLI arguments with an optional profile supplying parser defaults."""

    parser = _build_parser()
    raw_args = list(argv) if argv is not None else sys.argv[1:]
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument("--profile")
    known, _ = pre_parser.parse_known_args(raw_args)
    expected: Dict[str, Any] = {}
    profile_name: Optional[str] = None
    if known.profile:
        profile_data, settings = _load_profile(known.profile)
        if "captions_file" in settings:
            raw_captions = Path(settings["captions_file"])
            if not raw_captions.is_absolute() and not raw_captions.exists():
                candidate = ROOT / raw_captions
                if candidate.exists():
                    settings = dict(settings)
                    settings["captions_file"] = str(candidate)
        if any(
            item == "--strategy" or item.startswith("--strategy=")
            for item in raw_args
        ):
            settings.pop("strategy", None)
        parser.set_defaults(**settings)
        expected = profile_data.get("expected") or {}
        profile_name = str(
            profile_data.get("name") or Path(known.profile).stem
        )
    args = parser.parse_args(raw_args)
    args.profile_name = profile_name
    args.expected = expected
    return args


def _load_profile(path_text: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Load and validate a JSON benchmark profile."""

    path = Path(path_text)
    if not path.exists():
        raise FileNotFoundError(f"benchmark profile not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    schema = data.get("schema")
    if schema is not None and schema != PROFILE_SCHEMA:
        raise ValueError(
            f"{path} has unsupported profile schema {schema!r}; "
            f"expected {PROFILE_SCHEMA!r}"
        )
    settings = data.get("settings")
    if not isinstance(settings, dict):
        raise ValueError(f"{path} must contain a 'settings' object")
    unknown = sorted(set(settings) - _PROFILE_SETTINGS)
    if unknown:
        raise ValueError(
            f"{path} contains unknown settings: {', '.join(unknown)}"
        )
    strategy = settings.get("strategy")
    if strategy is not None and (
        not isinstance(strategy, list)
        or not strategy
        or not all(isinstance(item, str) for item in strategy)
    ):
        raise ValueError(f"{path} 'strategy' must be a non-empty list of names")
    expected = data.get("expected") or {}
    if not isinstance(expected, dict):
        raise ValueError(f"{path} 'expected' must be an object")
    return data, settings


def _check_expectations(
    report: Dict[str, Any],
    expected: Dict[str, Any],
) -> List[str]:
    """Compare a report with a profile's expected deterministic outputs."""

    failures: List[str] = []
    if not expected:
        return failures
    if "sample_size" in expected and report.get("sample_size") != expected["sample_size"]:
        failures.append(
            f"sample_size: expected {expected['sample_size']}, "
            f"got {report.get('sample_size')}"
        )
    for name, wanted in (expected.get("strategies") or {}).items():
        actual = report.get("strategies", {}).get(name)
        if actual is None:
            failures.append(f"strategy {name!r}: missing or skipped")
            continue
        if "changed_captions" in wanted and (
            actual.get("changed_captions") != wanted["changed_captions"]
        ):
            failures.append(
                f"{name}.changed_captions: expected "
                f"{wanted['changed_captions']}, got {actual.get('changed_captions')}"
            )
        if "changed_rate" in wanted:
            value = actual.get("changed_rate")
            if value is None or abs(value - wanted["changed_rate"]) > 1e-9:
                failures.append(
                    f"{name}.changed_rate: expected {wanted['changed_rate']}, "
                    f"got {value}"
                )
        sha = actual.get("outputs_sha256")
        if "outputs_sha256" in wanted:
            prefix = str(wanted["outputs_sha256"])
            if not isinstance(sha, str) or not sha.startswith(prefix):
                failures.append(
                    f"{name}.outputs_sha256: expected prefix {prefix}, "
                    f"got {sha}"
                )
        if "outputs_sha256_prefix" in wanted:
            prefix = str(wanted["outputs_sha256_prefix"])
            if not isinstance(sha, str) or not sha.startswith(prefix):
                failures.append(
                    f"{name}.outputs_sha256: expected prefix {prefix}, "
                    f"got {sha}"
                )
        fluency = actual.get("fluency_checks", {}).get("languagetool", {})
        if "grammar_checked" in wanted and (
            fluency.get("checked") != wanted["grammar_checked"]
        ):
            failures.append(
                f"{name}.grammar_checked: expected {wanted['grammar_checked']}, "
                f"got {fluency.get('checked')}"
            )
    return failures


def _environment_info() -> Dict[str, Any]:
    """Return interpreter and package environment details."""

    return {
        "nexttext": nexttext.__version__,
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
    }


def _rewrite_backends_info(
    strategies: Sequence[str],
    skipped: Dict[str, Any],
    results: Dict[str, Any],
) -> Dict[str, Any]:
    """Describe the rewrite backends requested by this benchmark run."""

    from nexttext import nlp, semantic

    probe_nlp = "nlp" in strategies or "semantic" in strategies
    probe_semantic = "semantic" in strategies
    info: Dict[str, Any] = {
        "default": {
            "backend": "lexical",
            "strategy": "default",
            "version": nexttext.__version__,
            "available": True,
        },
        "nlp": nlp.backend_info(probe=probe_nlp),
        "semantic": semantic.backend_info(probe=probe_semantic),
    }
    for name in strategies:
        if name in skipped:
            info.setdefault(name, {})["skipped"] = True
            info[name]["skip_reason"] = skipped[name]["skip_reason"]
        elif name in results:
            info.setdefault(name, {})["ran"] = True
    return info


def _strategy_availability(
    name: str,
) -> Tuple[bool, Optional[str], Dict[str, Any]]:
    """Return whether a requested rewrite strategy can run without fallback."""

    from nexttext import nlp, semantic

    if name in {"default", "contextual"}:
        return True, None, {
            "backend": "lexical",
            "strategy": name,
            "version": nexttext.__version__,
            "available": True,
        }
    if name == "nlp":
        info = nlp.backend_info(probe=True)
        return bool(info.get("available")), info.get("skip_reason"), info
    if name == "semantic":
        info = semantic.backend_info(probe=True)
        return bool(info.get("available")), info.get("skip_reason"), info
    return True, None, {"strategy": name, "available": True}


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""

    parser = argparse.ArgumentParser(
        description="Benchmark nexttext debias on MS-COCO captions.",
    )
    parser.add_argument(
        "--profile",
        help=(
            "JSON benchmark profile supplying parser defaults and expected "
            "outputs (explicit CLI flags override profile settings)"
        ),
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=1000,
        help="number of person-related captions to evaluate (default: 1000)",
    )
    parser.add_argument(
        "--captions-file",
        help="checked-in JSON/JSONL caption sample; skips network access",
    )
    parser.add_argument(
        "--cache-dir",
        default=str(ROOT / "benchmarks" / "cache"),
        help="directory for the cached caption sample",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="ignore the cache and stream a fresh sample",
    )
    parser.add_argument(
        "--dataset",
        default="jxie/coco_captions",
        help="Hugging Face dataset id (default: jxie/coco_captions)",
    )
    parser.add_argument(
        "--split",
        default="train",
        help="dataset split (default: train)",
    )
    parser.add_argument(
        "--strategy",
        action="append",
        help="strategy to evaluate; may be repeated (default: default and nlp)",
    )
    parser.add_argument(
        "--grammar",
        choices=["local", "public", "off"],
        default="local",
        help="LanguageTool backend (default: local)",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=0,
        help=(
            "run each strategy on this many captions before timing "
            "(default: 0)"
        ),
    )
    parser.add_argument(
        "--similarity",
        choices=["fastembed", "off"],
        default="off",
        help="optional embedding-similarity metric (default: off)",
    )
    parser.add_argument(
        "--similarity-model",
        default="sentence-transformers/all-MiniLM-L6-v2",
        help=(
            "fastembed model used for the similarity metric "
            "(default: sentence-transformers/all-MiniLM-L6-v2)"
        ),
    )
    parser.add_argument(
        "--output",
        help="write the machine-readable JSON report to this path",
    )
    parser.add_argument(
        "--report",
        help="write a Markdown summary to this path",
    )
    return parser


def _load_captions(
    args: argparse.Namespace,
) -> Tuple[List[str], Dict[str, Any]]:
    """Load captions from a fixture, the cache, or the dataset."""

    if args.captions_file:
        captions, provenance = _read_captions_file(Path(args.captions_file))
        return captions, provenance

    cache_path = (
        Path(args.cache_dir) / f"coco_captions_{args.sample_size}.json"
    )
    if cache_path.exists() and not args.refresh:
        captions, provenance = _read_captions_file(cache_path)
        provenance["cache_path"] = str(cache_path)
        provenance["cache_hit"] = True
        return captions, provenance

    captions, provenance = _fetch_captions(
        dataset_name=args.dataset,
        split=args.split,
        sample_size=args.sample_size,
    )
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(
            {"provenance": provenance, "captions": captions},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    provenance["cache_path"] = str(cache_path)
    provenance["cache_hit"] = False
    return captions, provenance


def _read_captions_file(
    path: Path,
) -> Tuple[List[str], Dict[str, Any]]:
    """Read captions and provenance from a JSON or JSONL file."""

    if not path.exists():
        raise FileNotFoundError(f"caption file not found: {path}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
        provenance = {"source": str(path), "format": "jsonl"}
        captions = [
            caption
            for record in records
            for caption in [record.get("caption")]
            if isinstance(caption, str)
        ]
        return captions, provenance

    data = json.loads(text)
    if isinstance(data, list):
        captions = [
            item["caption"] if isinstance(item, dict) else str(item)
            for item in data
        ]
        return captions, {"source": str(path), "format": "json-list"}
    if not isinstance(data, dict) or not isinstance(data.get("captions"), list):
        raise ValueError(f"{path} must contain a 'captions' list or a JSON list")
    provenance = dict(data.get("provenance") or {})
    provenance.setdefault("source", str(path))
    return [str(caption) for caption in data["captions"]], provenance


def _fetch_captions(
    *,
    dataset_name: str,
    split: str,
    sample_size: int,
) -> Tuple[List[str], Dict[str, Any]]:
    """Stream person-related captions from the dataset."""

    try:
        import datasets as ds
    except ImportError as exc:
        raise ImportError(
            "fetching COCO requires the benchmark extra: "
            'pip install -e ".[benchmark]"'
        ) from exc

    print(f"Streaming {dataset_name} ({split}) for {sample_size} captions...")
    dataset = ds.load_dataset(dataset_name, split=split, streaming=True)
    captions: List[str] = []
    for example in dataset:
        caption = example.get("caption")
        if not isinstance(caption, str):
            continue
        lowered = caption.lower()
        if not any(keyword in lowered for keyword in PERSON_KEYWORDS):
            continue
        captions.append(caption)
        if len(captions) >= sample_size:
            break

    provenance = {
        "dataset": dataset_name,
        "split": split,
        "filter": "person keywords: " + ", ".join(PERSON_KEYWORDS),
        "requested_size": sample_size,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "datasets_version": getattr(ds, "__version__", "unknown"),
        "selection": "first matching captions in streaming order",
        "reproduce": (
            f"python tools/benchmark_coco.py --sample-size {sample_size} "
            f"--dataset {dataset_name} --split {split}"
        ),
    }
    return captions, provenance


def _build_checker(
    backend: str,
) -> Tuple[Optional[Any], Dict[str, Any]]:
    """Create a LanguageTool checker and describe it."""

    if backend == "off":
        return None, {
            "backend": "off",
            "checked": False,
            "language_tool_python_version": None,
            "language_tool_version": None,
            "java_version": None,
        }

    try:
        import language_tool_python
    except ImportError as exc:
        raise ImportError(
            "LanguageTool requires the benchmark extra: "
            'pip install -e ".[benchmark]"'
        ) from exc

    try:
        if backend == "public":
            tool = language_tool_python.LanguageToolPublicAPI("en-US")
            info = {
                "backend": "public-api",
                "language": "en-US",
                "checked": True,
                "language_tool_python_version": _distribution_version(
                    "language-tool-python"
                ),
                "language_tool_version": None,
                "java_version": _java_version(),
            }
        else:
            tool = language_tool_python.LanguageTool("en-US")
            info = {
                "backend": "local",
                "language": "en-US",
                "checked": True,
                "language_tool_python_version": _distribution_version(
                    "language-tool-python"
                ),
                "language_tool_version": _language_tool_version(tool),
                "java_version": _java_version(),
            }
    except Exception as exc:  # pragma: no cover - depends on Java/network
        raise RuntimeError(
            "LanguageTool could not start. Enable the 'local' backend with "
            "Java installed, use '--grammar public', or '--grammar off'. "
            f"Original error: {exc}"
        ) from exc
    return tool, info


def _distribution_version(name: str) -> Optional[str]:
    """Return an installed distribution version, or ``None`` if absent."""

    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _language_tool_version(tool: Any) -> Optional[str]:
    """Best-effort lookup of the LanguageTool server version."""

    for attr in ("language_tool_download_version", "version", "_version"):
        value = getattr(tool, attr, None)
        if callable(value):
            try:
                value = value()
            except Exception:  # pragma: no cover - backend-dependent
                value = None
        if isinstance(value, str) and value:
            return value
    return None


def _java_version() -> Optional[str]:
    """Return the Java runtime version string when Java is on PATH."""

    try:
        completed = subprocess.run(
            ["java", "-version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    output = (completed.stderr or completed.stdout or "").strip()
    if not output:
        return None
    first_line = output.splitlines()[0].strip()
    return first_line or None


def _build_similarity(
    backend: str,
    model_name: str,
) -> Tuple[Optional[Any], Dict[str, Any]]:
    """Create an optional embedding model for semantic-similarity metrics."""

    if backend == "off":
        return None, {"backend": "off"}

    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise ImportError(
            "embedding similarity requires the optional fastembed package: "
            "pip install fastembed"
        ) from exc

    try:
        embedder = TextEmbedding(model_name=model_name)
    except Exception as exc:  # pragma: no cover - model download/runtime
        raise RuntimeError(
            f"embedding model {model_name!r} could not be loaded: {exc}"
        ) from exc

    return embedder, {
        "backend": "fastembed",
        "model": model_name,
        "fastembed_version": _distribution_version("fastembed") or "unknown",
        "onnxruntime_version": _distribution_version("onnxruntime"),
        "selector_revision": _similarity_revision(embedder),
    }


def _similarity_revision(embedder: Any) -> Optional[str]:
    """Best-effort lookup of the embedding model snapshot identifier."""

    model = getattr(embedder, "model", None) or getattr(embedder, "_model", None)
    for candidate in (embedder, model):
        if candidate is None:
            continue
        for attr in ("_model_dir", "_model_path"):
            value = getattr(candidate, attr, None)
            if not value:
                continue
            parts = str(value).replace("\\", "/").rstrip("/").split("/")
            for part in reversed(parts):
                if len(part) == 40 and all(
                    character in "0123456789abcdef" for character in part.lower()
                ):
                    return part
    return None


def _embed_all(embedder: Any, texts: Sequence[str]) -> List[List[float]]:
    """Embed every text once so each strategy reuses the original vectors."""

    return [
        [float(value) for value in vector]
        for vector in embedder.embed(list(texts))
    ]


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Return the cosine similarity of two equal-length vectors."""

    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def _check_all(checker: Optional[Any], texts: Sequence[str]) -> List[int]:
    """Return the LanguageTool match count for each text."""

    if checker is None:
        return [0 for _ in texts]
    counts: List[int] = []
    for index, text in enumerate(texts, start=1):
        counts.append(len(checker.check(text)))
        if index % 100 == 0:
            print(f"  checked {index}/{len(texts)}")
    return counts


def _score(
    original: Sequence[str],
    rewritten: Sequence[str],
    baseline: Sequence[int],
    checker: Optional[Any],
    *,
    strategy: str,
    rewrite_seconds: float = 0.0,
    similarity: Optional[Any] = None,
    original_vectors: Optional[Sequence[Sequence[float]]] = None,
    similarity_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compare rewritten captions with the original captions."""

    after = _check_all(checker, rewritten)
    introduced_captions = 0
    introduced_errors = 0
    resolved_errors = 0
    changed_captions = 0
    examples: List[Dict[str, Any]] = []

    for index, (source, target, before_count, after_count) in enumerate(
        zip(original, rewritten, baseline, after)
    ):
        if source != target:
            changed_captions += 1
        if after_count > before_count:
            introduced_captions += 1
            introduced_errors += after_count - before_count
            if len(examples) < 5:
                examples.append(
                    {
                        "index": index,
                        "original": source,
                        "rewritten": target,
                        "errors_before": before_count,
                        "errors_after": after_count,
                    }
                )
        elif before_count > after_count:
            resolved_errors += before_count - after_count

    size = len(original) or 1
    baseline_with_errors = sum(1 for count in baseline if count)
    result = {
        "strategy": strategy,
        "skipped": False,
        "changed_captions": changed_captions,
        "changed_rate": changed_captions / size,
        "rewrite_seconds": rewrite_seconds,
        "milliseconds_per_caption": (
            rewrite_seconds * 1000.0 / size if rewrite_seconds else None
        ),
        "outputs_sha256": hashlib.sha256(
            "\n".join(rewritten).encode("utf-8")
        ).hexdigest(),
        "fluency_checks": {
            "languagetool": {
                "backend": "off" if checker is None else "language-tool",
                "checked": checker is not None,
                "note": (
                    "LanguageTool is a fluency/grammar proxy only; these "
                    "counts are not edit correctness."
                ),
                "baseline_captions_with_errors": baseline_with_errors,
                "baseline_error_rate": baseline_with_errors / size,
                "introduced_captions": introduced_captions,
                "introduced_error_rate": introduced_captions / size,
                "introduced_matches": introduced_errors,
                "resolved_matches": resolved_errors,
                "net_match_change": introduced_errors - resolved_errors,
                "examples": examples,
            }
        },
    }

    if (
        similarity is not None
        and original_vectors is not None
        and similarity_info is not None
    ):
        rewritten_vectors = _embed_all(similarity, rewritten)
        scores = [
            _cosine(left, right)
            for left, right in zip(original_vectors, rewritten_vectors)
        ]
        result["semantic_similarity"] = {
            "backend": similarity_info.get("backend"),
            "model": similarity_info.get("model"),
            "mean": sum(scores) / len(scores) if scores else None,
            "min": min(scores) if scores else None,
            "max": max(scores) if scores else None,
        }
    else:
        result["semantic_similarity"] = None

    return result


def _summary_text(report: Dict[str, Any]) -> str:
    """Render a short human-readable summary."""

    lines = [
        f"nexttext {report['nexttext_version']} benchmark",
        f"captions: {report['sample_size']}",
        f"profile: {report.get('profile') or 'none'}",
        f"fluency backend (LanguageTool proxy, not edit correctness): "
        f"{report['fluency_backend']['backend']}",
        "",
        "strategy      changed   LT-introduced   net-LT-change   ms/caption",
    ]
    for name, result in report["strategies"].items():
        fluency = result["fluency_checks"]["languagetool"]
        milliseconds = result.get("milliseconds_per_caption")
        timing = f"{milliseconds:.1f}" if milliseconds is not None else "n/a"
        lines.append(
            f"{name:<12} {result['changed_captions']:>7} "
            f"{fluency['introduced_captions']:>15} "
            f"{fluency['net_match_change']:>15} "
            f"{timing:>11}"
        )
    for name, skipped in report.get("skipped_strategies", {}).items():
        lines.append(
            f"{name:<12} skipped ({skipped['skipped_cases']} cases): "
            f"{skipped['skip_reason']}"
        )
    return "\n".join(lines)


def _render_markdown(report: Dict[str, Any]) -> str:
    """Render a Markdown report body from a benchmark result."""

    provenance = report["provenance"]
    environment = report.get("environment", {})
    lines = [
        f"# nexttext {report['nexttext_version']} benchmark",
        "",
        f"Generated: `{report['generated_at']}`",
        "",
        "## Configuration",
        "",
        f"- Profile: `{report.get('profile') or 'none'}`",
        f"- Captions: {report['sample_size']}",
        f"- Dataset: `{provenance.get('dataset', 'checked-in sample')}`",
        f"- Split: `{provenance.get('split', 'n/a')}`",
        f"- Selection: {provenance.get('selection', 'n/a')}",
        f"- Python: `{environment.get('python', 'unknown')}`",
        f"- Fluency backend (LanguageTool proxy): "
        f"`{report['fluency_backend']['backend']}`",
        f"- LanguageTool version: "
        f"`{report['fluency_backend'].get('language_tool_version')}`",
        f"- LanguageTool Python package: "
        f"`{report['fluency_backend'].get('language_tool_python_version')}`",
        f"- Java: `{report['fluency_backend'].get('java_version')}`",
        f"- Warm-up captions: {report.get('measurement', {}).get('warmup_captions', 0)}",
        "",
        "## Rewrite output and cost",
        "",
        "| Strategy | Changed | Rewrite seconds | ms/caption | Output SHA-256 |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for name, result in report["strategies"].items():
        milliseconds = result.get("milliseconds_per_caption")
        timing = f"{milliseconds:.2f}" if milliseconds is not None else "n/a"
        lines.append(
            f"| {name} | {result['changed_captions']} | "
            f"{result.get('rewrite_seconds', 0.0):.2f} | "
            f"{timing} | `{result['outputs_sha256'][:16]}` |"
        )
    if report.get("skipped_strategies"):
        lines.extend(
            [
                "",
                "### Skipped strategies",
                "",
                "| Strategy | Skipped cases | Reason |",
                "| --- | ---: | --- |",
            ]
        )
        for name, skipped in report["skipped_strategies"].items():
            lines.append(
                f"| {name} | {skipped['skipped_cases']} | "
                f"{skipped['skip_reason']} |"
            )
    lines.extend(
        [
            "",
            "## LanguageTool fluency check (separate from edit correctness)",
            "",
            "LanguageTool matches are a coarse fluency proxy. They are not a "
            "measure of edit correctness, bias removal, or meaning preservation, "
            "and `themself` is flagged even though it is intentional. Labeled "
            "edit correctness is evaluated separately by "
            "`tools/eval_labeled.py`.",
            "",
            "| Strategy | LT checked | Baseline captions with matches | "
            "Introduced matches (captions) | Resolved matches | Net match change |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for name, result in report["strategies"].items():
        fluency = result["fluency_checks"]["languagetool"]
        lines.append(
            f"| {name} | {fluency['checked']} | "
            f"{fluency['baseline_captions_with_errors']} | "
            f"{fluency['introduced_matches']} "
            f"({fluency['introduced_captions']}) | "
            f"{fluency['resolved_matches']} | {fluency['net_match_change']} |"
        )

    if report.get("similarity_backend", {}).get("backend") == "fastembed":
        model = report["similarity_backend"]["model"]
        lines.extend(
            [
                "",
                f"## Semantic similarity (`{model}`)",
                "",
                "| Strategy | Mean cosine | Min | Max |",
                "| --- | ---: | ---: | ---: |",
            ]
        )
        for name, result in report["strategies"].items():
            stats = result.get("semantic_similarity")
            if not stats:
                continue
            lines.append(
                f"| {name} | {stats['mean']:.4f} | {stats['min']:.4f} | "
                f"{stats['max']:.4f} |"
            )
        lines.extend(
            [
                "",
                "Cosine similarity is computed with a separate embedding model from "
                "the one used by the experimental selector, to reduce circularity. "
                "It is a coarse proxy for topical overlap, not a measure of meaning "
                "preservation.",
            ]
        )

    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ImportError, RuntimeError, ValueError, FileNotFoundError) as error:
        print(f"benchmark error: {error}", file=sys.stderr)
        raise SystemExit(2)
