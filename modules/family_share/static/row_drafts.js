/** @file
 *  @brief Unsaved edits of table rows that each have a Save button of their own, kept while
 *  the table is drawn again from the server (Settings -> Peer share, My devices). */
window.CIMRowDrafts = (function () {
  const controls = (tr) => [...tr.querySelectorAll("input:not([readonly]), select")];
  const keyOf = (el) => (el.type === "checkbox" && !el.className ? "box:" + el.value : el.className.split(" ")[0]);
  const valueOf = (el) => (el.type === "checkbox" ? el.checked : el.value);
  /** @brief The value a control was drawn with. */
  function drawnOf(el) {
    if (el.type === "checkbox") return el.defaultChecked;
    if (el.tagName !== "SELECT") return el.defaultValue;
    const o = [...el.options].find((x) => x.defaultSelected) || el.options[0];
    return o ? o.value : "";
  }
  /** @brief A row's edited controls: {key: value}, null when nothing was edited. */
  function edits(tr) {
    const out = {};
    for (const el of controls(tr)) if (valueOf(el) !== drawnOf(el)) out[keyOf(el)] = valueOf(el);
    return Object.keys(out).length ? out : null;
  }
  const rows = (root) => [...root.querySelectorAll("tbody tr")];
  /** @brief The rows with unsaved edits. */
  const dirty = (root) => rows(root).filter(edits);
  /** @brief The unsaved edits by row id ("0" is the row that adds one).
   *  @param skip  a row left out: the one just saved. */
  function take(root, skip) {
    const out = {};
    for (const tr of dirty(root)) if (tr !== skip) out[tr.dataset.id || "0"] = edits(tr);
    return out;
  }
  /** @brief Put edits back into the rows drawn again; a control that sets up others (a kind,
   *  a mode) is told first. */
  function put(root, drafts) {
    for (const tr of rows(root)) {
      const d = drafts[tr.dataset.id || "0"];
      if (!d) continue;
      for (const el of controls(tr).filter((x) => x.tagName === "SELECT")) set(el, d);
      for (const el of controls(tr).filter((x) => x.tagName !== "SELECT")) set(el, d);
    }
  }
  function set(el, d) {
    const k = keyOf(el);
    if (!(k in d)) return;
    if (el.type === "checkbox") el.checked = d[k];
    else if (el.tagName !== "SELECT" || [...el.options].some((o) => o.value === d[k])) el.value = d[k];
    if (el.tagName === "SELECT") el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  return { dirty, take, put };
})();
