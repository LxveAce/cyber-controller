(function () {
  "use strict";

  function mount(root) {
    function onTile(tile, url) {
      var img = document.createElement("img");
      img.alt = "";
      img.src = url;
      root.appendChild(img);
    }

    var note = document.createElement("p");
    note.className = "field-note";
    note.textContent = "not ready yet";
    root.appendChild(note);
    return {
      refresh: function () {},
      destroy: function () { note.remove(); }
    };
  }

  window.CCGeoMap = { mount: mount, syncVisibility: function () {} };
  var root = document.getElementById("geo-map-root");
  if (root) mount(root);
})();
