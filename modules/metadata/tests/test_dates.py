"""! @file
@brief Metadata module: the taken-date editor (EXIF + XMP write, time-zone modes,
date buckets). Hierarchical tags live in the tagging module (modules/tagging/tests)."""
import os

import pyexiv2

from cimtest import media_path


def _sidecar(fn):
    with pyexiv2.Image(os.path.splitext(media_path(fn))[0] + ".xmp") as im:
        return im.read_xmp()


def _row(host, fn):
    return host.db().execute("SELECT * FROM files WHERE rel_path=?", (fn,)).fetchone()


# -- dates ---------------------------------------------------------------------------
def test_date_write_round_trip(client, host, upload):
    from modules.metadata import exif_import
    fn = upload(seed=961, name="when.png")
    r = client.post("/api/metadata/date", json={"filename": fn, "datetime": "2019-07-04T15:30:00",
                                                "offset": "+02:00"})
    j = r.get_json()
    assert r.status_code == 200 and j["success"], j
    assert j["datetime"] == "2019-07-04T15:30:00" and j["offset"] == "+02:00"
    # the files row follows: d_original (EXIF / exif:DateTimeOriginal), d_actual (photoshop)
    row = _row(host, fn)
    assert row["d_original"] == "2019-07-04" and row["d_actual"] == "2019-07-04"
    assert j["buckets"]["d_original"] == "2019-07-04"
    v = exif_import.read_values(media_path(fn))
    assert v.get("OffsetTimeOriginal") == "+02:00"
    assert str(v.get("DateTimeOriginal")).replace("-", ":").replace("T", " ").startswith("2019:07:04 15:30:00")
    x = _sidecar(fn)
    assert x["Xmp.photoshop.DateCreated"].startswith("2019-07-04T15:30:00")
    assert x["Xmp.exif.DateTimeOriginal"] == "2019-07-04T15:30:00+02:00"
    g = client.get("/api/metadata/date", query_string={"filename": fn}).get_json()
    assert g["datetime"] == "2019-07-04T15:30:00" and g["offset"] == "+02:00", g
    # EXIF undo history keeps working
    hist = client.post("/api/exif/history", json={"filename": fn}).get_json()
    assert any("DateTimeOriginal" in h["field"] for h in hist["history"]), hist
    # a later date replaces an earlier one (the bucket keeps the earliest of its fields)
    j = client.post("/api/metadata/date", json={"filename": fn, "datetime": "2021-01-02T03:04:05",
                                                "offset": None}).get_json()
    assert j["success"] and j["offset"] is None, j
    assert _row(host, fn)["d_original"] == "2021-01-02"
    g = client.get("/api/metadata/date", query_string={"filename": fn}).get_json()
    assert g["datetime"] == "2021-01-02T03:04:05" and g["offset"] is None, g


def test_date_digitized_field_and_service(host, upload):
    fn = upload(seed=962, name="dig.png")
    svc = host.get_service("metadata")
    out = svc.set_date(fn, "2018-05-06T07:08:09", "-05:30",
                       fields=["DateTimeOriginal", "CreateDate", "xmp:CreateDate"])
    assert out["success"], out
    row = _row(host, fn)
    assert row["d_original"] == "2018-05-06" and row["d_digitized"] == "2018-05-06"
    assert host.get_service("metadata.set_date") is svc.set_date


def test_timezone_mode_semantics(client, host, upload):
    fn = upload(seed=963, name="tz.png")
    post = lambda **b: client.post("/api/metadata/date", json={"filename": fn, **b}).get_json()
    assert post(datetime="2020-06-01T12:00:00", offset="+02:00")["success"]
    # keep the instant: 12:00 at +02:00 is 15:00 at +05:00
    j = post(datetime="2020-06-01T12:00:00", offset="+05:00", tz_mode="keep_instant")
    assert j["success"] and (j["datetime"], j["offset"]) == ("2020-06-01T15:00:00", "+05:00"), j
    # keep the local time: only the zone changes
    j = post(datetime="2020-06-01T15:00:00", offset="-03:00", tz_mode="keep_local")
    assert (j["datetime"], j["offset"]) == ("2020-06-01T15:00:00", "-03:00"), j
    # an explicit old zone; crossing midnight moves the date bucket too
    j = post(datetime="2020-06-01T23:30:00", offset="+09:00", tz_mode="keep_instant", from_offset="+00:00")
    assert (j["datetime"], j["offset"]) == ("2020-06-02T08:30:00", "+09:00"), j
    assert _row(host, fn)["d_original"] == "2020-06-02"


def test_date_bad_input_is_400(client, upload):
    fn = upload(seed=964, name="bad.png")
    post = lambda **b: client.post("/api/metadata/date", json={"filename": fn, **b})
    assert post(datetime="2020-13-01T00:00:00", offset=None).status_code == 400
    assert post(datetime="yesterday", offset=None).status_code == 400
    assert post(datetime="2020-01-01T00:00:00", offset="+2").status_code == 400
    assert post(datetime="2020-01-01T00:00:00", offset="+15:00").status_code == 400
    assert post(datetime="2020-01-01T00:00:00", offset=None, fields=["Nope"]).status_code == 400
    assert post(datetime="2020-01-01T00:00:00", offset="+01:00", tz_mode="sideways").status_code == 400
    # keep_instant without a known zone
    assert post(datetime="2020-01-01T00:00:00", offset="+01:00", tz_mode="keep_instant").status_code == 400
    r = client.post("/api/metadata/date", json={"filename": "no/such.jxl", "datetime": "2020-01-01T00:00:00"})
    assert r.status_code == 404


def test_exif_date_fields_validate():
    from modules.metadata import exif_export as ee, exif_fields as ef
    _, dto = ef.field_by_tagname("DateTimeOriginal")
    _, off = ef.field_by_tagname("OffsetTimeOriginal")
    assert ee._coerce(dto, "2020:01:02 03:04:05") == ("2020:01:02 03:04:05", None)
    assert ee._coerce(dto, "2020-01-02")[1]
    assert ee._coerce(off, "+02:00") == ("+02:00", None)
    assert ee._coerce(off, "2h")[1]
