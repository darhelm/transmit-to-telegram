# syntax=docker/dockerfile:1

# --- build: install the app into a self-contained virtualenv ---------------
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /build
COPY pyproject.toml ./
COPY src ./src
RUN pip install .

# --- test: `make test` / `make lint` run this stage without network --------
FROM build AS test
RUN pip install "pytest>=8" "pytest-asyncio>=0.24" "ruff>=0.6" "pyyaml>=6"
COPY tests ./tests
# tests/test_compose.py checks the search container's isolation
COPY docker-compose.yml ./
CMD ["sh", "-c", "ruff check src tests && pytest -q"]

# --- runtime: only the virtualenv, run as an unprivileged user -------------
FROM python:3.12-slim AS runtime
COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data
WORKDIR /data
# Overridden by PUID/PGID in docker-compose.yml so files in ./data belong to you.
USER 10001:10001
ENTRYPOINT ["python", "-m", "ttt"]
