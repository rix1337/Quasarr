ARG RUNTIME_IMAGE=ghcr.io/rix1337/quasarr-runtime:latest@sha256:edf0c5ed1de5d00490a5383b23ed23dc9016f28fc8c28c5c64cb2f34472b437b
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
