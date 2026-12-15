#!/usr/bin/env python3
"""Measure installed package sizes for nexttext's lightweight and optional stacks.

The default ``nexttext`` install has zero runtime dependencies.  Optional
backends add packages and model artifacts; this script reports those footprints
separately from edit correctness and latency so environments can be compared
with the same command.

Examples:
    python tools/measure_install_size.py
    python tools/measure_install_size.py --output /tmp/install-size.json
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

TRACKED_PACKAGES = (
    "nexttext",
    "spacy",
    "en-core-web-sm",
    "fastembed",
    "onnxruntime",
    "language-tool-python",
    "datasets",
    "numpy",
    "tokenizers",
)

_TRACKED_CACHE_ENV = (
    ("FASTEMBED_CACHE_PATH", "fastembed"),
    ("HF_HOME", "huggingface"),
    ("HF_HUB_CACHE", "huggingface-hub"),
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the install-size measurement and return an exit code."""

    parser = argparse.ArgumentParser(
        description="Measure installed package and model-cache sizes for nexttext.",
    )
    parser.add_argument(
        "--output",
        help="write the JSON report to this path instead of stdout",
    )
    parser.add_argument(
        "--package",
        action="append",
        dest="packages",
        help="additional distribution name to measure; may be repeated",
    )
    args = parser.parse_args(argv)
    report = measure_install_size(extra_packages=args.packages or [])
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        print(f"Wrote {output}")
    else:
        sys.stdout.write(text)
    return 0


def measure_install_size(
    extra_packages: Iterable[str] = (),
) -> Dict[str, Any]:
    """Return a JSON-serializable install-size report for the current env."""

    names: List[str] = list(TRACKED_PACKAGES)
    for name in extra_packages:
        if name not in names:
            names.append(name)
    packages: Dict[str, Any] = {}
    package_total = 0
    for name in names:
        info = _distribution_info(name)
        packages[name] = info
        package_total += int(info.get("installed_bytes") or 0)
    caches = _model_cache_sizes()
    cache_total = sum(
        int(entry.get("bytes") or 0) for entry in caches.values()
    )
    return {
        "schema": "nexttext.install_size.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "executable": sys.executable,
            "virtual_environment": sys.prefix != sys.base_prefix,
        },
        "packages": packages,
        "package_total_bytes": package_total,
        "model_caches": caches,
        "model_cache_total_bytes": cache_total,
        "total_bytes": package_total + cache_total,
        "notes": [
            "Package sizes count installed distribution files reported by "
            "importlib.metadata; editable installs may report only metadata.",
            "Model caches include configured fastembed/Hugging Face caches and "
            "the default language_tool_python cache when present.",
            "Sizes depend on platform, Python version, and whether models were "
            "downloaded; report them separately from correctness.",
        ],
    }


def _distribution_info(name: str) -> Dict[str, Any]:
    """Return installed/version/size information for one distribution."""

    try:
        distribution = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        return {
            "installed": False,
            "version": None,
            "installed_bytes": 0,
            "files": 0,
        }
    base = Path(distribution.locate_file(""))
    total = 0
    count = 0
    for relative in distribution.files or []:
        candidate = Path(distribution.locate_file(relative))
        try:
            if candidate.is_file():
                total += candidate.stat().st_size
                count += 1
        except OSError:
            continue
    return {
        "installed": True,
        "version": distribution.version,
        "installed_bytes": total,
        "files": count,
        "path": str(base),
    }


def _model_cache_sizes() -> Dict[str, Any]:
    """Return byte sizes for known model cache directories."""

    candidates: Dict[str, Path] = {}
    for env_name, label in _TRACKED_CACHE_ENV:
        value = os.environ.get(env_name)
        if value:
            candidates[label] = Path(value).expanduser()
    home = Path.home()
    defaults = {
        "fastembed": home / ".cache" / "fastembed",
        "huggingface": home / ".cache" / "huggingface" / "hub",
        "language_tool_python": home / ".cache" / "language_tool_python",
    }
    for label, path in defaults.items():
        candidates.setdefault(label, path)
    report: Dict[str, Any] = {}
    for label, path in candidates.items():
        if not path.exists():
            continue
        report[label] = {
            "path": str(path),
            "bytes": _directory_size(path),
        }
    return report


def _directory_size(path: Path) -> int:
    """Return the total size of regular files under ``path`` without loops."""

    total = 0
    for root, _, files in os.walk(path, followlinks=False):
        for filename in files:
            candidate = Path(root) / filename
            try:
                if candidate.is_file() and not candidate.is_symlink():
                    total += candidate.stat().st_size
            except OSError:
                continue
    return total


if __name__ == "__main__":
    raise SystemExit(main())
