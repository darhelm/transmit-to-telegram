# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /build
COPY pyproject.toml ./
COPY src ./src
RUN pip install .

FROM build AS test
RUN pip install "pytest>=8" "pytest-asyncio>=0.24" "ruff>=0.6"
COPY plugins ./plugins
COPY tools ./tools
COPY tests ./tests
CMD ["sh", "-c", "ruff check src tests tools && pytest -q"]

FROM python:3.12-slim AS runtime
COPY --from=build /opt/venv /opt/venv
COPY plugins /app/plugins
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    SEARCH_PLUGINS_DIR=/app/plugins
WORKDIR /tmp
USER 10002:10002
ENTRYPOINT ["python", "-m", "ttt_search"]
