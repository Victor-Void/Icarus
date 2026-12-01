FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --create-home --uid 10001 icarus \
    && mkdir -p /app/data \
    && chown -R icarus:icarus /app

COPY --chown=icarus:icarus . .

USER icarus

# State lives here; mount a volume so recreating the container does not repost.
VOLUME ["/app/data"]

ENTRYPOINT ["python", "main.py"]
CMD ["--loop", "30", "--db", "/app/data/state.db"]
