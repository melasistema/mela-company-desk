FROM python:3.12-slim-bookworm AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# Everything Python lives in a virtualenv inside the image.
RUN python -m venv "$VIRTUAL_ENV"

RUN useradd --create-home --uid 10001 app
WORKDIR /srv/app

COPY pyproject.toml README.md LICENSE .env.example ./
COPY src ./src
# The dev tools are included, so the tests, ruff and mypy run in the container too.
RUN pip install --no-cache-dir -e ".[dev]"

COPY config.example ./config.example
COPY tests ./tests
COPY eval/cases.json ./eval/cases.json

# ruff, mypy and pytest keep their caches here, and `eval` its reports.
RUN chown app /srv/app ./eval
USER app

# One image for every company: its config folder is mounted, never built in.
ENV MELA_CONFIG_DIR=/srv/config
CMD ["mela-company-desk", "config", "check"]


# The indexer reads the documents, and needs programs that nothing else does: LibreOffice for the
# old Office formats, and Tesseract for scans, with every language that ships.
FROM python:3.12-slim-bookworm AS ocr-languages
COPY src/mela_company_desk/i18n/*.yaml ./
RUN sed -nE 's/^ocr: *([a-z_]+).*/tesseract-ocr-\1/p' *.yaml | tr _ - | sort -u > /packages

FROM python:3.12-slim-bookworm AS indexer
# This list changes only with a language, so a change in the code does not install it all again.
COPY --from=ocr-languages /packages /tmp/packages
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
        fonts-liberation poppler-utils tesseract-ocr $(cat /tmp/packages) \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp \
    MELA_CONFIG_DIR=/srv/config
RUN useradd --uid 10001 app
WORKDIR /srv/app
COPY --from=app /opt/venv /opt/venv
COPY --from=app /srv/app /srv/app
USER app
CMD ["mela-company-desk", "docs", "watch"]

# What `docker build` makes without a target.
FROM app
