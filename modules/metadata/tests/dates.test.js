// Metadata front end: the "Date taken" row in the editor pane.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("metadata");

const DATE = { success: true, filename: "a.jxl", datetime: "2019-07-04T15:30:00", offset: "+02:00",
  source: "DateTimeOriginal", fields_present: ["DateTimeOriginal"], buckets: { d_original: "2019-07-04" },
  fields: ["DateTimeOriginal", "CreateDate", "photoshop:DateCreated", "exif:DateTimeOriginal", "xmp:CreateDate"],
  default_fields: ["DateTimeOriginal", "photoshop:DateCreated", "exif:DateTimeOriginal"] };

test("the Date taken row shows the file's date and saves an edit", { skip }, async () => {
  const b = page({ modules: ["metadata"] });
  assert.deepEqual(b.errors, []);
  b.api.on("/api/metadata/date", DATE);
  b.api.on("POST /api/metadata/date", { success: true, datetime: "2019-07-04T18:30:00", offset: "+05:00" });
  await b.tick(10);
  const row = b.document.getElementById("meta_date_row");
  assert.ok(row, "row inserted under the description");
  b.run(`runFileMetaHooks({}, "a.jxl")`);
  await b.tick(20);
  assert.match(b.document.getElementById("meta_date_value").textContent, /2019-07-04 15:30:00\s+\+02:00/);
  b.run("metaDateEdit()");
  assert.equal(b.document.getElementById("meta_date_d").value, "2019-07-04");
  assert.equal(b.document.getElementById("meta_date_tz").value, "+02:00");
  b.document.getElementById("meta_date_tz").value = "+05:00";
  b.document.getElementById("meta_date_instant").checked = true;
  b.run("metaDateSave()");
  await b.tick(20);
  const sent = b.api.last("/api/metadata/date", "POST");
  assert.ok(sent, "POST /api/metadata/date");
  const body = sent.body;
  assert.equal(body.offset, "+05:00");
  assert.equal(body.tz_mode, "keep_instant");
  assert.equal(body.from_offset, "+02:00");
  assert.deepEqual(body.fields, DATE.default_fields);
});
