#!/bin/sh
set -eu

image=${1:?Pass a combined image tag}
container=$(docker run --network none -e LOG_COLOR=0 -e INTERNAL_ADDRESS=http://127.0.0.1:8080 -d "$image")
cleanup() {
    docker rm -fv "$container" >/dev/null
}
trap cleanup EXIT

if [ "$(docker image inspect --format '{{range $port, $_ := .Config.ExposedPorts}}{{$port}} {{end}}' "$image")" != "8080/tcp " ]; then
    echo "Expected only port 8080 in image metadata" >&2
    exit 1
fi

for attempt in $(seq 1 60); do
    if docker exec "$container" sh -ec '
        socket=$(find /run -name browser.sock -type s -print -quit)
        test -n "$socket"
        /.venv/bin/python3 -c "
from urllib.parse import quote
from quasarr_local_ipc import request
base = \"unix+json://\" + quote(\"$socket\", safe=\"\")
assert request(\"get\", base + \"/health\", timeout=5).json()[\"version\"]
reply = request(\"post\", base + \"/command\", json={\"cmd\": \"sessions.list\"}, timeout=5)
reply.raise_for_status()
assert isinstance(reply.json()[\"sessions\"], list)

"
        curl -fsS http://127.0.0.1:8080/ >/dev/null
        ! curl -sS --max-time 1 http://127.0.0.1:8191/health
    ' >/dev/null 2>&1; then
        logs=$(docker logs "$container" 2>&1)
        printf '%s\n' "$logs" | grep -Eq ' INFO 🖥️ {5}Browser Running: Chromium [0-9]+$'
        if printf '%s\n' "$logs" | grep -Eq 'Browser ready:|browser\.sock|===== Quasarr .* Log ====='; then
            echo "Found obsolete browser startup output" >&2
            exit 1
        fi
        exit 0
    fi
    if [ "$(docker inspect --format '{{.State.Running}}' "$container")" != true ]; then
        break
    fi
    sleep 1
done

docker logs "$container"
exit 1
