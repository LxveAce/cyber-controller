(function (root) {
  "use strict";

  const visible = field => field.name !== "id" && !field.of.shown?.hidden;
  const sortable = field => visible(field) && !["offer", "run"].includes(field.of.type);
  const blank = value => value == null || value === "" || (Array.isArray(value) && !value.length);
  const text = value => typeof value === "boolean" ? (value ? "Yes" : "No")
    : Array.isArray(value) ? value.map(text).join(", ") : String(value);
  function shown(value, meta) {
    if (blank(value)) return meta?.empty || "";
    return text(value) + (meta?.unit ? " " + meta.unit : "");
  }

  function key(value, of) {
    if (of.choices) return of.choices.indexOf(value);
    if (typeof value === "number" || typeof value === "boolean") return +value;
    const lower = (Array.isArray(value) ? shown(value, of.shown) : String(value)).toLowerCase();
    if (/^(?:(?:[\da-f]{2}[:-])+[\da-f]{2}|(?=.*[a-f])[\da-f]{8,})$/.test(lower)) return lower;
    return lower.replace(/\d+/g, run => {
      const digits = run.replace(/^0+/, "") || "0";
      return String.fromCharCode(digits.length) + digits;
    });
  }

  function order(rows, columns, {sort, find = ""}) {
    const fields = columns.filter(sortable);
    const words = find.toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length) rows = rows.filter(row => {
      const line = fields.map(({name, of}) => shown(row[name], of.shown)).join(" ").toLowerCase();
      return words.every(word => line.includes(word));
    });
    const column = sort && fields.find(field => field.name === sort.name);
    if (!column) return rows;
    const direction = sort.down ? -1 : 1;
    const empty = [], pairs = [];
    for (const row of rows) {
      const value = row[column.name];
      if (blank(value)) empty.push(row);
      else pairs.push({row, key: key(value, column.of)});
    }
    pairs.sort((a, b) => a.key < b.key ? -direction : a.key > b.key ? direction : 0);
    return pairs.map(pair => pair.row).concat(empty);
  }

  const number = new Intl.NumberFormat("en-US");
  function count({shown, found, all = found, reach}) {
    let result = "Showing " + number.format(shown) + " of " + number.format(found);
    if (found < all) result += " found, " + number.format(all) + " in all";
    if (reach != null) result += ". Sort and filter reach the " + number.format(reach) + " rows held.";
    return result;
  }

  if (typeof module === "object" && module.exports) module.exports = {order, count};
})(globalThis);
