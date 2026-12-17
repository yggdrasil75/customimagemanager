// Rating on the web page: no script of the module's own. The tile badge is a declared
// tile badge (host.add_tile_badge, fed by the rating enricher's rating_stars_user /
// rating_stars_est) and the stars of the open file a declared strip among the editor's
// file fields (the top of the editor, shown for every kind of file);
// a set's reply carries `tiles`, so that one tile shows the new stars without listing again.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("rating");
const V = (pid, bid) => `/api/ui/rating/panel/${pid}/${bid}/view`;

test("tiles get a star badge from the row: yours amber, an estimate muted, unrated none", { skip }, async () => {
  const b = page({ modules: ["rating"] });
  assert.deepEqual(b.errors, []);
  await b.tick(20);                       // the declared badges register with module_ui
  b.run(`renderGallery([
    {filename:"a.jpg",kind:"image",width:10,height:10,rating_stars_user:"★★★★",rating_stars_est:null},
    {filename:"b.jpg",kind:"image",width:10,height:10,rating_stars_user:null,rating_stars_est:"★★★½"},
    {filename:"c.jpg",kind:"image",width:10,height:10}])`);
  const badge = id => b.document.getElementById(id).querySelector(".cim-tile-badge");
  assert.equal(badge("t_a_jpg").textContent, "★★★★");
  assert.ok(badge("t_a_jpg").classList.contains("cim-tile-badge-warn"));
  assert.equal(badge("t_b_jpg").textContent, "★★★½");
  assert.ok(badge("t_b_jpg").classList.contains("cim-tile-badge-muted"));
  assert.equal(badge("t_c_jpg"), null);
});

test("the stars strip shows the open file's rating; a click sets it and redraws its tile", { skip }, async () => {
  const b = page({ modules: ["rating"] });
  b.api.on(V("rating_stars", "status"), c => ({ success: true, hidden: !c.query.filename,
    lines: ["QUALITY"],
    stars: { value: 2, max: 5, field: "stars", url: "/api/rating/set", keys: true, label: "2/5 · manual" },
    actions: [{ label: "Clear", url: "/api/rating/set", body: { stars: null } }] }));
  b.api.on("POST /api/rating/set", { success: true, stars: 5,
    tiles: { "a.jpg": { rating: 5, rating_user: true, effective_rating: 5, rating_stars_user: "★★★★★",
                        rating_stars_est: null } } });
  b.api.on("/api/list", { success: true, total: 0, page: 0, page_size: 200, files: [] });
  await b.tick(60);
  b.run(`renderGallery([{filename:"a.jpg",kind:"image",width:10,height:10,rating_stars_user:"★★",rating_stars_est:null}])`);
  const strip = b.document.querySelector('#editor_panel [data-ext-area="editor_fields"] [data-panel-strip="rating_stars"]');
  assert.ok(strip, "the strip among the editor's file fields");
  b.run(`window.currentFile = "a.jpg"; runFileMetaHooks({}, "a.jpg")`);
  await b.tick(40);
  assert.match(strip.textContent, /2\/5/);
  const stars = strip.querySelectorAll(".cim-stars .cim-star");
  assert.equal(stars.length, 5, "a star rating, not five buttons");
  assert.equal(strip.querySelectorAll(".cim-stars button").length, 0);
  assert.deepEqual([...stars].map(s => s.classList.contains("on")), [true, true, false, false, false]);
  const lists = b.api.find("/api/list").length;
  stars[4].click();                                                // the fifth star
  await b.tick(40);
  const sent = b.api.last("/api/rating/set", "POST");
  assert.equal(sent.body.stars, 5);
  assert.equal(sent.body.filename, "a.jpg");
  const badge = b.document.getElementById("t_a_jpg").querySelector(".cim-tile-badge");
  assert.equal(badge.textContent, "★★★★★", "the tile shows the new stars (reply tiles)");
  assert.equal(b.api.find("/api/list").length, lists, "nothing listed again");
});
