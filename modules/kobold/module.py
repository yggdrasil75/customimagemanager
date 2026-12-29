"""! @file
@brief KoboldCpp module.
======================================================================
Runs a local koboldcpp (github.com/LostRuins/koboldcpp) server from inside
the app and points the vlm module at it. The model field takes:

  a local .gguf path
  an https URL to a .gguf (koboldcpp downloads it itself)
  a HuggingFace path  owner/repo/file.gguf  -> rewritten to the HF resolve URL

so koboldcpp's own downloader fetches the weights on first start (into
models/kobold/, the process's cwd). The same goes for --mmproj, which is
what makes a text model vision-capable for the VLM providers.

Once the server answers, the module writes oai_endpoint / oai_model into
the vlm settings (from koboldcpp's own /v1/models list), so every VLM
capability runs against it with no further setup.

No koboldcpp installed? The tab downloads the official build for this OS
(Linux or Windows) and the selected GPU flavour into models/kobold/bin/ and
points the executable setting at it.

Routes (Settings -> Kobold tab, a declared section): /api/kobold/status, /start,
/stop, /download.
"""

import atexit
import collections
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time

import requests
from flask import jsonify

import model_registry
from common import wait_for_space
from flask import request

MANIFEST = {
    "id":          "kobold",
    "name":        "KoboldCpp",
    "version":     "1.0.3",
    "description": "Run a local koboldcpp server (GGUF, HuggingFace auto-download) and "
                   "feed it to the vision-LLM module as its endpoint.",
    "core":        False,
    "requires":    [],
    "after":       ["vlm"],
    "pip":         [],
}

_PROC = None
_LOG = collections.deque(maxlen=300)
_LOCK = threading.Lock()
_DL = {"busy": False}

# Official builds, always the latest release, per host OS.
_WIN = os.name == "nt"
_GH = "https://github.com/LostRuins/koboldcpp/releases/latest/download/"
_LINUX_BUILDS = {
    "cu12":  ("https://koboldai.org/cpplinuxcu12", "Linux | Nvidia (CUDA 12)"),
    "cu11":  ("https://koboldai.org/cpplinux",     "Linux | Nvidia legacy (CUDA 9-11)"),
    "nocu":  ("https://koboldai.org/cpplinuxnocu", "Linux | no Nvidia (Vulkan/CPU)"),
    "rocm":  ("https://koboldai.org/cpplinuxrocm", "Linux | AMD (ROCm)"),
}
_WINDOWS_BUILDS = {
    "cu12":  (_GH + "koboldcpp.exe",        "Windows | Nvidia (CUDA 12)"),
    "oldpc": (_GH + "koboldcpp-oldpc.exe",  "Windows | old PC (CUDA 11, no AVX2)"),
    "nocu":  (_GH + "koboldcpp-nocuda.exe", "Windows | no Nvidia (Vulkan/CPU)"),
}
_BUILDS = _WINDOWS_BUILDS if _WIN else _LINUX_BUILDS
RELEASES_URL = "https://koboldai.org/cpp"


def _split_args(s):
    """! @brief Extra arguments -> argv; Windows paths keep their backslashes."""
    if not _WIN:
        return shlex.split(s)
    return [a[1:-1] if len(a) > 1 and a[0] == a[-1] and a[0] in "\"'" else a
            for a in shlex.split(s, posix=False)]


def _cmdline(cmd):
    return subprocess.list2cmdline(cmd) if _WIN else " ".join(shlex.quote(c) for c in cmd)


def _bin_dir():
    return model_registry.model_dir("kobold", "bin")


