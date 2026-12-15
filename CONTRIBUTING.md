# Contributing to nexttext

Thanks for helping improve `nexttext`. This guide covers everything needed to
go from a fresh clone to a reviewed pull request.

By participating you agree to keep discussions respectful and to report
security problems privately as described in [SECURITY.md](SECURITY.md).

## Ground rules

- **Keep the default path zero-dependency.** `debias`, `rebias`, and the CLI
  must work with only the Python standard library. Optional integrations
  (spaCy, pandas, PyYAML, Hugging Face Datasets, LanguageTool) belong behind
  extras in `pyproject.toml` and must fail softly when unavailable.
- **Support Python 3.9 through 3.13.** CI runs every supported version.
- **No behavior changes without tests.** Add or update tests in `tests/` and
  mirror the layout under `src/`.
- **Do not publish packages.** Maintainers own releases. PyPI publishing is
  intentionally deferred; do not add publish steps to pull requests.
- **Do not rewrite `README.md` unless a change is explicitly requested.**
  README examples are executed as tests (`tests/test_readme.py`), so they must
  stay accurate when the public API changes.

## Development setup

Use Python 3.9 or newer. A virtual environment keeps the checkout clean:

```bash
git clone https://github.com/jpeckenpaugh/nexttext.git
cd nexttext
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install --require-hashes -r requirements-dev.txt
python -m pip install --no-build-isolation --no-deps -e .
```

The `[dev]` extra installs the build backend, pytest, coverage, build, twine,
ruff, mypy, Hypothesis, pandas, and PyYAML. The package itself has no runtime
dependencies, and the locked dev environment deliberately excludes spaCy,
fastembed, LanguageTool, datasets, and Java.

### Locked environments

`uv.lock` is the canonical resolution, and the checked-in requirements files are
hash-pinned exports generated from `pyproject.toml` extras:

- `requirements-dev.txt` — the lightweight `dev` extra for tests, lint, type
  checks, and builds.
- `requirements-benchmark.txt` — the heavy `dev,benchmark,nlp,semantic` stack
  for optional-backend evaluation, including the pinned `en_core_web_sm` 3.8.0
  model wheel.
- `requirements-docs.txt` — documentation tooling only.

Do not edit these files by hand. After changing extras in `pyproject.toml`,
regenerate them:

```bash
uv lock
uv export --frozen --extra dev --no-emit-project -o requirements-dev.txt
uv export --frozen --extra dev --extra benchmark --extra nlp --extra semantic \
    --no-emit-project -o requirements-benchmark.txt
```

For the pinned heavy optional-backend environment (only when touching spaCy,
semantic selection, COCO fetching, or LanguageTool), use a separate virtual
environment and the same hash-checked install:

```bash
python -m pip install --require-hashes -r requirements-benchmark.txt
python -m pip install --no-build-isolation --no-deps -e .
```

Keep heavy backends optional. Do not add them to the default install or to the
required lightweight CI path.

Individual extras remain available for focused work:

```bash
python -m pip install -e ".[nlp]"        # spaCy strategy (+ pinned model wheel)
python -m pip install -e ".[yaml]"       # YAML lexicons
python -m pip install -e ".[pandas]"     # pandas accessor
python -m pip install -e ".[hf]"         # Hugging Face Datasets helper
python -m pip install -e ".[benchmark]"  # COCO + LanguageTool benchmark
```

## Everyday commands

Run these from the repository root with the virtual environment active.

| Task | Command |
| --- | --- |
| Test suite | `python -m pytest -q` |
| Tests with coverage | `python -m pytest --cov=nexttext --cov-report=term` |
| Lint | `python -m ruff check .` |
| Types | `python -m mypy` |
| Build distributions | `python -m build` |
| Validate distributions | `python -m twine check dist/*` |
| Offline benchmark profile | `python tools/benchmark_coco.py --profile benchmarks/profiles/default-offline.json` |
| Labeled evaluation | `python tools/eval_labeled.py --strategies default nlp semantic` |
| Install-size inventory | `python tools/measure_install_size.py --output build/install-size.json` |

These are the same lightweight checks CI runs. Fix failures locally before
opening a pull request. The offline profile is stdlib-only and fails with exit
code 3 when deterministic outputs (sample size, changed count, or output
SHA-256) drift; timings are reported but never compared.

### Tests

```bash
python -m pytest -q
```

Use markers or a path to narrow the run, for example
`python -m pytest tests/test_core.py -q`. New tests should be deterministic and
must not require network access. The checked-in caption fixture supports
offline benchmark tests.

### Linting and typing

```bash
python -m ruff check .
python -m mypy
```

