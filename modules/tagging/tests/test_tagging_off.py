"""! @file
@brief The app with the tagging module off: no tagging service, feature, table or route;
upload metadata tags are skipped, and the keywords another program wrote into a sidecar
(dc:subject, the mwg-kw tree) are carried over verbatim by every sidecar rewrite."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# What the app process with the module off reports (one RESULT line of JSON).
_OFF_SCRIPT = '''
    import io, json, os
    import manager
    manager.state["auth"]["enabled"] = False
    from cimtest import png_bytes
    h, c, out = manager.module_host, manager.app.test_client(), {}
    out["service"] = h.get_service("tagging") is not None
    out["feature"] = h.feature_api("tagging") is not None
    out["table"] = "file_tags" in h.table_kinds()
    out["route"] = c.get("/api/tagging/file", query_string={"filename": "x"}).status_code
    r = c.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=80)), "off.png"), "mode": "sync",
               "metadata": json.dumps({"tags": ["offtag"]})}, content_type="multipart/form-data")
    j = r.get_json()
    out["upload"] = bool(j.get("success", True))
    rel = j["filename"]
    side = os.path.splitext(manager.get_safe_path(manager.MEDIA_DIR, rel))[0] + ".xmp"
    with open(side, encoding="utf-8") as f:
        out["upload_tag"] = "offtag" in f.read()
    out["patch"] = manager.update_file(rel, xmp={"dc.subject": ["kept_kw"]})["success"]
    out["rewrite"] = manager.update_file(rel, set={"regions": []}, force=True)["success"]
    with open(side, encoding="utf-8") as f:
        out["kept"] = "kept_kw" in f.read()
    out["page"] = c.get("/").status_code
    print("RESULT " + json.dumps(out))
'''


def _run_without(module, script, tmp_path):
    """! @brief Run `script` in a fresh app process whose config turns `module` off.
    @return the dict the script printed after "RESULT "."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "app_config.json").write_text(json.dumps({"modules": {module: False}}))
    models = os.path.join(ROOT, "models")
    if os.path.isdir(models):
        os.symlink(models, work / "models", target_is_directory=True)
    head = (f"ROOT = {ROOT!r}\nimport sys; sys.path.insert(0, ROOT); "
            f"sys.path.insert(0, {os.path.join(ROOT, 'tests')!r})\n")
    p = subprocess.run([sys.executable, "-c", head + textwrap.dedent(script)], cwd=str(work),
                       capture_output=True, text=True, timeout=600)
    line = next((x for x in p.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, f"no result (exit {p.returncode}):\n{p.stdout[-3000:]}\n{p.stderr[-3000:]}"
    return json.loads(line[len("RESULT "):])


def test_app_with_the_module_off(tmp_path):
    out = _run_without("tagging", _OFF_SCRIPT, tmp_path)
    assert out["service"] is False and out["feature"] is False and out["table"] is False
    assert out["route"] == 404
    assert out["upload"] is True and out["upload_tag"] is False
    assert out["patch"] is True and out["rewrite"] is True and out["kept"] is True
    assert out["page"] == 200
