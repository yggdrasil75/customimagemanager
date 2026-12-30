// Filter builder in the gallery search box (search_filter.js): the box is the
// single source of truth - opening the form parses it, applying writes it back,
// and tokens the form does not own survive untouched.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("search_sort");

const INFO = { success: true, sections: [{ id: "search", title: "Search filters", rows: [
  { token: "date:<YYYY[-MM[-DD]]>" }, { token: "tag:..." }, { token: "-tag:..." }, { token: "name:..." }, { token: "kind:..." }, { token: "ext:..." },
  { token: "fav:..." }, { token: "exif:..." }, { token: "ratio:..." }, { token: "near:..." },
  { token: "rating:..." }, { token: "sort:...", help: "sort:<key> or sort:-<key> (descending); keys: path, tagcount, width - tagcount: the number of tags" }] }] };

function boot(info) {
  const b = page({ modules: ["search_sort"] });
  b.api.on("/api/info", info || INFO);
  b.api.on("/api/search_sort/kinds", { success: true, kinds: [{ id: "photo", label: "Photos", exts: ["jxl", "png"] },
    { id: "video", label: "Videos", exts: ["mp4"] }, { id: "book", label: "Books", exts: ["epub", "pdf"] }] });
  b.api.on("/api/search_sort/values", { success: true, values: [{ value: "Canon EOS R5", count: 2 }] });
  return b;
}

const QUERY = "beach sort:-date tagpath:cat date:2024-01-01..2024-02-01 tag:sun -tag:rain name:alice " +
  "rating:>=4 kind:video exif:Model:Canon%EOS fav:yes ratio:portrait min>=512 path:x width>100";

test("opening the builder fills the fields from the box", { skip }, async () => {
  const b = boot();
  assert.deepEqual(b.errors, []);
  const $ = id => b.document.getElementById(id);
  assert.ok($("sf_btn"), "funnel icon in the search box");
  $("search_input").value = QUERY;
  $("sf_btn").click();
  assert.ok(!$("sf_pop").classList.contains("hidden"));
  assert.equal($("sf_text").value, "beach");
  assert.equal($("sf_date_field").value, "date");
  assert.equal($("sf_from").value, "2024-01-01");
  assert.equal($("sf_to").value, "2024-02-01");
  assert.equal($("sf_tags_in").value, "sun");
  assert.equal($("sf_tags_out").value, "rain");
  assert.equal($("sf_people").value, "alice");
  assert.equal($("sf_rating").value, "4");
  assert.equal($("sf_kind").value, "video");
  assert.equal($("sf_camera").value, "Canon EOS");
  assert.equal($("sf_fav").checked, true);
  assert.equal($("sf_orient").value, "portrait");
  assert.equal($("sf_min").value, "512");
  await b.tick(20);
  // rows follow /api/info: near: and rating: (the rating module's) are registered, location: is not
  const row = id => $(id).closest("[data-sf-need]");
  assert.ok(!row("sf_people").classList.contains("hidden"));
  assert.ok(!row("sf_near").classList.contains("hidden"));
  assert.ok(row("sf_location").classList.contains("hidden"));
  assert.ok(!row("sf_rating").classList.contains("hidden"));
  assert.ok(b.api.last("/api/search_sort/values"), "camera suggestions requested");
  assert.equal($("sf_camera_list").querySelectorAll("option").length, 1);
});

test("apply round-trips the query and keeps unknown tokens", { skip }, async () => {
  const b = boot();
  const $ = id => b.document.getElementById(id);
  $("search_input").value = QUERY;
  $("sf_btn").click();
  $("sf_apply").click();
  assert.equal($("search_input").value,
    "beach sort:-date tagpath:cat path:x width>100 date:2024-01-01..2024-02-01 name:alice tag:sun -tag:rain " +
    "rating:>=4 kind:video exif:Model:Canon%EOS fav:yes ratio:portrait min>=512");
  assert.ok($("sf_pop").classList.contains("hidden"));
  assert.ok($("sf_btn").classList.contains("sf-on"));

  // edit: open-ended date, a name with a space, drop a tag and the favorites filter
  $("sf_btn").click();
  $("sf_from").value = "";
  $("sf_people").value = "alice, Bob Smith";
  $("sf_tags_out").value = "";
  $("sf_fav").checked = false;
  $("sf_kind").value = "";
  $("sf_apply").click();
  const v = $("search_input").value;
  assert.match(v, /(^| )date:<=2024-02-01( |$)/);
  assert.match(v, /(^| )name:alice,Bob\*Smith( |$)/);
  assert.match(v, /(^| )tag:sun( |$)/);
  assert.doesNotMatch(v, /fav:|kind:|-rain/);
  assert.match(v, /^beach sort:-date tagpath:cat path:x width>100 /);

  // reopen: the edited box parses back to the same fields
  $("sf_btn").click();
  assert.equal($("sf_people").value, "alice, Bob*Smith");
  assert.equal($("sf_from").value, "");
  assert.equal($("sf_to").value, "2024-02-01");

  // clear drops only the builder's tokens
  $("sf_clear").click();
  assert.equal($("search_input").value, "sort:-date tagpath:cat path:x width>100");
  assert.ok(!$("sf_btn").classList.contains("sf-on"));
});

