FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PILOT_DROP_PRIVILEGES=1 HOST=0.0.0.0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN groupadd -g 10001 pilot && useradd --system -u 10001 -g pilot pilot \
    && mkdir /data && chown pilot:pilot /data
COPY pilot ./pilot
EXPOSE 8000
CMD ["python", "-m", "pilot"]
