#!/usr/bin/env python3
"""! @file
@brief Build the portable release for the machine this runs on (see portable.py).

    python packaging/build_portable.py     # -> dist/CustomImageManager-v<version>-<os>-<arch>/ + archive

The result is a normal source install that brings what install.sh / install.bat
would otherwise fetch or ask for:
    python/   a relocatable CPython (python-build-standalone) with
              requirements-ultralight.txt and requirements-desktop.txt installed
    tools/    cjxl / djxl / jxlinfo, ffmpeg / ffprobe and the Tailwind CLI
    static/vendor/, static/tailwindcss.js   the vendored front-end files
so run.sh / run.bat (server) and run_desktop.sh / run_desktop.bat (desktop) work
as they do in any install, modules pip-install their deps into python/ when
enabled, install.sh cuda (or install.bat) makes a venv from it for the ML
backends, and update.sh / update.bat update it without git (portable.py).

Tools per platform (--tools auto):
    linux x86_64   libjxl's static release + BtbN's shared ffmpeg build
    linux aarch64  cjxl from the system (apt libjxl-tools) with its libraries,
                   rpath set to tools/lib, + BtbN's shared ffmpeg build
    windows        libjxl's static release + BtbN's shared ffmpeg build + WinSW (the
                   Windows service wrapper, tools/cim-service.exe)
--tools system bundles whatever cjxl / ffmpeg are on PATH (Linux).

The portable workflow then runs the test suite with the bundle's own Python, so a
release is only published when the suite passes on what users unpack.
"""

import argparse
import fnmatch
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import portable  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build")
DIST = os.path.join(ROOT, "dist")
CACHE = os.path.join(BUILD, "downloads")
EXE = ".exe" if os.name == "nt" else ""
LIBJXL = "v0.11.1"
TAILWIND = "v3.4.17"
## @brief WinSW (MIT): runs the server as a Windows service (service.py install --mode service);
## the .NET Framework 4.6.1 build every Windows 10+ has. Saved as tools/cim-service.exe.
WINSW = "v2.12.0"
## @brief python-build-standalone release and the CPython it carries.
PBS = "20251014"
CPYTHON = "3.12.12"
TOOLS = ("cjxl", "djxl", "jxlinfo", "ffmpeg", "ffprobe")
## @brief Vendored front-end files (install.sh fetches them from unpkg; npm has the same files).
VENDOR = [("three", "0.137.5", ["build/three.min.js", "examples/js/loaders/OBJLoader.js",
                                "examples/js/controls/OrbitControls.js"]),
          ("drawflow", "0.0.60", ["dist/drawflow.min.js", "dist/drawflow.min.css"]),
          ("swagger-ui-dist", "5.36.0", ["swagger-ui-bundle.js", "swagger-ui.css"])]
## @brief Left out of the staged app tree, at its top (data, dev and build files).
SKIP_TOP = {"media", "data", "models", "logs", "app_config.json", "tools", "venv", "python", "python.new",
            ".git", ".github", "build", "dist", "android", "tests", "gitpics", "packaging", "imports",
            "Dockerfile", "docker-compose.yml", ".dockerignore", "conftest.py", "pytest.ini",
            "run_tests.sh", "run_tests.bat", ".pytest_cache", ".gitattributes", ".gitignore",
            "cookies.txt", "tiers_config.json"}
## @brief Left out at any depth.
SKIP_ANY = ("__pycache__", "node_modules", "*.so", "*.pyd", "*.pyc", "tests")
## @brief Libraries every Linux has: never copied next to a bundled tool.
GLIBC_LIBS = ("linux-vdso", "ld-linux", "libc.so", "libm.so", "libdl.so", "librt.so", "libpthread.so",
              "libresolv.so", "libutil.so", "libmvec.so")


def log(msg):
    print("==> " + msg, flush=True)


def run(cmd, **kw):
    print("+ " + " ".join(str(c) for c in cmd), flush=True)
    subprocess.check_call(cmd, **kw)


platform_tag = portable.platform_tag


