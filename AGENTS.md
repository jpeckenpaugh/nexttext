# Repository Guidelines

## General Style
- Follow [PEP 8](https://peps.python.org/pep-0008/) for Python code formatting.
- Prefer descriptive function and variable names; avoid abbreviations unless they are standard.
- Include module and function docstrings using Google style.
- Keep functions short and focused; extract helpers when logic becomes complex.
- When adding tests, place them under `tests/` and mirror the module structure found in `src/`.
- Do not update the README.md file unless instructed to.

## Testing
- Use `pytest` for automated tests.
- Ensure new or modified functionality is covered by tests.

## Tooling
- Configure project tooling through `pyproject.toml` when possible.
- Keep `requirements-dev.txt` generated from `uv.lock` as the locked `dev` extra (linters, pytest, build tools) and never hand-edit it; keep heavy benchmark/optional-backend pins in `requirements-benchmark.txt`. Do not add heavy backends to the default install or required lightweight CI.

These guidelines apply to the entire repository unless a more specific `AGENTS.md` overrides them.
