# syntax=docker/dockerfile:1
# Lightweight, zero-dependency path only. Optional backends (spaCy, fastembed,
# LanguageTool, datasets) and their models are intentionally not installed.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --system nexttext \
    && useradd --system --gid nexttext --create-home --shell /usr/sbin/nologin nexttext

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY tools/benchmark_coco.py tools/eval_labeled.py tools/measure_install_size.py ./tools/
COPY benchmarks/profiles ./benchmarks/profiles
COPY tests/fixtures ./tests/fixtures

# Install the package only (no extras, no runtime dependencies). The build
# backend is used only during install. Remove the source tree afterwards so the
# profile runs against the installed package.
RUN python -m pip install --no-deps . \
    && python -c "import nexttext; assert nexttext.__version__ == '0.4.0'" \
    && rm -rf /app/src \
    && chown -R nexttext:nexttext /app

USER nexttext

CMD ["python", "tools/benchmark_coco.py", "--profile", "benchmarks/profiles/default-offline.json"]