Configuration lives in `pyproject.toml`. Ruff enforces the selected `E`, `F`,
and `I` rules with an 88-character line length. mypy checks `src/` and requires
typed function definitions. Add narrow ignores only when an optional dependency
has no type information.

### Packaging checks

```bash
python -m build
python -m twine check dist/*
```

The build must produce both an sdist and a wheel without warnings from
`twine check`. Do not commit `dist/`; it is ignored.

### Benchmark and labeled evaluation

The default offline profile reproduces the default lexical path on the
checked-in 250-caption COCO sample with no network, Java, spaCy, or embeddings:

```bash
python tools/benchmark_coco.py \
    --profile benchmarks/profiles/default-offline.json \
    --output build/benchmark-profile/default-offline.json \
    --report build/benchmark-profile/default-offline.md
```

A profile is a JSON file with `settings` supplying parser defaults and
`expected` deterministic outputs. Explicit CLI flags override profile
settings. The harness reports rewrite output, cost, and determinism separately
from `fluency_checks.languagetool`; LanguageTool metrics are a fluency proxy,
not edit correctness. Optional strategies that are unavailable are recorded
under `skipped_strategies` with a reason and case count instead of being scored
through runtime fallback.

Labeled sentence pairs in `tests/fixtures/labeled_pairs.json` cover edit,
leave-unchanged, and ambiguous cases. Expected outputs and rationales are
reviewer judgments, not ground truth. Run the identical pairs through the
default, spaCy, and semantic paths with:

```bash
# Lightweight environment: optional backends are reported as skipped.
python tools/eval_labeled.py --strategies default nlp semantic \
    --output build/benchmark-profile/labeled-eval.json

# Heavy optional-backend environment: require every backend to run.
python tools/eval_labeled.py --require-all \
    --output build/optional-eval/labeled-eval.json
```

The report separates correct edits, unwanted edits, missed edits, correct
unchanged cases, unscored ambiguous cases, latency, backend versions (spaCy and
model, fastembed/onnxruntime, selector revision, LanguageTool/Java), and an
install-size inventory from `tools/measure_install_size.py`.

The lightweight container builds the package only, runs the default offline
profile, and asserts spaCy, fastembed, and LanguageTool are absent:

```bash
docker build -t nexttext-light .
docker run --rm nexttext-light
```

For the full COCO + LanguageTool benchmark, use the pinned heavy environment in
a separate virtual environment. Local LanguageTool requires Java; the manual
`Optional backend evaluation` workflow runs this path on demand.

```bash
python tools/benchmark_coco.py --sample-size 1000 \
    --strategy default --strategy nlp \
    --grammar local \
    --output benchmarks/results/0.3.0.json
```

Commit updated results only when the change intentionally affects benchmark
numbers, and mention the command and environment in the pull request.

## Branch and pull request workflow

1. Fork the repository (or create a branch if you have write access).
2. Branch from the latest `main`: `git switch -c fix/short-description`.
3. Keep each pull request focused on one change. Separate refactors from
   behavior changes when practical.
4. Add tests and update documentation that the change makes stale.
5. Run the commands above until they pass.
6. Push your branch and open a pull request against `main`.

Use a clear title and describe:

- what changed and why;
- the user-visible behavior, if any;
- the commands you ran and their results;
- any follow-up work or known limitations.

### Required checks

`main` is protected. A pull request cannot merge until all required CI jobs
pass:

- `test (3.9)`
- `test (3.10)`
- `test (3.11)`
- `test (3.12)`
- `test (3.13)`

Each `test` job installs the hash-pinned `requirements-dev.txt`, then runs
pytest, ruff, mypy, `python -m build`, and `twine check`. Two lightweight jobs
run alongside the matrix: `Benchmark profile (offline)` reproduces
`benchmarks/profiles/default-offline.json` and runs the default labeled
evaluation, and `Lightweight container` builds `Dockerfile`, runs the profile,
and asserts optional backends are absent. They are stdlib-only and do not
download models. The `Optional backend evaluation` workflow is manual only.
The `Update badges` job only runs on pushes to `main` and is not a pull-request
gate. Re-run a failed job after pushing a fix; do not disable or rename
existing checks.

### Documentation and changelog

- Update the relevant files under `docs/` when behavior or usage changes.
- Add a `CHANGELOG.md` entry under an upcoming version heading for
  user-visible changes. Release notes are generated from that file, so keep
  entries short and user-facing.
- Keep code examples executable and, where practical, covered by tests.

## Reporting bugs and requesting features

Use the issue templates under `.github/ISSUE_TEMPLATE/`. Include a minimal
reproduction, the `nexttext` version, Python version, and the strategy you
used. Remove secrets, private data, and credentials from logs and samples.

For security vulnerabilities, follow [SECURITY.md](SECURITY.md) instead of
opening a public issue.
