// The settings "rows" editor: column widths, multiline columns, star columns, a row's panel
// (detail columns, opened by its arrow) whose fields follow another column (by / variants),
// and locked rows.
const { page, test, assert } = require("cim");

const LONG = "Describe the lighting, the colors and the mood of this picture\nin two sentences.";
const plain = { key: "search_quick_filters", label: "Quick filters", kind: "rows", pane: "general", section: "defaults",
  columns: [{ key: "label", label: "Label", width: 2 }, { key: "kind", label: "Kind", options: [["a", "A"], ["b", "B"]] },
            { key: "query", label: "Query", multiline: true, placeholder: "the long one" }],
  value: [{ id: "1", label: "Light", kind: "b", query: LONG }], module_id: null };
const tools = { key: "search_quick_filters", label: "Actions", kind: "rows", pane: "general", section: "defaults",
  columns: [{ key: "name", label: "Name", width: 2 },
            { key: "kind", label: "Tool", options: [["prompt", "Prompt"], ["posterize", "Posterize"], ["auto", "Auto fix"]] },
            { key: "star", label: "★", type: "star", width: "40px", optional: true },
            { key: "option", label: "Option", detail: true, by: "kind", optional: true, variants: {
                prompt: { label: "Where the answer goes", options: [["description", "Description"], ["tags", "Tags"]] },
                auto: { label: "Method", options: [["autocontrast", "Auto contrast"], ["equalize", "Equalize"]] } } },
            { key: "value", label: "Value", detail: true, by: "kind", optional: true, variants: {
                prompt: { label: "Prompt", multiline: true, placeholder: "ask" },
                posterize: { label: "Levels", number: { min: 2, max: 64, step: 1 }, default: 4 } } }],
  value: [{ id: "p1", name: "Light", kind: "prompt", option: "tags", value: LONG, star: false },
          { id: "pose.pose", name: "Pose", kind: "module", kind_text: "Pose", star: true, locked: true }],
  module_id: null };

async function boot(field) {
  const b = page();
  b.api.on("/api/modules", { modules: [], settings_tabs: [], missing_pip: [], settings_fields: [field] });
  b.api.on("/api/user/settings", { success: true, fields: [] });
  await b.tick(20);
  b.run(`CIMAuth.user = {username:"u", is_admin:false, features:{"settings.general": 2}};`);
  await b.tick(20);
  await b.run(`openSettings('general')`);
  await b.tick(20);
  return b;
}
const box = b => b.document.querySelector("#module_settings_fields_general_defaults .settings-rows");
const rowOf = (b, id) => box(b).querySelector(`.settings-row[data-row-id="${id}"]`);
const fire = (b, el, ev) => el.dispatchEvent(new b.window.Event(ev));
async function saved(b) {
  await b.run(`saveAllSettings()`);
  return b.api.last("/api/update_settings", "POST").body.search_quick_filters;
}

test("column widths share the line; a multiline column is a full-width text box under its row", async () => {
  const b = await boot(plain);
  const row = box(b).querySelector(".settings-row");
  assert.equal(row.style.gridTemplateColumns, "minmax(0, 2fr) minmax(0, 1fr) 28px");
  assert.deepEqual([...box(b).firstChild.children].map(x => x.textContent), ["Label", "Kind", ""]);
  const ta = row.querySelector('textarea[data-col="query"]');
  assert.equal(ta.value, LONG);
  assert.equal(ta.style.gridColumn, "1 / -1");
  assert.equal(row.lastElementChild, ta, "under the row's line, after the remove button");
  assert.equal(ta.placeholder, "the long one");
  ta.value = LONG + " Then name it."; fire(b, ta, "input");
  const out = (await saved(b))[0];
  assert.equal(out.query, LONG + " Then name it.");
  assert.equal(out.kind, "b");
});

test("the arrow opens the row's panel, whose fields are the row's tool's own", async () => {
  const b = await boot(tools);
  const row = rowOf(b, "p1");
  assert.equal(row.style.gridTemplateColumns, "minmax(0, 2fr) minmax(0, 1fr) 40px 22px 28px");
  assert.equal(row.querySelector("[data-row-panel]"), null, "closed at first");
  row.querySelector("[data-row-details]").click();
  let panel = rowOf(b, "p1").querySelector("[data-row-panel]");
  assert.match(panel.textContent, /Where the answer goes/);
  assert.equal(panel.querySelector('select[data-col="option"]').value, "tags");
  const prompt = panel.querySelector('textarea[data-col="value"]');
  assert.equal(prompt.value, LONG, "a prompt is a big text box");
  assert.equal(prompt.placeholder, "ask");
  // another tool: its own fields (posterize: a number with its default, no option)
  const kind = rowOf(b, "p1").querySelector('select[data-col="kind"]');
  kind.value = "posterize"; fire(b, kind, "change");
  panel = rowOf(b, "p1").querySelector("[data-row-panel]");
  assert.equal(panel.querySelector('[data-col="option"]'), null);
  const lv = panel.querySelector('input[data-col="value"]');
  assert.equal(lv.type, "number");
  assert.equal(lv.value, "4");
  assert.equal(lv.max, "64");
  assert.match(panel.textContent, /Levels/);
  const out = (await saved(b)).find(r => r.id === "p1");
  assert.equal(out.kind, "posterize");
  assert.equal(String(out.value), "4");
  assert.equal(out.option, "");
  // closing it again
  rowOf(b, "p1").querySelector("[data-row-details]").click();
  assert.equal(rowOf(b, "p1").querySelector("[data-row-panel]"), null);
});

test("stars toggle; a locked row is text, keeps no arrow and no remove, and is saved", async () => {
  const b = await boot(tools);
  const locked = rowOf(b, "pose.pose");
  assert.equal(locked.querySelector("input, select, textarea"), null);
  assert.match(locked.textContent, /Pose/);
  assert.equal(locked.querySelector("[data-row-details]"), null);
  assert.ok(![...locked.querySelectorAll("button")].some(x => x.textContent === "✕"));
  const star = locked.querySelector('[data-col="star"]');
  assert.equal(star.textContent, "★");
  star.click();
  assert.equal(star.textContent, "☆");
  rowOf(b, "p1").querySelector('[data-col="star"]').click();
  const out = await saved(b);
  assert.equal(out.find(r => r.id === "pose.pose").star, false);
  assert.equal(out.find(r => r.id === "p1").star, true);
});

test("a new row goes before the locked ones, its panel open, its first column focused", async () => {
  const b = await boot(tools);
  [...box(b).querySelectorAll("button")].find(x => x.textContent.startsWith("+")).click();
  const rows = [...box(b).querySelectorAll(".settings-row")];
  assert.equal(rows.length, 3);
  assert.equal(rows[2].dataset.rowId, "pose.pose");
  assert.ok(rows[1].querySelector("[data-row-panel]"), "the new row's panel is open");
  assert.equal(b.document.activeElement, rows[1].querySelector('input[data-col="name"]'));
});
