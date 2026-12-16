"""! @file
@brief The declared EXIF / IPTC / XMP tabs (editors.py): what every front end draws for
the open file, EXIF's save of the changed tags only, and a reader's read-only view."""
import pytest
from cimtest import signed_in_as

from modules.metadata import editors


def _panel(client, pid):
    ui = client.get("/api/module_ui").get_json()
    p = next(p for p in ui["panels"] if p["id"] == pid)
    status = next(b for b in p["blocks"] if b["type"] == "status")["url"]
    form = next(b for b in p["blocks"] if b["type"] == "form")
    return status, form


def _view(client, url, fn, **flags):
    q = "".join(f"&{k}=true" for k, v in flags.items() if v)
    return client.get(f"{url}?filename={fn}{q}").get_json()


@pytest.mark.parametrize("kind", ["exif", "iptc", "xmp"])
def test_each_tab_is_a_declared_controls_panel(client, upload, kind):
    """The old pane templates and scripts are gone: the tab is a panel at place controls."""
    ui = client.get("/api/module_ui").get_json()
    assert kind not in [t["id"] for t in ui["controls_tabs"]]
    p = next(p for p in ui["panels"] if p["id"] == kind)
    assert p["place"] == "controls" and p["feature"] == "meta." + kind
    status, _form = _panel(client, kind)
    fn = upload(seed=611)
    v = _view(client, status, fn)
    assert v.get("success") is not False and len(v["lines"]) >= 2
    full = _view(client, status, fn, show_empty=True)
    assert len(full["forms"]["edit"]["fields"]) > len(v["forms"]["edit"]["fields"]), "Show empty fields"


def test_exif_save_writes_only_changed_tags(client, upload):
    status, form = _panel(client, "exif")
    save = next(a for a in form["actions"] if a["id"] == "save")["url"]
    fn = upload(seed=612)
    v = _view(client, status, fn, show_empty=True)["forms"]["edit"]
    kinds = {f["key"]: f["kind"] for f in v["fields"] if f.get("editable", True)}
    artist = next(k for k in kinds if k.endswith("__Artist"))
    assert kinds[artist] in ("text", "textarea")
    assert client.post(save, json={"filename": fn, **v["values"]}).get_json()["message"] == "Nothing changed."
    r = client.post(save, json={"filename": fn, artist: "CIM Tester"}).get_json()
    assert r["success"] and r.get("refile"), r
    after = _view(client, status, fn)["forms"]["edit"]["values"]
    assert after[artist] == "CIM Tester"


def test_a_reader_sees_read_only_fields(app, client, upload):
    status, _form = _panel(client, "exif")
    fn = upload(seed=613)
    viewer = {"id": 98, "username": "meta_viewer", "is_admin": False,
              "features": {"meta.exif": 1, "metadata_tabs": 1}}
    with signed_in_as(app, viewer):
        v = _view(client, status, fn, show_empty=True)["forms"]["edit"]
    assert v["fields"] and all(f.get("editable") is False for f in v["fields"])


def test_exif_dates_use_the_core_datetime_kind():
    assert editors.exif_to_field("2019:07:04 15:30:00") == "2019-07-04T15:30:00"
    assert editors.field_to_exif("2019-07-04T15:30") == "2019:07:04 15:30:00"
    assert editors.field_to_exif("") == ""
