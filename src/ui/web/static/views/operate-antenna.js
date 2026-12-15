window.CCViews = window.CCViews || {};
window.CCViews["operate-antenna"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { getJSON } = ctx;

  // The antenna calculation needs no connected device.
  (function wireAntenna() {
    var btn = document.getElementById("ant-calc");
    if (!btn) return;
    var out = document.getElementById("ant-result");
    function calc() {
      var freq = (document.getElementById("ant-freq").value || "").trim();
      var unit = document.getElementById("ant-unit").value;
      var vf = (document.getElementById("ant-vf").value || "1.0").trim();
      if (!freq) { out.innerHTML = '<div class="card2">Enter a frequency first.</div>'; return; }
      var q = "/api/antenna?freq=" + encodeURIComponent(freq) + "&unit=" + encodeURIComponent(unit) + "&vf=" + encodeURIComponent(vf);
      out.innerHTML = '<div class="card2">calculating…</div>';
      getJSON(q).then(function (d) {
        var band = d.band ? " · " + esc(d.band) : "";
        var wl = d.wavelength;
        var rows = Object.keys(d.elements).map(function (k) {
          var e = d.elements[k];
          return "<tr><td>" + esc(e.label) + '</td><td class="mono r">' + e.cm + ' cm</td><td class="mono r">' + e.in + ' in</td><td class="mono r">' + e.mm + " mm</td></tr>";
        }).join("");
        var notes = (d.notes || []).map(function (n) { return "<li>" + esc(n) + "</li>"; }).join("");
        out.innerHTML =
          '<div class="kv mono" style="margin-bottom:6px">' + esc(d.freq_label) + band + " · λ = " + wl.cm + " cm / " + wl.in + " in" + (d.velocity_factor !== 1 ? (" · VF " + d.velocity_factor) : "") + "</div>" +
          '<table><thead><tr><th>Element</th><th class="r">metric</th><th class="r">inch</th><th class="r">mm</th></tr></thead><tbody>' + rows + "</tbody></table>" +
          (notes ? ('<ul class="footnote" style="margin-top:8px;padding-left:16px">' + notes + "</ul>") : "");
      }).catch(function (err) {
        out.innerHTML = '<div class="card2" style="color:var(--red)">' + esc(typeof err === "string" ? err : "calculation failed") + "</div>";
      });
    }
    btn.addEventListener("click", calc);
    var f = document.getElementById("ant-freq");
    if (f) f.addEventListener("keydown", function (e) { if (e.key === "Enter") calc(); });
  })();
};
