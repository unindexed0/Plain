// Run with node tests/table-sort.js. Exercise the actual table click handler without a browser.
const assert = require("node:assert/strict");
const source = require("node:fs").readFileSync(__dirname + "/../runtime/app.js", "utf8");
const tableCode = source.slice(source.indexOf('document.querySelectorAll("[data-table]")'), source.indexOf("// Tabs:"));
function check(values, ascending, descending) {
  const rows = values.map(v => ({cells: [Object.freeze({
    className: typeof v === "number" ? "num" : "", textContent: String(v)
  })]}));
  let click;
  const head = {
    querySelector: () => ({addEventListener: (_, fn) => { click = fn; }}),
    removeAttribute() {}, setAttribute() {}
  };
  const body = {rows: rows.slice(), appendChild(r) {
    this.rows.splice(this.rows.indexOf(r), 1);
    this.rows.push(r);
  }};
  const table = {tBodies: [body], tHead: {rows: [{cells: [head]}]}};
  const box = {querySelector: s => s === "table" ? table : null};
  require("node:vm").runInNewContext(tableCode, {document: {querySelectorAll: () => [box]}});
  for (const expected of [ascending, descending, ascending]) {
    click();
    assert.deepEqual(body.rows.map(r => rows.indexOf(r)), expected);
  }
}
check([10, 2, -1], [2, 1, 0], [0, 1, 2]);
check(["b", "A", "a"], [1, 2, 0], [0, 1, 2]);
check([10, "Z", 2, "a", "2"], [2, 0, 4, 3, 1], [1, 3, 4, 0, 2]);
