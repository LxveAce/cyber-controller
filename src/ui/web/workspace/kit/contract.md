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

## Service commands

Pair `wire-example.json` and `wire-example.js` in the page or pane directory.
Use `kit/startup/` for the startup panel on Access. Add a command descriptor
only for a new ID. Bind an existing ID without repeating its descriptor.
For a preview-only ID, give the production command a new ID. Map the new ID
to the old one in the extension's optional `replaces` object. Keep the same
owner, preserve all consequences and qualifiers, and restrict access at
least as tightly. The production command needs its own binding.

Add `handlers/wire_example.json` and `handlers/wire_example.py` under the
workspace package. The JSON object has integer `version` 1 and a nonempty
`bindings` array. Each entry names the owning `scope` (page or pane slug),
command `id`, matching `handler` and exact `classes` array. Bind every ID
separately even when handler names match. Keep module imports free of side
effects. The build checks the callable map before services are available.

Export `bind(services)` returning a dictionary from the declared IDs to
functions taking one invocation. Resolve services lazily. Use the authorized
`call.document`, `call.user` and `call.access`. Treat `call.request` as data.
Resolve opaque IDs against authorized objects. Never use browser strings as
paths, imports, URLs, process arguments or source code. Return JSON-safe,
redacted output. Keep ordered stream records, timestamps, gaps, uncertainty,
receipts, artifacts and run IDs intact when supplied by the service.

A consequential binding must identify its current targets. The dispatcher
resolves a single `port` against the document's board identities and can use
the current Inventory, Drive or Library selection. For other targets attach
`subjects(call)` to the returned function. Return a nonempty tuple of stable
identities including their revisions, such as an authorized file digest.
Return an empty tuple if any target cannot be resolved. The dispatcher
checks again on confirmation. Use `call.subjects` and the service's own
ownership checks when running the operation.

A binding accepting command text, including terminal and broadcast lines,
must provide `classify(call)` on the function. Return the pair of class and
qualifier sets determined by the service for the actual text and targets.
Missing or inconsistent evidence prevents dispatch.

Use `context.invoke(id, request)` from the panel. Set `context.requests[id]`
to the same inputs for menu and palette actions. The promise resolves to
the service result. The latest result is also in `context.document.result`.
Discard stale work on update and release listeners on unmount. Existing file
views are read-only. Test through a signed-in client with CSRF, a current
command snapshot, two different inputs and an expired revision.
