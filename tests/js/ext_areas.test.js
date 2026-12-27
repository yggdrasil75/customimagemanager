// The ext areas a module fills with registerControlButton where the core used to draw
// tag controls: editor_fields (the editor's field column, above the description),
// bulk_primary (the bulk bar) and bulk_more_top (the top of the bulk "more" popup),
// and the cim:ai-result event the core fires when it applies an AI / button result.
const { page, test, assert } = require("cim");
const b = page();
const $ = id => b.document.getElementById(id);

test("a registration in editor_fields, bulk_primary and bulk_more_top renders", () => {
  b.run(`registerControlButton("editor_fields", '<div class="t-field">F</div>');
         registerControlButton("bulk_primary", '<span class="t-bulk">B</span>');
         registerControlButton("bulk_more_top", {label: "Untag", id: "t_more"});`);
  for (const [area, sel] of [["editor_fields", ".t-field"], ["bulk_primary", ".t-bulk"], ["bulk_more_top", "#t_more"]]) {
    const mounts = [...b.document.querySelectorAll(`[data-ext-area="${area}"]`)];
    assert.ok(mounts.length >= 1, `${area} is on the page`);
    for (const m of mounts) assert.ok(m.querySelector(sel), `${area} draws its registration`);
  }
  // the field column sits above the description; bulk_primary in the bar, bulk_more_top in its popup
  const field = b.document.querySelector('[data-ext-area="editor_fields"]');
  assert.ok(field.compareDocumentPosition($("meta_desc")) & b.window.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.ok($("bulk_bar").querySelector('[data-ext-area="bulk_primary"]'));
  assert.ok($("bulk_more").querySelector('[data-ext-area="bulk_more_top"]'));
  assert.ok($("bulk_more").querySelector("#t_more").classList.contains("cim-btn-sm"));
});

test("applyAiResult fires cim:ai-result; the core applies description, a listener the rest", async () => {
  b.run(`window.currentFile=currentRegionsFile="x.jxl"; currentRegions=[]; document.getElementById("meta_desc").value="";
         window._aiSeen=[];
         window.addEventListener("cim:ai-result", e => { window._aiSeen.push(e.detail.result);
           if (e.detail.result.tags) e.detail.applied = true; });`);
  b.api.reset();
  b.run(`applyAiResult({success: true, tags: ["cat"]})`);
  assert.deepEqual(b.val(`window._aiSeen.map(r => r.tags)`), [["cat"]]);
  assert.equal($("save_indicator").innerText, "Saving...");        // applied by the listener: autosave
  await b.tick(1000);
  const w = b.api.find("/api/metadata", "POST");
  assert.equal(w.length, 1);
  assert.ok(!("tags" in w[0].body), "the core does not write tags");

  b.run(`applyAiResult({success: true, description: "a dog"})`);
  assert.equal($("meta_desc").value, "a dog");
  assert.equal(b.val(`window._aiSeen.length`), 2);
});

test("a result nobody applies does not autosave", async () => {
  await b.tick(1000);
  b.api.reset();
  b.run(`document.getElementById("save_indicator").innerText="";
         applyAiResult({success: true, something: 1});`);
  await b.tick(1000);
  assert.equal(b.api.find("/api/metadata", "POST").length, 0);
});
