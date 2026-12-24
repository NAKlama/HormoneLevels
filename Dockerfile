FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app

RUN python -m pip install --no-cache-dir --disable-pip-version-check \
    bottle funcy matplotlib numpy PyYAML

COPY . /app

RUN mkdir -p /app/webGUI/cache && chmod 0777 /app/webGUI/cache

CMD ["python", "webGUI/dose_editor.py", "configurations/mph.yaml"]