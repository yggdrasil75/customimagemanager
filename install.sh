#!/usr/bin/env bash
# Native (non-docker) install. Modes match docker compose:
#
#   ./install.sh                  detect GPU, full deps
#   ./install.sh ultralight       viewer only: no torch, no ML
#   ./install.sh cpu|cuda|rocm    force the backend
#   ./install.sh cpu --minimal    backend wheels only; modules install their
#                                 own deps when you enable them in Settings
#   ./install.sh --no-system      skip the apt packages entirely
#   ./install.sh --sudo           install missing apt packages through sudo
#                                 (shows the command first; sudo asks for your
#                                 password as usual)
#   ./install.sh --no-compile     skip the native build of the Python modules
#   ./install.sh --app            also build the Android app (skipped when unchanged)
#   ./install.sh --app-rebuild    build the Android app even if unchanged
#   ./install.sh --admin NAME     create the administrator NAME at the first start
#                                 (when no account exists yet). Do this on a server
#                                 open to the network: without it the first person
#                                 to open the login page becomes the administrator.
#                                 Password: $CIM_ADMIN_PASSWORD, else asked, else
#                                 generated and printed once.
#
# ultralight runs no module until you enable it in Settings -> Modules (their pip
# deps are installed then); switching back to a full mode restores your choices.
#
# The Android app is built by GitHub Actions (android.yml) and attached to the
# releases, so it is not built here unless asked for. With --app, android/ is
# built into static/app/cim-family.apk whenever its sources changed since the
# last build. The first build needs a JDK
# (listed with the system packages below) and fetches ~1.5 GB of Android SDK + Gradle
# into android/.sdk and android/.gradle-dist; later builds reuse them. Keep
# android/keystore/: phones only update over an APK signed with the same key.
#
# Then: ./run.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

MODE=""; MINIMAL=0; SYSTEM=1; USE_SUDO=0; COMPILE=1; APP=0; ADMIN=""; WANT_ADMIN=0
for a in "$@"; do
  if [ "$WANT_ADMIN" = 1 ]; then ADMIN="$a"; WANT_ADMIN=0; continue; fi
  case "$a" in
    ultralight|cpu|cuda|rocm) MODE="$a" ;;
    --admin) WANT_ADMIN=1 ;;
    --admin=*) ADMIN="${a#--admin=}" ;;
    --minimal) MINIMAL=1 ;;
    --no-system) SYSTEM=0 ;;
    --sudo) USE_SUDO=1 ;;
    --no-compile) COMPILE=0 ;;
    --no-app) APP=0 ;;          # the default; kept so older scripts still run
    --app) APP=auto ;;
    --app-rebuild) APP=1 ;;
    -h|--help) sed -n '2,${/^#/!q; s/^# \{0,1\}//p;}' "$0"; exit 0 ;;
    *) echo "unknown arg '$a' (--help)" >&2; exit 1 ;;
  esac
done
[ "$WANT_ADMIN" = 1 ] && { echo "--admin needs a username (--help)" >&2; exit 1; }

if [ -z "$MODE" ]; then
    if command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then MODE=cuda
    elif [ -e /dev/kfd ]; then MODE=rocm
    else MODE=cpu; fi
    echo "==> detected backend: $MODE"
fi
[ "$MODE" = ultralight ] && MINIMAL=1
# a portable release ships no android/ sources (nothing to build the app from)
[ -d android ] || APP=0

