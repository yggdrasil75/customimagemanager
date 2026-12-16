// Metadata front end: the "Date taken" row under the description and its editor. Both are
// declared in modules/metadata/dates.py (no script of their own): the core's kit renderer
// draws the row as a strip and Edit opens the declared dialog with date / time pickers.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("metadata");
const V = (pid, bid) => `/api/ui/metadata/panel/${pid}/${bid}/view`;

test("the Date taken row shows the file's date; Edit opens the declared editor and saves", { skip }, async () => {
  const b = page({ modules: ["metadata"] });
  assert.deepEqual(b.errors, []);
  b.api.on(V("metadata_date_row", "row"), c => ({ success: true, hidden: !c.query.filename,
    lines: ["Date taken: 2019-07-04 15:30:00 +02:00 (DateTimeOriginal)"],
    actions: [{ label: "Edit", open: "metadata_date" }] }));
  b.api.on(V("metadata_date", "now"), { success: true, lines: ["2019-07-04 15:30:00 +02:00"],
    options: { fields: [["DateTimeOriginal", "EXIF DateTimeOriginal"], ["xmp:CreateDate", "XMP xmp:CreateDate"]] },
    forms: { edit: { values: { date: "2019-07-04", time: "15:30:00", zone: "+02:00", tz_mode: "keep_local",
                               from_offset: "+02:00", fields: ["DateTimeOriginal"] } } } });
  b.api.on("POST /api/ui/metadata/panel/metadata_date/edit/save", { success: true, refile: true,
    message: "Date set to 2019-07-04 18:30:00 +05:00" });
  await b.tick(60);
  const strip = b.document.querySelector('[data-ext-area="description_fields"] [data-panel-strip="metadata_date_row"]');
  assert.ok(strip, "the row under the description");
  b.run(`window.currentFile = "a.jxl"; runFileMetaHooks({}, "a.jxl")`);
  await b.tick(40);
  assert.equal(b.api.last(V("metadata_date_row", "row")).query.filename, "a.jxl");
  assert.match(strip.textContent, /2019-07-04 15:30:00 \+02:00/);
  [...strip.querySelectorAll("[data-row-act]")].find(x => x.textContent === "Edit").click();
  await b.tick(40);
  const date = b.document.querySelector('input[data-k="date"]');
  const time = b.document.querySelector('input[data-k="time"]');
  assert.ok(date && time, "the declared editor");
  assert.equal(date.type, "date", "the browser's date picker (core date kind)");
  assert.equal(time.type, "time");
  assert.equal(date.value, "2019-07-04");
  const zone = date.closest(".fixed").querySelector('select[data-k="zone"]');
  zone.value = "+05:00"; zone.dispatchEvent(new b.window.Event("change"));
  const mode = date.closest(".fixed").querySelector('select[data-k="tz_mode"]');
  mode.value = "keep_instant"; mode.dispatchEvent(new b.window.Event("change"));
  const dlg = date.closest(".fixed");                     // the dialog (other panels have a Save too)
  [...dlg.querySelectorAll("[data-act]")].find(x => x.dataset.act === "save").click();
  await b.tick(40);
  const sent = b.api.last("/api/ui/metadata/panel/metadata_date/edit/save", "POST");
  assert.ok(sent, "saved through the declared action");
  assert.equal(sent.body.zone, "+05:00");
  assert.equal(sent.body.tz_mode, "keep_instant");
  assert.equal(sent.body.from_offset, "+02:00");
  assert.equal(sent.body.filename, "a.jxl");
});
