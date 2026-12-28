/** @brief A page tells the server whether somebody uses it (static/globals.js): cookies that
 *  end by themselves, renewed by input and by a playing video. */
const { page, test, assert } = require("cim");

const has = (b, name) => b.document.cookie.includes(name + "=1");
const clear = (b, name) => { b.document.cookie = `${name}=; path=/; max-age=0`; };
const later = (b, ms) => b.run(`(() => { const now = Date.now(); Date.now = () => now + ${ms}; })()`);

test("input marks the page as used, a pointer that did not move does not", async () => {
  const b = page({ url: "http://t/" });
  await b.tick(2);
  clear(b, "cim_active"); later(b, 10000);
  b.window.dispatchEvent(new b.window.Event("pointermove"));
  assert.ok(!has(b, "cim_active"));
  b.window.dispatchEvent(new b.window.Event("keydown"));
  assert.ok(has(b, "cim_active"));
});

test("a playing video is reported, a silent loop and a song are not", async () => {
  const b = page({ url: "http://t/" });
  await b.tick(2);
  const play = (props, width = 640) => {
    const v = Object.assign(b.document.createElement("video"), props);
    Object.defineProperty(v, "paused", { value: false });
    Object.defineProperty(v, "videoWidth", { value: width });
    b.document.body.appendChild(v);
    v.dispatchEvent(new b.window.Event("timeupdate"));
    return v;
  };
  play({ loop: true, muted: true });
  play({}, 0);
  assert.ok(!has(b, "cim_video"));
  const v = play({});
  assert.ok(has(b, "cim_video"));
  v.dispatchEvent(new b.window.Event("pause"));
  assert.ok(!has(b, "cim_video"));
});
