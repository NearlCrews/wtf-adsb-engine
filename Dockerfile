FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.15.3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

FROM base AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /build
COPY Dockerfile .dockerignore .python-version pyproject.toml uv.lock README.md LICENSE THIRD_PARTY_NOTICES.md ./
COPY src/ src/
COPY tools/image_inventory.py tools/image_inventory.py
RUN test "$(uname -m)" = x86_64 \
    && uv sync --locked --extra dev --extra archive --no-install-project \
    && uv build --offline --no-build-isolation --wheel \
    && UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --locked --offline --no-dev --extra archive --no-install-project \
    && uv pip install --offline --python /opt/venv/bin/python --no-deps dist/*.whl \
    && uv pip check --python /opt/venv/bin/python \
    && python tools/image_inventory.py --build-root /build --output /metadata/build.json

FROM base AS engine
LABEL org.opencontainers.image.title="WTF ADS-B Engine" \
      org.opencontainers.image.description="Modular ADS-B analysis, JSON evidence, archive tools and private factual viewer" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.licenses="MIT"
ENV PATH=/opt/venv/bin:$PATH HOME=/home/engine
COPY --from=build /opt/venv /opt/venv
COPY --from=build /metadata/build.json /usr/local/share/wtf-adsb-engine/build.json
COPY tools/image_inventory.py /usr/local/share/wtf-adsb-engine/image_inventory.py
RUN groupadd --gid 1000 engine \
    && useradd --uid 1000 --gid engine --create-home --home-dir /home/engine --shell /usr/sbin/nologin engine \
    && python /usr/local/share/wtf-adsb-engine/image_inventory.py
WORKDIR /home/engine
USER engine:engine
ENTRYPOINT ["wtf-adsb-engine"]
CMD ["run", "--config", "/config/receiver.toml"]
