FROM python:3.12-slim AS example-builder

WORKDIR /source

COPY tools/create_example_config.py tools/create_example_config.py
COPY configurations/hormones_ev.yaml configurations/hormones_ev.yaml

RUN python -m pip install --no-cache-dir --disable-pip-version-check PyYAML \
    && python tools/create_example_config.py --output /configuration-example/hormones_ev.yaml

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app

RUN python -m pip install --no-cache-dir --disable-pip-version-check \
    bottle funcy matplotlib numpy PyYAML

COPY drugs/ /app/drugs/
COPY graphing/ /app/graphing/
COPY modelling/ /app/modelling/
COPY parser/ /app/parser/
COPY webGUI/ /app/webGUI/
COPY hormone_levels.py version.py /app/
COPY configurations/webGUI.yaml /app/configurations/webGUI.yaml
COPY --from=example-builder /configuration-example/ /app/configuration-example/

RUN mkdir -p /app/webGUI/cache && chmod 0777 /app/webGUI/cache /app/configuration-example

CMD ["sh", "-c", "exec python -m webGUI.dose_editor \"${CONFIG_FILE:-configuration-example/hormones_ev.yaml}\""]