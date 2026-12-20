// Map: the Places gallery view, location: tokens built from it, and the viewer minimap.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("map");

const TREE = { success: true, available: true, total: 3, countries: [
  { cc: "US", name: "United States", continent: "North America", count: 2, regions: [
    { name: "North Carolina", count: 2, cities: [{ name: "Raleigh", count: 2 }] }] },
  { cc: "JP", name: "Japan", continent: "Asia", count: 1, regions: [
    { name: "Tokyo", count: 1, cities: [{ name: "Tokyo", count: 1 }] }] }] };

async function boot() {
  const b = page({ modules: ["map"] });
  b.api.on("/api/map/places", TREE);
  await b.tick(10);
  return b;
}

test("search tokens keep a quoted value whole", { skip }, async () => {
  const b = await boot();
  assert.deepEqual(b.errors, []);
  const toks = b.val(`CIMMap.searchTokens('cat location:"north carolina" date:2020')`);
  assert.deepEqual(toks, ["cat", 'location:"north carolina"', "date:2020"]);
  assert.equal(b.run(`CIMMap.locationToken(["Raleigh", "North Carolina", "US"])`),
               'location:"Raleigh / North Carolina / US"');
});

test("the Places view lists countries, regions and cities; a click searches location:", { skip }, async () => {
  const b = await boot();
  b.run(`setGalleryView("places")`);
  await b.tick(20);
  const host = b.document.getElementById("gallery_view_host");
  assert.ok(b.api.last("/api/map/places"));
  const names = [...host.querySelectorAll(".map-place-country-name")].map(e => e.textContent);
  assert.deepEqual(names, ["United States", "Japan"]);
  b.run(`document.getElementById("search_input").value = 'cat location:"old place"'`);
  host.querySelector('.map-place-city[data-loc*="Raleigh"]').click();
  await b.tick(20);
  const q = b.document.getElementById("search_input").value;
  assert.equal(q, 'cat location:"Raleigh / North Carolina / US"');
  assert.equal(b.run("currentSearch"), q);
});

test("the minimap shows for a geotagged file and hides for one without GPS", { skip }, async () => {
  const b = await boot();
  b.api.on("/api/map/file", c => (c.query.filename === "geo.jxl"
    ? { success: true, filename: "geo.jxl", lat: 35.77, lon: -78.63,
        place: { city: "Raleigh", admin1: "North Carolina", country: "United States", continent: "North America" },
        tiles: { url: "https://t/{z}/{x}/{y}.png", max_zoom: 19 } }
    : { success: true, filename: c.query.filename, lat: null, lon: null }));
  b.run(`CIMMap.updateMinimap("geo.jxl")`);
  await b.tick(20);
  const box = b.document.getElementById("map_minimap_box");
  assert.ok(box && !box.classList.contains("hidden"));
  assert.ok(b.document.getElementById("editor_panel").contains(box));
  // right after the editor's module fields (the albums module's strip sits there)
  const fields = b.document.querySelector('#editor_panel [data-ext-area="editor_fields"]');
  let anchor = fields;
  while (anchor && anchor.parentElement !== box.parentElement) anchor = anchor.parentElement;
  assert.ok(anchor && anchor.nextSibling === box, "placed after editor_fields");
  assert.equal(b.document.getElementById("map_minimap_place").textContent,
               "Raleigh, North Carolina, United States");
  b.run(`CIMMap.updateMinimap("plain.jxl")`);
  await b.tick(20);
  assert.ok(box.classList.contains("hidden"));
});

// -- tiles: a stand-in for Leaflet that records the layers -----------------------------
/** @brief The layers CIMMap.addTiles puts on a map for a tiles reply; `fail` fires the online
 *  layer's tileerror first. */
async function layers(tiles, fail) {
  const b = await boot();
  b.run(`window.L = { layerGroup: () => ({ list: [], addTo() { return this; }, addLayer(l) { this.list.push(l); },
      removeLayer(l) { this.list = this.list.filter(x => x !== l); } }),
      tileLayer: (url, o) => ({ url, ...o, once(ev, fn) { this.fire = fn; } }) };
    window.protomapsL = { leafletLayer: o => ({ ...o, vector: true, backgroundColor: "#ccc" }) };
    document.head.appendChild(Object.assign(document.createElement("script"), { src: "/modules/map/static/protomaps-leaflet.js" }));
    window._p = CIMMap.addTiles({}, ${JSON.stringify(tiles)});`);
  await b.tick(20);
  if (fail) { b.run(`_p.then(g => g.list[0].fire && g.list[0].fire())`); await b.tick(20); }
  b.run(`_p.then(g => { window._out = JSON.parse(JSON.stringify(g.list)); })`);
  await b.tick(20);
  return b.val("_out");
}
const ONLINE = { url: "/api/map/tile/{z}/{x}/{y}?v=1", max_zoom: 19, source: "online", offline: null };
const OFFLINE = { url: "/o/{z}/{x}/{y}", world: 6, detail: 13 };

test("online tiles send a referrer, and give way to the offline map without a connection", { skip }, async () => {
  let l = await layers(ONLINE, true);
  assert.equal(l.length, 1);
  assert.equal(l[0].referrerPolicy, "strict-origin-when-cross-origin");
  l = await layers({ ...ONLINE, offline: OFFLINE }, false);
  assert.deepEqual(l.map(x => !!x.vector), [false]);
  l = await layers({ ...ONLINE, offline: OFFLINE }, true);
  assert.deepEqual(l.map(x => [x.maxDataZoom, x.minZoom, x.backgroundColor]), [[6, undefined, "#ccc"], [13, 8, undefined]]);
});

test("offline only: the online server is never asked", { skip }, async () => {
  const l = await layers({ ...ONLINE, source: "offline", offline: OFFLINE });
  assert.deepEqual(l.map(x => !!x.vector), [true, true]);
});
