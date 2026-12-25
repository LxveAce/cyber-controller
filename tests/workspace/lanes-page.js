"use strict";

// The Wi-Fi page's own view in the test. It keeps the context of each update it is given, so
// the test can send through the page as a page script does after an update.
window.CCWifi = {
  version: 1,
  mount(root, context) {
    const page = window.lanesPage = {mounted: context, latest: context};
    const note = root.ownerDocument.createElement("p");
    note.textContent = "Lanes page";
    root.append(note);
    return {update(next) { page.latest = next; }, destroy() {}};
  }
};
