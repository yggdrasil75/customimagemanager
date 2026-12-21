#!/bin/sh
# Container entrypoint. The Android APK is baked into the image at
# static/app/cim-family.apk (served at /static/app/cim-family.apk); also drop
# a copy into the host-mounted data/ volume so it's reachable from the host
# without exec-ing into the container.
if [ -f /app/static/app/cim-family.apk ]; then
    mkdir -p /app/data && cp -f /app/static/app/cim-family.apk /app/data/cim-family.apk 2>/dev/null \
        && echo "Android app: /app/data/cim-family.apk (host: ./data/cim-family.apk) and http://<host>:8000/static/app/cim-family.apk"
else
    echo "Android app not built into this image (build with --build-arg BUILD_ANDROID=1)"
fi
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-4}"
# Settings: $CIM_CONFIG (data/app_config.json). An older docker-compose.yml mounted
# ./app_config.json on its own: take its settings over once, and say so when docker
# turned that mount into a folder (the file didn't exist on the host).
if [ -n "${CIM_CONFIG:-}" ] && [ "$CIM_CONFIG" != /app/app_config.json ]; then
    if [ -f /app/app_config.json ] && [ -s /app/app_config.json ] && [ ! -e "$CIM_CONFIG" ]; then
        mkdir -p "$(dirname "$CIM_CONFIG")" && cp /app/app_config.json "$CIM_CONFIG" \
            && echo "settings: copied the mounted app_config.json to $CIM_CONFIG; drop the app_config.json volume line"
    elif [ -d /app/app_config.json ]; then
        echo "settings: /app/app_config.json is a folder (docker made it from a missing host file):" \
             "remove the app_config.json volume line and that folder; settings are in $CIM_CONFIG" >&2
    fi
fi
# Settings > General > Restart server: the server exits 75 and starts again here. This
# shell stays PID 1, so it hands `docker stop` (SIGTERM) on to the server as SIGINT, which
# stops it cleanly.
export CIM_RESTARTABLE=1
stopping=
pid=
trap 'stopping=1; [ -n "$pid" ] && kill -INT "$pid" 2>/dev/null' TERM INT
while :; do
    # as run.sh: install the pip deps of enabled modules (a module enabled in Settings ->
    # Modules gets them on the next start; CIM_NO_AUTO_INSTALL=1 skips this), then drop
    # stale compiled modules
    if [ -z "${CIM_NO_AUTO_INSTALL:-}" ]; then
        echo "==> checking module deps"
        python module_deps.py || echo "warn: module dep check failed; starting anyway" >&2
    fi
    python native_build.py --check || echo "warn: native build check failed; starting anyway" >&2
    [ -n "$stopping" ] && exit 0
    python manager.py &
    pid=$!
    rc=0
    wait "$pid" || rc=$?
    # a trapped signal ends `wait` early: wait for the server to finish stopping
    while kill -0 "$pid" 2>/dev/null; do rc=0; wait "$pid" || rc=$?; done
    pid=
    if [ -n "$stopping" ] || [ "$rc" -ne 75 ]; then exit "$rc"; fi
    echo "==> restarting"
done