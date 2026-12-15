"""! @file
@brief The app with the rating module off: no rating service, feature, table, route or
search token; a rating another program put in the file stays there (EXIF edits still go
through the metadata module) and the core reads no rating of its own."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# What the app process with the module off reports (one RESULT line of JSON).
_OFF_SCRIPT = '''
    import io, json
    import manager
    manager.state["auth"]["enabled"] = False
    from cimtest import png_bytes
    h, c, out = manager.module_host, manager.app.test_client(), {}
    out["service"] = h.get_service("rating") is not None
    out["feature"] = h.feature_api("rating") is not None
    out["table"] = "ratings" in h.table_kinds()
    out["route"] = c.post("/api/rating/set", json={}).status_code
    out["token"] = "rating:" in h.search_types
    r = c.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=79)), "off.png"), "mode": "sync"},
               content_type="multipart/form-data")
    rel = r.get_json()["filename"]
    out["exif_write"] = manager.update_file(rel, exif={"RatingPercent": 80})["success"]
    md = h.get_service("metadata")
    out["kept"] = str(md.read(rel, ["exif:RatingPercent"])["exif:RatingPercent"])
    fp = manager.get_safe_path(manager.MEDIA_DIR, rel)
    out["core_rating"] = "rating" in manager.read_metadata(fp)
    lst = c.get("/api/list", query_string={"q": "rating:>=3"}).get_json()
    out["list"] = bool(lst.get("success", True))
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
    out = _run_without("rating", _OFF_SCRIPT, tmp_path)
    assert out["service"] is False and out["feature"] is False and out["table"] is False
    assert out["route"] == 404 and out["token"] is False
    assert out["exif_write"] is True and out["kept"] == "80"
    assert out["core_rating"] is False and out["list"] is True and out["page"] == 200
