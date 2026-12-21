#!/usr/bin/env python3
"""! @file
@brief Small checks the installers (install.sh / install.bat) ask the venv's Python,
so they only do what is missing:

    install_check.py stamp FILE...          print a short hash of the files' content
                                            (the python-deps stamp: pip runs again only
                                            when a requirements file changed)
    install_check.py ort VARIANT [PROVIDER] exit 0 when VARIANT (onnxruntime,
                                            onnxruntime-gpu, onnxruntime-migraphx) is the
                                            only onnxruntime package installed and it
                                            imports offering PROVIDER (any when omitted)
    install_check.py config MODE [--admin NAME]
                                            record the install mode in the settings (and
                                            what it does to the module map: install_mode.py);
                                            with --admin, the first administrator, created
                                            at the first start when there is no account yet.
                                            Its password: $CIM_ADMIN_PASSWORD, else asked
                                            (on a terminal), else generated and printed.
"""
import getpass
import hashlib
import importlib.metadata
import os
import re
import secrets
import sys

import install_mode

try:
    import onnxruntime as ort        # each check runs in a fresh process, after the install
except Exception:
    ort = None
try:
    from werkzeug.security import generate_password_hash
except Exception:                    # `stamp` runs before pip installed it
    generate_password_hash = None


def stamp(files):
    """! @brief A 16-hex-digit hash of the files' bytes, in order."""
    h = hashlib.sha256()
    for f in files:
        with open(f, "rb") as fh:
            h.update(fh.read())
    return h.hexdigest()[:16]


def ort_ok(variant, provider=""):
    """! @brief Whether `variant` is the only onnxruntime distribution and works with `provider`."""
    have = set()
    for d in importlib.metadata.distributions():
        name = (d.metadata["Name"] or "").lower()
        if name.startswith("onnxruntime"):
            have.add(name)
    if have != {variant.lower()}:
        return False
    if ort is None:
        return False
    try:
        return (not provider) or provider in ort.get_available_providers()
    except Exception:
        return False


def admin_password():
    """! @brief The first admin's password: $CIM_ADMIN_PASSWORD, else asked twice on a terminal,
    else (no terminal, or left empty) a generated one.
    @return (password, generated).
    """
    pw = os.environ.get("CIM_ADMIN_PASSWORD") or ""
    if pw:
        return pw, False
    if sys.stdin.isatty():
        for _ in range(3):
            pw = getpass.getpass("    password for the administrator (empty: generate one): ")
            if not pw:
                break
            if getpass.getpass("    again: ") == pw:
                return pw, False
            print("    the two did not match")
    return secrets.token_urlsafe(12), True


def config(mode, admin=None):
    """! @brief The installer's last step: the mode, and optionally the first admin."""
    cfg = install_mode.load()
    fresh = not install_mode.recorded_mode(cfg)
    install_mode.apply_mode(cfg, mode)
    if admin and not re.match(r"^[\w.@+-]{1,128}$", admin):
        print(f"warn: '{admin}' is not a valid username (letters, digits, . @ + - _); "
              f"the administrator was not set", file=sys.stderr)
        admin = None
    if admin:
        if generate_password_hash is None:
            print("warn: werkzeug is not installed; the administrator was not set", file=sys.stderr)
        else:
            pw, generated = admin_password()
            auth = cfg.get("auth") if isinstance(cfg.get("auth"), dict) else {}
            auth["bootstrap"] = {"username": admin, "password_hash": generate_password_hash(pw)}
            auth.setdefault("enabled", True)
            cfg["auth"] = auth
            print(f"==> administrator '{admin}' is created at the first start (when no account exists yet)")
            if generated:
                print(f"    its password: {pw}")
                print("    (shown once: write it down, then change it under the user menu)")
    elif fresh:
        print("note: no administrator set: the first person to sign in becomes it. On a server open")
        print("      to the network, run the installer again with --admin NAME before starting it.")
    install_mode.save(cfg)


if __name__ == "__main__":
    cmd, args = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    if cmd == "stamp" and args:
        print(stamp(args))
    elif cmd == "ort" and args:
        sys.exit(0 if ort_ok(args[0], args[1] if len(args) > 1 else "") else 1)
    elif cmd == "config" and args:
        name = args[args.index("--admin") + 1] if "--admin" in args[:-1] else None
        config(args[0], name)
    else:
        print(__doc__)
        sys.exit(2)