def download(url, name=None):
    """! @brief A file from `url`, cached in build/downloads. @return its path."""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, name or url.rsplit("/", 1)[-1])
    if os.path.isfile(path) and os.path.getsize(path):
        return path
    log("download " + url)
    req = urllib.request.Request(url, headers={"User-Agent": "cim-build"})
    with urllib.request.urlopen(req, timeout=600) as r, open(path + ".part", "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(path + ".part", path)
    return path


def members(archive):
    """! @brief (name, reader) for every file in a .zip / .tar.* archive."""
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for n in z.namelist():
                if not n.endswith("/"):
                    yield n, (lambda n=n: z.read(n))
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                if m.isfile():
                    yield m.name, (lambda m=m: t.extractfile(m).read())


def extract(archive, wanted, dest):
    """! @brief Copy the files of `archive` whose base name is in `wanted` into dest (executable)."""
    got = []
    for name, read in members(archive):
        base = name.rsplit("/", 1)[-1]
        if base in wanted:
            out = os.path.join(dest, base)
            with open(out, "wb") as f:
                f.write(read())
            os.chmod(out, 0o755)
            got.append(base)
    return got


def github_asset(repo, tag, pattern):
    """! @brief Name of the newest asset of a release matching `pattern` (GitHub API), or None.
    Uses GITHUB_TOKEN when set (Actions); a blocked or rate-limited API answers None."""
    req = urllib.request.Request("https://api.github.com/repos/{}/releases/{}".format(repo, tag),
                                 headers={"User-Agent": "cim-build", "Accept": "application/vnd.github+json"})
    if os.environ.get("GITHUB_TOKEN"):
        req.add_header("Authorization", "Bearer " + os.environ["GITHUB_TOKEN"])
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            names = [a["name"] for a in json.load(r).get("assets", [])]
    except Exception:
        return None
    hits = sorted((n for n in names if fnmatch.fnmatch(n, pattern)),
                  key=lambda n: [int(x) for x in re.findall(r"\d+", n)[:2]] or [0])
    return hits[-1] if hits else None


# -- staging the app tree -------------------------------------------------------------
def _ignore(top):
    any_ = shutil.ignore_patterns(*SKIP_ANY)

    def ignore(folder, names):
        out = set(any_(folder, names))
        if os.path.abspath(folder) == os.path.abspath(top):
            out |= SKIP_TOP & set(names)
        return out
    return ignore


def stage_app(dest):
    """! @brief Copy the app's files (no data, dev files or compiled helpers) to dest."""
    log("staging the app tree")
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    shutil.copytree(ROOT, dest, ignore=_ignore(ROOT))
    for d in ("static/build",):
        shutil.rmtree(os.path.join(dest, d), ignore_errors=True)
    for f in ("static/tailwind.css",):
        if os.path.exists(os.path.join(dest, f)):
            os.remove(os.path.join(dest, f))
    for sh in glob.glob(os.path.join(dest, "*.sh")):
        os.chmod(sh, 0o755)          # the launchers, whatever mode the checkout gave them


def vendor_js(app):
    """! @brief The vendored JS of install.sh, from the npm registry tarballs."""
    out = os.path.join(app, "static", "vendor")
    os.makedirs(out, exist_ok=True)
    for pkg, ver, files in VENDOR:
        tgz = download("https://registry.npmjs.org/{0}/-/{0}-{1}.tgz".format(pkg, ver))
        with tarfile.open(tgz) as t:
            for f in files:
                data = t.extractfile("package/" + f).read()
                with open(os.path.join(out, os.path.basename(f)), "wb") as fh:
                    fh.write(data)
    log("vendored JS: " + ", ".join(sorted(os.listdir(out))))


def tailwind(app):
    """! @brief The Tailwind CLI into tools/ (what install.sh fetches: manager.py compiles the
    stylesheet at start with it) and the in-browser fallback static/tailwindcss.js."""
    name = {"linux-x86_64": "tailwindcss-linux-x64", "linux-aarch64": "tailwindcss-linux-arm64",
            "windows-x86_64": "tailwindcss-windows-x64.exe"}.get(platform_tag())
    if not name:
        raise SystemExit("no Tailwind CLI for " + platform_tag())
    cli = download("https://github.com/tailwindlabs/tailwindcss/releases/download/{}/{}".format(TAILWIND, name))
    out = os.path.join(app, "tools", "tailwindcss" + EXE)
    shutil.copy2(cli, out)
    os.chmod(out, 0o755)
    try:
        shutil.copy2(download("https://cdn.tailwindcss.com/3.4.17", "tailwindcss-3.4.17.js"),
                     os.path.join(app, "static", "tailwindcss.js"))
    except Exception as e:      # install.sh treats it as optional too: the CLI is the main path
        log("warn: static/tailwindcss.js not fetched ({})".format(e))


def bundle_python(app):
    """! @brief python/: python-build-standalone's CPython with the core and desktop deps."""
    triple = {"linux-x86_64": "x86_64-unknown-linux-gnu", "linux-aarch64": "aarch64-unknown-linux-gnu",
              "windows-x86_64": "x86_64-pc-windows-msvc"}[platform_tag()]
    name = "cpython-{}+{}-{}-install_only.tar.gz".format(CPYTHON, PBS, triple)
    tgz = download("https://github.com/astral-sh/python-build-standalone/releases/download/{}/{}".format(PBS, name))
    shutil.rmtree(os.path.join(app, "python"), ignore_errors=True)
    with tarfile.open(tgz) as t:          # its top folder is python/
        t.extractall(app, filter="tar") if hasattr(tarfile, "tar_filter") else t.extractall(app)
    py = os.path.join(app, "python", "python.exe" if os.name == "nt" else "bin/python")
    run([py, "-m", "pip", "install", "-q", "--upgrade", "pip", "wheel"])
    run([py, "-m", "pip", "install", "-q", "-r", os.path.join(app, "requirements-ultralight.txt"),
         "-r", os.path.join(app, "requirements-desktop.txt")])
    # patchelf (Linux) for the tool bundling below; a build-only tool, kept out of the release
    if sys.platform.startswith("linux") and not shutil.which("patchelf"):
        run([sys.executable, "-m", "pip", "install", "-q", "--target", os.path.join(BUILD, "patchelf"), "patchelf"])
        os.environ["PATH"] = os.path.join(BUILD, "patchelf", "bin") + os.pathsep + os.environ["PATH"]
    return py


# -- tools ------------------------------------------------------------------------------
def tools_release(dest, tag):
    """! @brief cjxl & co. from libjxl's release, ffmpeg & ffprobe from BtbN's builds."""
    jxl = {"linux-x86_64": "jxl-linux-x86_64-static-{}.tar.gz".format(LIBJXL),
           "windows-x86_64": "jxl-x64-windows-static.zip"}.get(tag)
    if jxl:
        extract(download("https://github.com/libjxl/libjxl/releases/download/{}/{}".format(LIBJXL, jxl)),
                {t + EXE for t in ("cjxl", "djxl", "jxlinfo")}, dest)
    else:
        bundle_system(dest, ("cjxl", "djxl", "jxlinfo"))
    plat = {"linux-x86_64": "linux64", "linux-aarch64": "linuxarm64", "windows-x86_64": "win64"}[tag]
    ext = "zip" if plat == "win64" else "tar.xz"
    # the shared build: ffmpeg and ffprobe share one copy of the codec libraries (the static
    # build carries them twice, 150 MB more). Newest release branch (ffmpeg-n8.1-latest-...);
    # the rolling master build when the API is out of reach.
    name = github_asset("BtbN/FFmpeg-Builds", "latest", "ffmpeg-n*-latest-{}-gpl-shared-*.{}".format(plat, ext)) \
        or "ffmpeg-master-latest-{}-gpl-shared.{}".format(plat, ext)
    extract_ffmpeg(download("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/" + name), dest)
    if tag.startswith("windows"):
        shutil.copy(download("https://github.com/winsw/winsw/releases/download/{}/WinSW.NET461.exe".format(WINSW)),
                    os.path.join(dest, "cim-service.exe"))


def extract_ffmpeg(archive, dest):
    """! @brief ffmpeg / ffprobe and their libraries from a BtbN shared build: on Windows the
    DLLs beside the .exe files, elsewhere lib/ (symlinks kept) with the rpath set to it."""
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for n in z.namelist():
                base = n.rsplit("/", 1)[-1]
                if "/bin/" in n and (base in ("ffmpeg.exe", "ffprobe.exe") or base.endswith(".dll")):
                    with open(os.path.join(dest, base), "wb") as f:
                        f.write(z.read(n))
        return
    lib = os.path.join(dest, "lib")
    os.makedirs(lib, exist_ok=True)
    with tarfile.open(archive) as t:
        for m in t.getmembers():
            base = m.name.rsplit("/", 1)[-1]
            if "/bin/" in m.name and base in ("ffmpeg", "ffprobe") and m.isfile():
                out = os.path.join(dest, base)
            elif "/lib/" in m.name and ".so" in base and (m.isfile() or m.issym()):
                out = os.path.join(lib, base)
            else:
                continue
            if os.path.lexists(out):
                os.remove(out)
            if m.issym():
                os.symlink(m.linkname, out)
                continue
            with open(out, "wb") as f:
                f.write(t.extractfile(m).read())
            os.chmod(out, 0o755)
    for b in ("ffmpeg", "ffprobe"):
        # DT_RPATH (--force-rpath), not RUNPATH: it also finds the libraries' own dependencies
        run(["patchelf", "--force-rpath", "--set-rpath", "$ORIGIN/lib", os.path.join(dest, b)])


def _ldd(path):
    """! @brief {soname: resolved path} of a Linux binary's libraries; None for a missing one."""
    out = subprocess.run(["ldd", path], capture_output=True, text=True).stdout
    libs = {}
    for line in out.splitlines():
        m = re.match(r"\s*(\S+)\s+=>\s+(not found|\S+)", line)
        if m:
            libs[m.group(1)] = None if m.group(2) == "not found" else m.group(2)
    return libs


def bundle_system(dest, names):
    """! @brief Copy tools from PATH into dest with the libraries they need beside them
    (Linux: tools/lib + rpath $ORIGIN/lib via patchelf)."""
    for n in names:
        src = shutil.which(n)
        if not src:
            raise SystemExit("{} not found on PATH (Linux: apt install libjxl-tools ffmpeg; ".format(n))
        out = os.path.join(dest, n)
        shutil.copy2(os.path.realpath(src), out)
        os.chmod(out, 0o755)
        libdir = os.path.join(dest, "lib")
        os.makedirs(libdir, exist_ok=True)
        todo = [os.path.realpath(src)]
        seen = set()
        while todo:
            for soname, path in _ldd(todo.pop()).items():
                if soname.startswith(GLIBC_LIBS) or soname in seen:
                    continue
                if path is None:
                    raise SystemExit("{}: library {} not found".format(n, soname))
                seen.add(soname)
                shutil.copy2(os.path.realpath(path), os.path.join(libdir, soname))
                os.chmod(os.path.join(libdir, soname), 0o755)
                todo.append(path)
        run(["patchelf", "--force-rpath", "--set-rpath", "$ORIGIN/lib", out])
        for lib in os.listdir(libdir):
            if not os.path.islink(os.path.join(libdir, lib)) and lib in seen:
                run(["patchelf", "--force-rpath", "--set-rpath", "$ORIGIN", os.path.join(libdir, lib)])


def verify_tools(dest):
    """! @brief Every tool starts from the bundle alone; nothing points outside it."""
    env = dict(os.environ, PATH=dest + os.pathsep + ("C:\\Windows\\System32" if os.name == "nt" else "/usr/bin:/bin"))
    for t in TOOLS:
        exe = os.path.join(dest, t + EXE)
        if not os.path.isfile(exe):
            raise SystemExit("tool missing from the bundle: " + t)
        arg = "-version" if t.startswith("ff") else "--version"
        r = subprocess.run([exe, arg], capture_output=True, text=True, env=env, timeout=60)
        first = (r.stdout or r.stderr).strip().splitlines()[:1]
        if r.returncode not in (0, 1) or not first:
            raise SystemExit("{} does not run: {}".format(t, (r.stderr or "")[-400:]))
        print("    {:8} {}".format(t, first[0][:90]), flush=True)
        if sys.platform.startswith("linux"):
            missing = [s for s, p in _ldd(exe).items() if p is None]
            if missing:
                raise SystemExit("{} needs libraries the bundle lacks: {}".format(t, missing))


def tools(app, how):
    """! @brief app/tools for this platform (see the file comment)."""
    dest = os.path.join(app, "tools")
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(dest)
    if how == "none":
        log("tools: none (--tools none)")
        return
    tag = platform_tag()
    if how == "auto":
        how = "release"
    log("tools ({}): {}".format(how, ", ".join(TOOLS)))
    if how == "system":
        bundle_system(dest, TOOLS)
    else:
        tools_release(dest, tag)
    verify_tools(dest)


# -- the release ----------------------------------------------------------------------
def archive(folder):
    """! @brief folder -> folder.zip (Windows) or folder.tar.gz (keeps exec bits and symlinks)."""
    base = os.path.basename(folder)
    if os.name == "nt":
        out = folder + ".zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for d, _, files in os.walk(folder):
                for fn in files:
                    p = os.path.join(d, fn)
                    z.write(p, os.path.join(base, os.path.relpath(p, folder)))
    else:
        out = folder + ".tar.gz"
        with tarfile.open(out, "w:gz") as t:
            t.add(folder, arcname=base)
    log("archive {} ({:.0f} MB)".format(out, os.path.getsize(out) / 1e6))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--tools", choices=["auto", "release", "system", "none"], default="auto")
    p.add_argument("--no-archive", action="store_true")
    a = p.parse_args()
    version = portable.installed_version(ROOT)
    name = portable.archive_name(version)
    folder = os.path.join(DIST, name[:name.index(".tar") if ".tar" in name else name.index(".zip")])
    stage_app(folder)
    vendor_js(folder)
    bundle_python(folder)
    tools(folder, a.tools)
    tailwind(folder)
    for d in ("media", "data", "logs", "models"):
        os.makedirs(os.path.join(folder, d), exist_ok=True)
    log("built " + folder)
    if not a.no_archive:
        archive(folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())