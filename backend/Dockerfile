FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc g++ libffi-dev libstdc++6 libffi8 ca-certificates passwd \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && apt-mark manual libstdc++6 libffi8 ca-certificates \\\n    && apt-get purge -y --auto-remove gcc g++ libffi-dev \\
    && rm -rf /var/lib/apt/lists/*

COPY app ./app
RUN useradd --system --uid 10001 --create-home --home-dir /home/vytron vytron \
    && mkdir -p /data/reports \
    && chown -R vytron:vytron /app /home/vytron /data/reports

USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
