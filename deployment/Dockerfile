# Linux CPU runtime. Runtime project tree is mounted, never baked into the image.
FROM python:3.11-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 fonts-dejavu-core fontconfig ca-certificates libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-creator.txt /tmp/requirements/
RUN python -m pip install -r /tmp/requirements/requirements.txt -r /tmp/requirements/requirements-creator.txt
WORKDIR /app
CMD ["python", "clipforge.py", "master", "--port", "8772", "--autostart"]
