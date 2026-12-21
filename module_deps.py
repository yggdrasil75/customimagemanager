#!/usr/bin/env python3
"""! @file
@brief Start-time module dependency check (run.sh / run.bat): installs the pip deps
of enabled modules that declare them, then reports what is still missing.

A dep whose automatic install failed is not tried again at every start (a package
with no wheel for this machine would be downloaded and built each time); it is tried
again when the module is enabled again in Settings -> Modules, after an update, or with

    python module_deps.py --retry
"""
import logging
import sys

logging.basicConfig(level=logging.WARNING, format="%(message)s")
logging.getLogger("modules.loader").setLevel(logging.INFO)   # pip progress only

from modules import registry  # noqa: E402

got = registry.install_all_deps(retry="--retry" in sys.argv[1:])
for mid, pk in got.items():
    print(f"installed for {mid}: {' '.join(pk)}")
for mid, pk in registry.missing_pip().items():
    if registry.is_enabled(mid):
        print(f"warn: {mid} still missing {', '.join(pk)} (module will be off); the app runs on "
              f"{sys.executable}: install there with \"{sys.executable}\" -m pip install {' '.join(pk)}")
for mid, pk in registry.missing_pip(optional=True).items():
    if registry.is_enabled(mid):
        print(f"note: {mid} without optional {', '.join(pk)} (its features that need them are off)")
failed = registry.install_failures()
if failed:
    print(f"warn: {len(failed)} module dependencies failed to install "
          f"({', '.join(f['package'] for f in failed)}); the admins are told at their next sign-in. "
          f"Retry: \"{sys.executable}\" module_deps.py --retry")