# Workspace kit

## Extensions

Add two files under `pages/<stage>/<slug>/`. Use the page or pane's own slug
and a lowercase name that starts with a letter and contains letters, digits
or hyphens. Leave the page manifest and renderer alone.

`pages/devices/inventory/connections.json`

```json
{"version": 1, "extends": "inventory", "name": "connections", "title": "Connections"}
```

`pages/devices/inventory/connections.js`

```js
WorkspaceRoutes.registerExtension("inventory", "connections", (root, context) => {
  function update(snapshot) {
    const count = snapshot.devices.filter(device => device.connected).length;
    root.textContent = count + " connected";
  }
  update(context);
  return { update, unmount() { root.textContent = ""; } };
});
```

The kit uses `title` as plain text on a dock tab or a section heading.
Mount synchronously. The kit sends newer revisions of the same document to
`update`. Release listeners and other resources in `unmount`.

Optional `commands` use the page's command format, including `dangerClass`.
Use unique command IDs and the same command `page` as the host. For example,
a Health extension sets `extends` to `health` and command `page` to `inventory`.
The registry checks each handler against the host's registered handlers.

The shell calls `await router.mountPage(slug, component, root, context, dock)`
with the router created from the server catalog. Omit `dock` for inline sections.
Call the returned page's `update` and `destroy` as usual. Scripts already listed
by a page stay under that page's control. Declaring the same name again fails
discovery.
