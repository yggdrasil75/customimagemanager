// Rating front end: the tile badge (a gallery tile hook), the per-image star control in
// the AI tools area fed by the file-meta hook, and the write through the module's route.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("rating");

test("tiles get a star badge from the row: yours amber, an estimate muted, unrated none", { skip }, () => {
  const b = page({ modules: ["rating"] });
  assert.deepEqual(b.errors, []);
  b.run(`renderGallery([
    {filename:"a.jpg",kind:"image",width:10,height:10,rating:4,rating_user:true,rating_iqa:2,effective_rating:4},
    {filename:"b.jpg",kind:"image",width:10,height:10,rating:null,rating_user:false,rating_iqa:3.5,effective_rating:3.5},
    {filename:"c.jpg",kind:"image",width:10,height:10}])`);
  const badge = id => b.document.getElementById(id).querySelector(".iqa-stars");
  assert.equal(badge("t_a_jpg").textContent, "★★★★");
  assert.ok(badge("t_a_jpg").classList.contains("iqa-stars-manual"));
  assert.equal(badge("t_b_jpg").textContent, "★★★½");
  assert.ok(!badge("t_b_jpg").classList.contains("iqa-stars-manual"));
  assert.equal(badge("t_c_jpg"), null);
});

test("the star control shows the open file's rating and saves a click", { skip }, async () => {
  const b = page({ modules: ["rating"] });
  await b.tick(20);                       // the control lands in the page's ai_tools area
  assert.ok(b.document.getElementById("meta_stars"));
  b.run(`runFileMetaHooks({rating: 2, rating_user: true, effective_rating: 2}, "a.jpg")`);
  const on = () => b.document.querySelectorAll("#meta_stars .star.on").length;
  assert.equal(on(), 2);
  b.api.on("POST /api/rating/set", { success: true, stars: 5 });
  b.run(`window.currentFile = "a.jpg"; setStars(5)`);
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/rating/set", "POST").body, { filename: "a.jpg", stars: 5 });
  assert.equal(on(), 5);
  // another file without a rating: the control empties (no state shared between files)
  b.run(`runFileMetaHooks({}, "b.jpg")`);
  assert.equal(on(), 0);
});

test("the album banner offers the rating sorts (core lists none of its own)", { skip }, () => {
  const b = page({ modules: ["rating"] });
  const toks = b.val(`JSON.stringify(ALBUM_SORTS.map(s => s[0]))`);
  assert.deepEqual(JSON.parse(toks), ["", "taken", "-taken", "added", "-added", "-rating", "rating", "-path", "manual"]);
});
