# Changelog

## Unreleased
- Lock the lightweight dev/test environment with `uv.lock` and a hash-pinned
  `requirements-dev.txt` export consumed by CI; add a separate pinned heavy
  `requirements-benchmark.txt` for optional backends and benchmarks, including
  the `en_core_web_sm` 3.8.0 model wheel. The default install and CI remain
  free of spaCy, fastembed, LanguageTool, datasets, and Java.
- Add a consumed default offline benchmark profile
  (`benchmarks/profiles/default-offline.json`) with `--profile` support and
  deterministic expectation checks in `tools/benchmark_coco.py`, plus a
  stdlib-only CI job and a tested non-root lightweight `Dockerfile` that runs
  the profile and asserts optional backends are absent.
- Move LanguageTool metrics into a separate `fluency_checks.languagetool`
  section and report model/backend versions; add `backend_info()` helpers to
  the spaCy and semantic modules.
- Add labeled sentence pairs covering edit, leave-unchanged, proper-noun, and
  ambiguous cases, `tools/eval_labeled.py` with explicit backend probing and
  skipped-case reporting, and `tools/measure_install_size.py` for separate
  install-size measurements. Reviewer expectations are judgments, not ground
  truth, and LanguageTool is not used for edit correctness.
- Add a static documentation site built in CI and deployed to
  `https://nexttext.livive.net/docs/`, with API reference, cookbook,
  limitations, intended-use, theory, benchmark, and contribution pages sourced
  from the repository docs.
- Keep the pinned interactive demo at the custom-domain root, add SEO metadata,
  sitemap/robots discovery, and accessibility landmarks, and deploy Pages only
  after the main CI workflow succeeds.

## v0.4.0 - 2026-10-20
- Add `docs/theoretical_background.md`, covering the types of bias the library
  can and cannot address, the limits of lexical replacement, the meaning of
  "neutral", and the ethics of controlled stereotype injection, with citations.
- Adopt one product statement across the README, docs, and demo: a lightweight
  toolkit for neutralizing text and generating controlled bias for testing AI
  pipelines.
- Add `inject_bias` as the explicit test-oriented public API name and keep
  `rebias` as the backward-compatible alias; document the safety and misuse
  boundaries.
- Add an experimental `semantic` strategy behind the optional
  `nexttext[semantic]` extra. It selects neutral synonym variants with a local
  embedding model and is not part of the default path.
- Extend the benchmark harness with rewrite timing, output hashes, and an
  optional independent embedding-similarity metric; publish the 0.4.0 COCO and
  hard-case results and the `docs/decisions/advanced-backends.md` memo.
- Keep the default path zero-runtime-dependency, Python 3.9-3.13 support, and
  the existing package name and API shapes.

## v0.3.0 - 2026-10-20
- Add a named strategy registry with `default`, `contextual`, and optional
  `nlp` strategies; `debias` and `rebias` remain backward compatible.
- Add the optional `nexttext[nlp]` spaCy backend for possessive/object `her`,
  subject-verb agreement, and proper-noun exclusion, with automatic fallback
  to the zero-dependency lexical path.
- Add structured `DebiasResult` objects, per-rule confidence, `with_confidence`
  output, and `flag_only` review annotations.
- Add JSON/YAML lexicon overrides, locale selection, and neopronoun mappings.
- Add a zero-dependency CLI (`nexttext debias`, `nexttext inject-bias`, JSONL)
  plus pandas and Hugging Face Datasets helpers.
- Add a reproducible COCO + LanguageTool benchmark, a checked-in offline
  sample, Hypothesis property tests, and `docs/benchmarks/0.3.0.md`.
- Keep the default path zero-runtime-dependency and Python 3.9-3.13 support.

## v0.2.0 - 2026-10-20
- Fix phrase precedence, casing, contractions, and possessive `her` handling;
  add mixed-case and proper-noun regression coverage.
- Make README examples test-verified and document intended use, non-goals, and
  remaining limitations.
- Correct packaging metadata, ship the license in both distributions, remove
  dead modules, and collapse the duplicate Pages workflows into one.
- Add a dedicated CI workflow covering Python 3.9 through 3.13 with pytest,
  ruff, mypy, build, and `twine check`.
- Add a release workflow that builds once, publishes to TestPyPI first, and
  verifies a clean install before publishing to PyPI.
- Pin the browser demo to the `v0.2.0` release tag and show before/after diffs
  with the rule that fired.
- Add CI, coverage, and supported-Python badges generated from real workflow
  data.

## v0.1.0 - 2025-09-29
- Initial release featuring gender-neutralization via `debias` and optional context-aware `rebias` strategies.
- Includes associative keyword analysis through `get_dominant_gender_from_text`.
- Provides command-line friendly packaging setup.