def download(variant, set_exe):
    """! @brief Fetch the chosen build to models/kobold/bin/koboldcpp-<variant>, make it
    executable and set it as the executable (set_exe(path)). Runs on a thread; logs progress."""
    url, label = _BUILDS[variant]
    dest = os.path.join(_bin_dir(), f"koboldcpp-{variant}" + (".exe" if _WIN else ""))
    tmp = dest + ".part"
    _DL["busy"] = True
    try:
        _LOG.append(f"[download] {label}: {url}")
        with requests.get(url, stream=True, timeout=60, allow_redirects=True) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            done, last = 0, 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    wait_for_space(tmp)
                    f.write(chunk); done += len(chunk)
                    if total and done - last > total / 20:
                        last = done
                        _LOG.append(f"[download] {done * 100 // total}% ({done >> 20} MB)")
        if os.path.getsize(tmp) < 10 << 20:
            raise RuntimeError("download too small to be koboldcpp (bad link?)")
        os.replace(tmp, dest)
        if not _WIN:
            os.chmod(dest, 0o755)
        set_exe(dest)
        _LOG.append(f"[download] done -> {dest} (set as executable)")
    except Exception as e:
        _LOG.append(f"[download] failed: {e}")
        if os.path.exists(tmp):
            os.remove(tmp)
    finally:
        _DL["busy"] = False


def _downloaded_builds():
    """! @brief Builds the Download button fetched (models/kobold/bin/), newest first."""
    d = _bin_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = [os.path.join(d, n) for n in names
           if n.startswith("koboldcpp-") and not n.endswith(".part") and os.path.isfile(os.path.join(d, n))]
    return sorted(out, key=os.path.getmtime, reverse=True)


def _usable(exe):
    """! @brief The executable setting names something that can run."""
    return bool(exe) and (os.path.isfile(exe) or shutil.which(exe) is not None)


def resolve_exe(exe):
    """! @brief (executable to run, note): the setting when it runs, else the newest
    downloaded build (a settings form saved with the old value must not lose the
    download), else the setting as it is (start then reports it missing)."""
    exe = str(exe or "koboldcpp").strip()
    if _usable(exe):
        return exe, ""
    builds = _downloaded_builds()
    if builds:
        return builds[0], f"using {builds[0]}"
    return exe, ""


def _hf(path: str) -> str:
    """! @brief owner/repo/file.gguf -> https://huggingface.co/owner/repo/resolve/main/file.gguf;
    URLs and local paths pass through."""
    p = (path or "").strip()
    if not p or p.startswith(("http://", "https://")) or os.path.exists(p):
        return p
    parts = p.split("/")
    if len(parts) >= 3 and parts[-1].lower().endswith(".gguf"):
        return f"https://huggingface.co/{parts[0]}/{parts[1]}/resolve/main/{'/'.join(parts[2:])}"
    return p


def _pump(proc):
    for line in iter(proc.stdout.readline, b""):
        _LOG.append(line.decode("utf-8", "replace").rstrip())
    _LOG.append(f"[koboldcpp exited {proc.poll()}]")


def _alive():
    return _PROC is not None and _PROC.poll() is None


def _url(cfg, path=""):
    return f"http://127.0.0.1:{int(cfg.get('kobold_port') or 5001)}{path}"


def _ready(cfg):
    try:
        return requests.get(_url(cfg, "/api/extra/version"), timeout=1).ok
    except Exception:
        return False


def stop():
    global _PROC
    with _LOCK:
        if _alive():
            _PROC.terminate()
            try:
                _PROC.wait(10)
            except subprocess.TimeoutExpired:
                _PROC.kill()
        _PROC = None


atexit.register(stop)


