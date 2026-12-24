"use strict";

// These offline peers serve only their panel endpoints. The shared lamp still reads on boot.
module.exports = function workspaceRoute(target, origin, handle) {
  return target.route("**/*", route => {
    const request = route.request();
    if (request.method() === "GET" && request.url() === origin + "/api/safety-state") {
      return route.fulfill({json: {sure: false}});
    }
    return handle(route);
  });
};
