"""! @file
@brief Where the settings file is and which install mode (ultralight / cpu / cuda / rocm)
the app runs under, plus what changing the mode does to the module enable map.
Standard library only: the installers (install_check.py), the start-time dep check
(module_deps.py through modules/loader.py) and manager.py all read it.

The settings file is app_config.json in the working directory, or $CIM_CONFIG (the
docker image keeps it in the data/ volume, so a bind mount can never turn it into a
folder). The mode is $CIM_INSTALL_MODE (set by the docker image) or the
"install": {"mode"} the installer recorded.

Ultralight runs no plugin unless someone enabled it: a plugin nobody switched on or off
defaults to off there. The installer manages the switch between modes: entering
ultralight puts the choices made under the full install aside (they would otherwise
keep every module on), leaving ultralight brings them back.
"""
import json
import os

ULTRALIGHT = "ultralight"
## @brief Bumped when apply_mode learns something new about the enable map.
_MANAGED = 1


def config_path():
    """! @brief The settings file: $CIM_CONFIG, else app_config.json."""
    return os.environ.get("CIM_CONFIG") or "app_config.json"


def load(path=None):
    """! @brief The settings file as a dict ({} when missing, empty or unreadable)."""
    try:
        with open(path or config_path(), encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def save(cfg, path=None):
    """! @brief Write the settings file (through a temporary file, so a crash never leaves half of it)."""
    path = path or config_path()
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    try:
        os.replace(tmp, path)
    except OSError:
        # a file bind-mounted on its own (an older docker-compose.yml) can't be replaced,
        # only written in place
        os.remove(tmp)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)


def recorded_mode(cfg):
    """! @brief The mode the installer recorded in `cfg`, or ""."""
    inst = cfg.get("install") if isinstance(cfg, dict) else None
    return str((inst or {}).get("mode") or "") if isinstance(inst, dict) else ""


def current_mode(cfg):
    """! @brief The mode the app runs under: $CIM_INSTALL_MODE, else the recorded one ("" when unknown)."""
    return (os.environ.get("CIM_INSTALL_MODE") or recorded_mode(cfg)).strip().lower()


def apply_mode(cfg, mode):
    """! @brief Record `mode` in `cfg` and adjust its "modules" map for it (see the file brief).
    @return True when `cfg` changed.
    """
    mode = (mode or "").strip().lower()
    inst = cfg.get("install") if isinstance(cfg.get("install"), dict) else {}
    before = json.dumps(cfg, sort_keys=True)
    prev = recorded_mode(cfg)
    mods = cfg.get("modules") if isinstance(cfg.get("modules"), dict) else {}
    if mode == ULTRALIGHT and (prev != ULTRALIGHT or inst.get("managed", 0) < _MANAGED):
        # the full install's choices (or an older ultralight's map with every module on)
        if mods:
            inst["modules_full"] = mods
        cfg["modules"] = {}
    elif mode and mode != ULTRALIGHT and prev == ULTRALIGHT:
        kept = inst.pop("modules_full", None)
        if isinstance(kept, dict):
            # what was switched on or off under ultralight wins over the older choice
            cfg["modules"] = dict(kept, **mods)
    if mode:
        inst["mode"] = mode
    inst["managed"] = _MANAGED
    cfg["install"] = inst
    return json.dumps(cfg, sort_keys=True) != before