# -- system packages (best effort: a missing CLI degrades, it doesn't crash) --
SYS="build-essential python3-venv python3-dev curl git libjxl-tools libexiv2-dev libboost-python-dev libgomp1"
# mkvtoolnix: videos stored as separate streams (Settings -> Media -> Video)
# calibre: its ebook-convert stores and converts books (mobi, azw3, lit, ...), as in the
# docker image; the books module reads epub / pdf without it
[ "$MODE" = ultralight ] || SYS="$SYS ffmpeg mkvtoolnix libgl1 libglib2.0-0 p7zip-full unrar-free calibre"
[ "$APP" = 0 ] || SYS="$SYS unzip"
if [ "$SYSTEM" = 1 ]; then
    if ! command -v apt-get >/dev/null; then
        echo "warn: not apt - install the equivalents of: $SYS (and a JDK 17+ for the Android app)" >&2
    else
        MISSING=""
        for p in $SYS; do
            st=$(dpkg-query -W -f='${Status}' "$p" 2>/dev/null || true)
            [ "$st" = "install ok installed" ] || MISSING="$MISSING $p"
        done
        JDK=""
        if [ "$APP" != 0 ] && ! command -v javac >/dev/null; then
            JDK="openjdk-17-jdk-headless"
            apt-cache show "$JDK" >/dev/null 2>&1 || JDK="openjdk-21-jdk-headless"
        fi
        WANT="${MISSING# }${JDK:+ $JDK}"
        WANT="${WANT# }"
        if [ -z "$WANT" ]; then
            echo "==> apt: system packages already installed"
        else
            SUDO=""
            if [ "$(id -u)" != 0 ]; then
                if [ "$USE_SUDO" = 1 ] && command -v sudo >/dev/null; then
                    SUDO="sudo"
                else
                    echo "warn: missing system packages (not installed: this needs root):" >&2
                    echo "        sudo apt-get install --no-install-recommends $WANT" >&2
                    echo "      run that yourself, or re-run with --sudo to have the script run it." >&2
                    echo "      Continuing without them; features that need them stay off." >&2
                    WANT=""
                fi
            fi
            if [ -n "$WANT" ]; then
                echo "==> apt${SUDO:+ (through sudo)}: $SUDO apt-get install -y --no-install-recommends $WANT"
                # shellcheck disable=SC2086
                $SUDO apt-get update -qq && $SUDO apt-get install -y --no-install-recommends $WANT \
                    || echo "warn: some packages failed; continuing" >&2
            fi
        fi
    fi
fi

# -- venv + python deps -----------------------------------------------------
# a portable release makes the venv from its own Python (no system Python needed)
BASE_PY=python3; [ -x python/bin/python ] && BASE_PY=python/bin/python
[ -x venv/bin/python ] || "$BASE_PY" -m venv venv
PIP="venv/bin/python -m pip"
venv/bin/python -c "import wheel" 2>/dev/null || $PIP install -q --upgrade pip wheel

# The requirement files that apply; pip is run only when they changed since the
# last successful install (a stamp of their content in the venv), so an update
# that touched no dependency does not sit through pip resolving everything again.
if [ "$MODE" = ultralight ]; then REQS="requirements-ultralight.txt"
elif [ "$MINIMAL" = 1 ]; then REQS="requirements-$MODE.txt requirements-ultralight.txt"
else REQS="requirements-$MODE.txt requirements.txt"; fi
STAMP="venv/.cim-deps-$MODE"
want_stamp=$(venv/bin/python install_check.py stamp $REQS)
if [ "$(cat "$STAMP" 2>/dev/null)" = "$want_stamp" ]; then
    echo "==> python deps unchanged ($REQS); skipping pip"
else
    # shellcheck disable=SC2086
    $PIP install $(for r in $REQS; do printf -- "-r %s " "$r"; done)
    echo "$want_stamp" > "$STAMP"
fi
# onnxruntime: the CPU package, the CUDA one (onnxruntime-gpu) and the ROCm one
# (onnxruntime-migraphx) all install the same `onnxruntime/` files; whichever pip
# wrote last owns them. requirements.txt pulls the CPU package in as a dependency
# (insightface, rtmlib, rapidocr), on top of the GPU build - and `pip uninstall
# onnxruntime` then deletes the shared files out from under the GPU package,
# which stays "installed" with nothing to import. So: drop the other variants,
# then put the wanted one back with its files (--force-reinstall --no-deps; a
# plain install is a no-op for a package pip already lists).
# Nothing is touched while the wanted variant is the only one installed and it
# imports with its provider (an update that changed nothing stays quick).
ort_only() {   # $1 = the variant to keep, $2 = its provider, rest = pip index args
    want="$1"; provider="$2"; shift 2
    if venv/bin/python install_check.py ort "$want" "$provider"; then echo "==> onnxruntime: $want in place"; return 0; fi
    for other in onnxruntime onnxruntime-gpu onnxruntime-migraphx onnxruntime-rocm; do
        [ "$other" = "$want" ] || $PIP uninstall -qy "$other" >/dev/null 2>&1 || true
    done
    $PIP install --force-reinstall --no-deps "$want" "$@" \
        || { echo "warn: $want did not install; falling back to the CPU onnxruntime" >&2
             $PIP install --force-reinstall --no-deps onnxruntime; }
}
case "$MODE" in
    rocm) ort_only onnxruntime-migraphx MIGraphXExecutionProvider -f https://repo.radeon.com/rocm/manylinux/rocm-rel-7.2.0/ ;;
    cuda) ort_only onnxruntime-gpu CUDAExecutionProvider ;;
    cpu)  ort_only onnxruntime "" ;;