test("media lists what the server supports; file types follow it", { skip }, async () => {
  const b = boot();
  const $ = id => b.document.getElementById(id);
  $("search_input").value = "kind:book ext:epub|pdf";
  $("sf_btn").click();
  assert.equal($("sf_kind").value, "book", "kept before the list has arrived");
  await b.tick(20);
  const values = id => [...$(id).querySelectorAll("option")].map(o => o.value);
  assert.deepEqual(values("sf_kind"), ["", "photo", "video", "book"]);
  assert.equal($("sf_kind").value, "book");
  assert.equal($("sf_ext").value, "epub, pdf");
  assert.deepEqual(values("sf_ext_list"), ["epub", "pdf"]);
  $("sf_kind").value = "";
  $("sf_kind").dispatchEvent(new b.window.Event("change", { bubbles: true }));
  assert.equal(values("sf_ext_list").length, 5);
  $("sf_ext").value = ".CBZ mobi";
  $("sf_apply").click();
  assert.equal($("search_input").value, "ext:cbz|mobi");
});

test("advanced filters open beside the form, by themselves when one is set", { skip }, async () => {
  const b = boot();
  const $ = id => b.document.getElementById(id);
  $("sf_btn").click();
  assert.ok($("sf_adv").classList.contains("hidden"));
  $("sf_more").click();
  assert.ok(!$("sf_adv").classList.contains("hidden") && !$("sf_pop").classList.contains("hidden"));
  assert.ok($("sf_adv").contains($("sf_orient")) && $("sf_main").contains($("sf_ext")));
  $("sf_more").click();
  $("sf_btn").click();
  $("search_input").value = "ratio:tall";
  $("sf_btn").click();
  assert.ok(!$("sf_adv").classList.contains("hidden"));
});

test("a semantic query is kept whole until the form is filled", { skip }, async () => {
  const b = boot();
  const $ = id => b.document.getElementById(id);
  $("search_input").value = "sem:dog on a beach";
  $("sf_btn").click();
  assert.ok(!$("sf_sem_note").classList.contains("hidden"));
  assert.equal($("sf_text").value, "");
  $("sf_apply").click();
  assert.equal($("search_input").value, "sem:dog on a beach");
  $("sf_btn").click();
  $("sf_orient").value = "square";
  $("sf_apply").click();
  assert.equal($("search_input").value, "ratio:square");
});

test("tags: the tagging module's tag: tokens, quoted with a space; hidden without them", { skip }, async () => {
  let b = boot();
  let $ = id => b.document.getElementById(id);
  $("search_input").value = 'x tag:"location:usa|north carolina" -tag:dog';
  $("sf_btn").click();
  assert.equal($("sf_tags_in").value, "location:usa|north carolina");
  assert.equal($("sf_tags_out").value, "dog");
  assert.equal($("sf_text").value, "x");
  $("sf_tags_in").value = "character:hakurei reimu, cat";
  $("sf_apply").click();
  assert.equal($("search_input").value, 'x tag:"character:hakurei reimu" tag:cat -tag:dog');
  await b.tick(20);
  assert.ok(!$("sf_tags_in").closest("[data-sf-need]").classList.contains("hidden"));

  // tagging off: no tag: token, no tags row; a typed tag: token is kept as it is
  b = boot({ success: true, sections: [{ id: "search", rows: [{ token: "name:..." }] }] });
  $ = id => b.document.getElementById(id);
  $("search_input").value = "tag:cat";
  $("sf_btn").click();
  await b.tick(20);
  assert.ok($("sf_tags_in").closest("[data-sf-need]").classList.contains("hidden"));
  // likewise the rating module off: no rating: token, no rating row
  assert.ok($("sf_rating").closest("[data-sf-need]").classList.contains("hidden"));
});

test("sort picker: the tag count row only while a module registers sort:tagcount", { skip }, async () => {
  let b = boot();
  let $ = id => b.document.getElementById(id);
  const row = () => b.document.querySelector('#ss_sort_pop [data-ss-key="tagcount"]');
  assert.ok(row().classList.contains("hidden"));
  $("ss_sort_btn").click();
  await b.tick(20);
  assert.ok(!row().classList.contains("hidden"));
  row().click();
  assert.match($("search_input").value, /sort:tagcount/);

  b = boot({ success: true, sections: [{ id: "search", rows: [{ token: "sort:...", help: "keys: path, width" }] }] });
  $ = id => b.document.getElementById(id);
  $("ss_sort_btn").click();
  await b.tick(20);
  assert.ok(b.document.querySelector('#ss_sort_pop [data-ss-key="tagcount"]').classList.contains("hidden"));
  assert.ok(!b.document.querySelector('#ss_sort_pop [data-ss-key="width"]').classList.contains("hidden"));
});