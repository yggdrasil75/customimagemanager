const { page, test, assert } = require("cim");
const b = page();
// what a module offering box review (the boxes module) adds to the page's declared UI
const REVIEW_UI = `window.CIM_MODULE_UI = { client_services: [
  { name: "region_review", url: "/api/review_boxes", labels: "/api/box_labels" }] };`;

test("rvDecide / rvAll / rvName build the decisions rvSave posts", async () => {
  const b = page();
  b.run(REVIEW_UI);
  b.run(`reviewItems=[{filename:"r.jxl",unconfirmed:2,flagged:false}]; reviewIdx=0;
         _rvRegions=[{class_name:"person",cx:.5,cy:.5,w:.4,h:.8},{class_name:"face",cx:.2,cy:.2,w:.1,h:.1},{class_name:"x",cx:.8,cy:.8,w:.1,h:.1}];
         _rvDecisions={}; rvAll("accept"); rvDecide(1,"deny"); rvDecide(2,"keep"); rvName(0,"girl");`);
  b.api.on("/api/review_boxes", { success: true, accepted: 1, denied: 1, remaining_unconfirmed: 0 });
  b.run(`rvSave(false)`);
  await b.tick(20);
  const call = b.api.last("/api/review_boxes", "POST");
  assert.equal(call.body.filename, "r.jxl");
  assert.deepEqual(call.body.decisions, [
    { index: 0, action: "accept", name: "girl" },
    { index: 1, action: "deny" },
    { index: 2, action: "rename", name: "x" }]);
  assert.equal(b.run("reviewItems[0].unconfirmed"), 0);
});

test("refreshReviewCount reflects the server total", async () => {
  b.api.on("/api/review_list", { success: true, total: 7, items: [], counts: { delete: 2, box: 5 } });
  b.run(`refreshReviewCount()`);
  await b.tick(20);
  const badge = b.document.getElementById("review_tab_badge");
  assert.match(badge.innerText || badge.textContent, /7/);
  b.api.on("/api/review_list", { success: true, total: 0, items: [], counts: {} });
  b.run(`refreshReviewCount()`);
  await b.tick(20);
  assert.equal((badge.innerText || badge.textContent), "");
});

test("module review counters join the Review badge", async () => {
  b.api.on("/api/review_list", { success: true, total: 2, items: [], counts: {} });
  b.run(`registerReviewCounter(async () => 5); refreshReviewCount();`);
  await b.tick(20);
  const badge = b.document.getElementById("review_tab_badge");
  assert.match(badge.innerText || badge.textContent, /7/);
  b.run(`window._reviewCounters.length = 0;`);
});
test("registerReviewGroup draws a module's queue with its own badge", async () => {
  b.api.on("/api/review_list", call => call.query.queue === "hookq"
    ? { success: true, total: 1, items: [{ filename: "q/one.jpg", hook_n: 3 }], counts: { hookq: 1 } }
    : { success: true, total: 1, items: [], counts: { delete: 0, box: 0, hookq: 1 } });
  b.run(`registerReviewGroup({key: "hookq", title: "Hook queue", hint: "a module queue", open: "Open it",
                              badge: it => it.hook_n})`);
  b.run(`loadReviewPane()`);
  await b.tick(30);
  const list = b.document.getElementById("review_pane_list");
  assert.match(list.textContent, /Hook queue/);
  assert.ok(b.api.find("/api/review_list").some(c => c.query.queue === "hookq"));
  const thumb = list.querySelector('[data-thumb="/api/thumb/q/one.jpg"]');
  assert.ok(thumb, "the queue's file is drawn");
  assert.equal(thumb.parentElement.querySelector("span").textContent, "3");
  // the core has no tag group of its own (the tagging module registers it); a key
  // registered again is replaced, not doubled
  b.run(`registerReviewGroup({key: "tag", title: "Module tags", badge: () => ""})`);
  b.run(`registerReviewGroup({key: "tag", title: "Module tags 2", badge: () => ""})`);
  assert.equal(b.val(`REVIEW_GROUPS.filter(g => g.key === "tag").length`), 1);
  assert.equal(b.val(`REVIEW_GROUPS.find(g => g.key === "tag").title`), "Module tags 2");
});

test("the core's own review groups are delete and box only", () => {
  const fresh = page();
  assert.deepEqual(fresh.val(`REVIEW_GROUPS.map(g => g.key)`), ["delete", "box"]);
});

test("without region review (boxes off) the box review panel is hidden and its routes are not called", async () => {
  // the core page alone: no module offers the "region_review" client service
  assert.equal(b.val("clientService('region_review')"), null);
  b.run(`reviewItems=[{filename:"r.jpg",unconfirmed:1,flagged:false}]; reviewIdx=0;
         _rvRegions=[{class_name:"person",cx:.5,cy:.5,w:.4,h:.8}]; _rvDecisions={0:"accept"};
         renderReviewBoxPanel();`);
  assert.ok(b.document.getElementById("review_boxpanel").classList.contains("hidden"));
  b.run(`rvSave(true)`);
  b.run(`if(!document.getElementById("vt_labels")){ const d=document.createElement("datalist");
           d.id="vt_labels"; document.body.appendChild(d); }
         fillBoxLabels();`);
  await b.tick(20);
  assert.equal(b.api.find("/api/review_boxes").length, 0);
  assert.equal(b.api.find("/api/box_labels").length, 0);
});

test("with a module offering region review the panel shows and the labels load", async () => {
  const on = page();
  on.run(REVIEW_UI);
  on.api.on("/api/box_labels", { success: true, labels: ["cat"] });
  on.run(`_rvRegions=[{class_name:"person",cx:.5,cy:.5,w:.4,h:.8}]; _rvDecisions={0:"pending"};
          renderReviewBoxPanel();`);
  assert.ok(!on.document.getElementById("review_boxpanel").classList.contains("hidden"));
  on.run(`if(!document.getElementById("vt_labels")){ const d=document.createElement("datalist");
            d.id="vt_labels"; document.body.appendChild(d); }
          fillBoxLabels();`);
  await on.tick(20);
  assert.equal(on.api.find("/api/box_labels").length, 1);
  assert.ok([...on.document.getElementById("vt_labels").options].some(o => o.value === "cat"));
});
