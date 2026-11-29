FROM python:3.13-slim-bookworm

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=true

RUN pip install --no-cache-dir 'poetry==2.5.2'
COPY pyproject.toml poetry.lock ./
RUN poetry sync --only main --no-interaction

COPY main.py config.json license ./
COPY src/ src/
COPY reTagParser/reTagParser.py reTagParser/LICENSE reTagParser/

CMD ["/app/.venv/bin/python", "main.py"]