esac

# -- vendored front-end JS (temp file then move: never leave an empty .js) ---
get() { [ -s "$2" ] && return 0; mkdir -p "$(dirname "$2")"; t=$(mktemp)
    curl -fsSL "$1" -o "$t" 2>/dev/null && [ -s "$t" ] && mv "$t" "$2" \
        || { rm -f "$t"; echo "warn: download failed: $1" >&2; }; }
get https://cdn.tailwindcss.com/3.4.17 static/tailwindcss.js
# Tailwind standalone CLI (no node): lets manager.py precompile the stylesheet
# at startup instead of JIT-compiling it in the browser on every page load.
case "$(uname -s)-$(uname -m)" in
    Linux-x86_64)  TW=tailwindcss-linux-x64 ;;   Linux-aarch64) TW=tailwindcss-linux-arm64 ;;
    *) TW= ;;
esac
[ -n "$TW" ] && { get "https://github.com/tailwindlabs/tailwindcss/releases/download/v3.4.17/$TW" tools/tailwindcss; chmod +x tools/tailwindcss 2>/dev/null; }
for f in build/three.min.js examples/js/loaders/OBJLoader.js examples/js/controls/OrbitControls.js; do
    get "https://unpkg.com/three@0.137.5/$f" "static/vendor/$(basename "$f")"
done
for f in drawflow.min.js drawflow.min.css; do      # pipeline_graph module (MIT)
    get "https://unpkg.com/drawflow@0.0.60/dist/$f" "static/vendor/$f"
done
for f in swagger-ui-bundle.js swagger-ui.css; do   # api_docs module (Apache-2.0)
    get "https://unpkg.com/swagger-ui-dist@5.36.0/$f" "static/vendor/$f"
done

# -- native build of the pure-Python helper modules (best effort) ------------
# Cython compiles common.py, media_types.py, ... to extension modules next to
# the sources (see native_build.py). No compiler or --no-compile: they stay
# plain Python. Runs on every install/update, in the venv, no root needed.
if [ "$COMPILE" = 1 ]; then
    venv/bin/python -c "import Cython" 2>/dev/null \
        || $PIP install -q "cython<3.2" 2>/dev/null || echo "warn: cython not installed; helper modules stay plain Python" >&2
    # incremental: only modules whose source changed (or were never built) compile
    venv/bin/python native_build.py || echo "warn: native build failed; helper modules stay plain Python" >&2
fi

# -- Android app (--app only: rebuilt when android/ changed; best effort) -----
# Same build as the docker image's BUILD_ANDROID=1 stage: android/build.sh
# fetches the SDK + Gradle on first use and writes static/app/cim-family.apk,
# which the server offers at /static/app/cim-family.apk.
APK=static/app/cim-family.apk
APP_STAMP=venv/.cim-app-stamp
if [ "$APP" != 0 ]; then
    want_app=$(find android -path android/.sdk -prune -o -path android/.gradle-dist -prune -o -path android/.gradle -prune \
                    -o -path android/build -prune -o -path android/app/build -prune -o -path android/keystore -prune \
                    -o -type f -print0 | sort -z | xargs -0 sha1sum | sha1sum | cut -d' ' -f1)
    if [ "$APP" = auto ] && [ -s "$APK" ] && [ "$(cat "$APP_STAMP" 2>/dev/null)" = "$want_app" ]; then
        echo "==> Android app unchanged; skipping its build ($APK)"
    elif ! command -v java >/dev/null; then
        echo "warn: no JDK (java) on PATH - the Android app was not built. Install openjdk-17-jdk-headless and re-run" >&2
    else
        echo "==> building the Android app (first run downloads the Android SDK, ~1.5 GB)"
        if OUT="$PWD/$APK" bash android/build.sh; then
            echo "$want_app" > "$APP_STAMP"
        else
            echo "warn: the Android app build failed; the server runs without a fresh APK (drop --app to skip it)" >&2
        fi
    fi
fi

mkdir -p media data logs models
# the mode (update.sh reads it back; ultralight: modules off until enabled) and the
# first administrator when --admin named one
venv/bin/python install_check.py config "$MODE" ${ADMIN:+--admin "$ADMIN"}
echo "==> done. start it: ./run.sh"