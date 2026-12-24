ARG RUNTIME_IMAGE=ghcr.io/rix1337/quasarr-runtime:latest@sha256:c243d81ed4a4df3374de565e5e28bc5ada80b9694d8d1e05798eece30096e5b5
FROM ${RUNTIME_IMAGE}

LABEL org.opencontainers.image.description="Quasarr connects JDownloader, Haul and pyLoad with Radarr, Sonarr and Magazarr. It also decrypts links protected by CAPTCHAs."

# install local package
COPY dist/*.whl /tmp/

# Configure uv to install tools in globally accessible paths
ENV UV_TOOL_DIR=/opt/uv-tools
ENV UV_TOOL_BIN_DIR=/usr/local/bin

# The binary will now automatically appear in /usr/local/bin
RUN --mount=type=cache,target=/root/.cache/uv \
    /.venv/bin/python3 -c "import quasarr_local_ipc" \
    && uv tool install /tmp/*.whl --force \
    && rm /tmp/*.whl

COPY supervisor.py /quasarr-supervisor.py

# volumes and ports
VOLUME /config
EXPOSE 8080
ENV PYTHONUNBUFFERED=1
ENV DOCKER="true"
ENV LOG_MAX_WIDTH="120"

ENTRYPOINT ["/usr/bin/dumb-init", "--"]
CMD ["/opt/uv-tools/quasarr/bin/python", "/quasarr-supervisor.py"]
