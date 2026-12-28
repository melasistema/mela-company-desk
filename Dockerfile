FROM python:3.12-slim-bookworm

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
