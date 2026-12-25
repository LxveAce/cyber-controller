"use strict";

// These offline peers serve only their panel endpoints. The shared lamp still reads on boot.
module.exports = function workspaceRoute(target, origin, handle, {socket = false} = {}) {
  return target.route("**/*", route => {
    const request = route.request();
    if (request.method() === "GET") {
      if (!socket && request.url() === origin + "/static/vendor/socket.io.min.js") return route.abort();
      if (request.url() === origin + "/api/work/status") {
        const at = Date.now() / 1000;
        const reading = value => ({value, at, good_for: 30});
        return route.fulfill({json: {instance: "offline", revision: 1, at,
          safety: reading({sure: false}), jobs: {...reading([]), complete: true},
          alerts: reading([]), log: reading([])}});
      }
    }
    return handle(route);
  });
};