def register(host):
    cfg = host.config
    keys = [
        ("kobold_exe", "koboldcpp", "text", "koboldcpp executable",
         "Binary on PATH (koboldcpp / koboldcpp.exe), a full path, or koboldcpp.py (run with this Python)."),
        ("kobold_model", "", "text", "Model (GGUF)",
         "Local .gguf, https URL, or HuggingFace path owner/repo/file.gguf (auto-downloaded)."),
        ("kobold_mmproj", "", "text", "Vision projector (mmproj)",
         "Same forms as the model. Needed for image input (VLM)."),
        ("kobold_port", 5001, "number", "Port", ""),
        ("kobold_host", "127.0.0.1", "text", "Listen address",
         "Empty = all interfaces."),
        ("kobold_jinja", True, "toggle", "Jinja chat template (--jinja)",
         "Needed for /chat tools."),
        ("kobold_gpulayers", -1, "number", "GPU layers", "-1 = auto."),
        ("kobold_context", 8192, "number", "Context size", ""),
        ("kobold_backend", "auto", "select", "Backend", ""),
        ("kobold_extra_args", "", "text", "Extra arguments", "Passed verbatim, e.g. --flashattention --quantkv 1"),
        ("kobold_apply", True, "toggle", "Point the VLM module at it",
         "On start, set the vlm endpoint + chat model to this server."),
        ("kobold_autostart", False, "toggle", "Start with the app", ""),
    ]
    backends = [{"value": v, "label": l} for v, l in (
        ("auto", "Auto (koboldcpp decides)"), ("cublas", "CUDA (--usecublas)"),
        ("vulkan", "Vulkan (--usevulkan)"), ("clblast", "CLBlast (--useclblast 0 0)"),
        ("cpu", "CPU only (--usecpu)"))]
    for key, default, kind, label, help_ in keys:
        host.add_config_key(key, default=default)
        host.add_settings_field(key=key, label=label, kind=kind, pane="kobold", help=help_ or None,
                                options=backends if kind == "select" else None)

    def _cmd():
        exe, note = resolve_exe(cfg.get("kobold_exe"))
        if note:
            _LOG.append("[exe] " + note)
            host.set_config("kobold_exe", exe)      # the field shows where it really is
        cmd = [sys.executable, exe] if exe.endswith(".py") else [exe]
        model = _hf(cfg.get("kobold_model"))
        if not model:
            raise RuntimeError("no model set")
        cmd += ["--model", model, "--port", str(int(cfg.get("kobold_port") or 5001)),
                "--contextsize", str(int(cfg.get("kobold_context") or 8192)),
                "--gpulayers", str(int(cfg.get("kobold_gpulayers") if cfg.get("kobold_gpulayers") is not None else -1)),
                "--skiplauncher", "--quiet"]
        if str(cfg.get("kobold_host") or "").strip():
            cmd += ["--host", str(cfg.get("kobold_host")).strip()]
        if cfg.get("kobold_jinja"):
            cmd += ["--jinja"]
        if _hf(cfg.get("kobold_mmproj")):
            cmd += ["--mmproj", _hf(cfg.get("kobold_mmproj"))]
        cmd += {"cublas": ["--usecublas"], "vulkan": ["--usevulkan"],
                "clblast": ["--useclblast", "0", "0"], "cpu": ["--usecpu"]}.get(cfg.get("kobold_backend"), [])
        cmd += _split_args(str(cfg.get("kobold_extra_args") or ""))
        return cmd

    def _apply():
        """! @brief Write the vlm settings from koboldcpp's own model list."""
        llm = host.get_service("llm") or {}
        host.set_config("oai_endpoint", _url(cfg, "/v1/chat/completions"), save=False)
        ids = llm["list_models"](cfg["oai_endpoint"], "", ttl=0, wait=True) if llm.get("list_models") else []
        if ids:
            host.set_config("oai_model", ids[0], save=False)
        elif not cfg.get("oai_model"):
            host.set_config("oai_model", "koboldcpp", save=False)  # old backends: kobold ignores the name anyway
        host.save_config()

    def start():
        global _PROC
        with _LOCK:
            if _alive():
                return "already running"
            cmd = _cmd()
            _LOG.clear()
            _LOG.append("$ " + _cmdline(cmd))
            try:
                _PROC = subprocess.Popen(cmd, cwd=model_registry.model_dir("kobold", "gguf"),
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         # no console window popping up on a Windows server
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (FileNotFoundError, PermissionError) as e:
                msg = f"koboldcpp not found: {cmd[0]}"
                _LOG.append("[start] " + msg)
                raise RuntimeError(msg)
            host.thread_manager.service("koboldcpp_log", _pump, _PROC)

        def _wait():   # downloads can take a while; apply the endpoint once it answers
            for _ in range(3600):
                if not _alive():
                    return
                if _ready(cfg):
                    if cfg.get("kobold_apply"):
                        _apply()
                    _LOG.append("[ready]")
                    return
                time.sleep(1)
        host.thread_manager.service("koboldcpp_start", _wait)
        return "starting"

    def _status():
        alive, ready = _alive(), _alive() and _ready(cfg)
        state = ("downloading koboldcpp..." if _DL["busy"] else "stopped" if not alive
                 else f"ready at {_url(cfg)}" + (" | VLM endpoint set" if (cfg.get("oai_endpoint") or "").startswith(_url(cfg)) else "")
                 if ready else f"starting (pid {_PROC.pid})...")
        return {"running": alive, "ready": ready,
                "downloading": _DL["busy"], "exe": cfg.get("kobold_exe") or "",
                "builds": [{"value": k, "label": v[1]} for k, v in _BUILDS.items()],
                "releases_url": RELEASES_URL,
                "pid": _PROC.pid if alive else None, "url": _url(cfg),
                "endpoint_applied": (cfg.get("oai_endpoint") or "").startswith(_url(cfg)),
                "log": list(_LOG)[-80:],
                # the settings tab's block (host.add_settings_section)
                "view": {"state": state, "state_tone": "ok" if ready else None,
                         "link": {"url": RELEASES_URL, "label": "all releases"},
                         "pre": list(_LOG)[-80:], "pre_height": "14rem", "live": True, "busy": _DL["busy"],
                         "builds": [{"value": k, "label": v[1]} for k, v in _BUILDS.items()]}}

    def api_status():
        return jsonify({"success": True, **_status()})

    def api_start():
        try:
            note = start()
        except Exception as e:
            return jsonify({"success": False, "error": str(e)})
        return jsonify({"success": True, "note": note, **_status()})

    def api_stop():
        stop()
        return jsonify({"success": True, **_status()})

    def api_download():
        variant = (request.json or {}).get("variant") or (request.json or {}).get("option") or next(iter(_BUILDS))
        if variant not in _BUILDS:
            return jsonify({"success": False, "error": host.core.t("kobold.msg.unknown_build", None)})
        if _DL["busy"]:
            return jsonify({"success": False, "error": host.core.t("kobold.msg.download_running", None)})
        host.thread_manager.start("koboldcpp_download", download, variant,
                                  lambda p: host.set_config("kobold_exe", p), priority=5, key=variant)
        return jsonify({"success": True, **_status()})

    host.add_route("/api/kobold/download", api_download, methods=["POST"], feature="settings.kobold",
                   level="write", action="kobold_download", fields=("variant",))
    host.add_route("/api/kobold/status", api_status, feature="settings.kobold", poll=True)
    host.add_route("/api/kobold/start", api_start, methods=["POST"], feature="settings.kobold",
                   level="write", action="kobold_start")
    host.add_route("/api/kobold/stop", api_stop, methods=["POST"], feature="settings.kobold",
                   level="write", action="kobold_stop")
    host.add_settings_tab("kobold", "Kobold", admin_only=True, columns=2)
    host.add_settings_section("kobold", "server", status_url="/api/kobold/status", poll=2, order=0, placement="top",
                              actions=[{"id": "start", "label": "\u25b6 Start", "url": "/api/kobold/start", "variant": "ok"},
                                       {"id": "stop", "label": "\u25a0 Stop", "url": "/api/kobold/stop", "variant": "danger"},
                                       {"id": "download", "label": "\u2b07 Download build", "url": "/api/kobold/download",
                                        "variant": "neutral", "options_from": "builds", "newline": True,
                                        "lead": "No koboldcpp?", "title": "Fetch the latest release build for this OS"}])
    host.provide_service("kobold", {"start": start, "stop": stop, "status": _status,
                                   "running": _alive, "url": lambda path="": _url(cfg, path)})

    if cfg.get("kobold_autostart") and cfg.get("kobold_model"):
        try:
            start()
        except Exception as e:
            host.logger.error(f"kobold autostart: {e}")
    host.logger.info("kobold module: registered /api/kobold/{status,start,stop}")