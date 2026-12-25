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

List operation text fields in the binding's `freeText` array. For READ
and STOP, declare every string field except the board selector `port`.
For commands requiring confirmation, `name`, `file`, `path` and `record`
may also be omitted when they identify targets. Declare any of these
fields if it can select an operation. An omitted array means no free text.
For example, a binding with a board selector and an operation string
includes `"freeText": ["op"]`. Attach `classify(call)` to the callable.
Return the class and qualifier sets the service determines for the actual
input and targets. Missing or inconsistent evidence prevents dispatch.

The dispatcher resolves a lone `port` and permits a command with an empty
request and no target. For every other consequential request, attach
`subjects(call)` to the callable. Resolve all targets against authorized
services. Return stable, nonsecret identities with their revisions, such as
a record ID and a file digest. The dispatcher also binds the selected board
and checks the identities again at confirmation. Return an empty tuple to
refuse unresolved targets. Use `call.subjects` and the service's own start
and ownership checks when starting work. Keep the start guard short.
A reviewed command may attach `review(call)` returning plain text that names
its targets and warnings. The review shows it after the class consequences.

Reviewed commands need a fresh snapshot. Live READ and STOP commands use
current access, schema and scope even when a board has changed. A stale
review refreshes the snapshot without replay. Service conflicts retain
their own messages.

Use `context.invoke(id, request)` from the panel. Set `context.requests[id]`
to the same inputs for menu and palette actions. The promise resolves to
the service result. The latest result is also in `context.document.result`.
A panel that sends, starts or stops work uses `context.attempt(id, request)`.
It resolves to `{state, result}`: `done` with the service result, `refused`
when the command did not run, or `unknown` when it may have run and no
readable reply came back. Say "not sent" only for `refused`. A refusal that
told the person why carries the same words as `reason`. Take them from the
outcome: the announcement line may already hold another command's. The kit
keeps the reply of every command that may have run, whatever is pressed
meanwhile.

A command goes one of three ways, decided by `CCTickets.laneOf` in
`kit/tickets.js`. A READ that sends nothing to a board is a read: a newer
read of the same command from the same panel replaces it, and so do an edit,
a new revision and the panel's unmount. Reads never close a review, so a
panel may keep refreshing while a person reads one, and needs no check for
an open dialog. A stop is sent at once and ends any review not yet
confirmed. Everything else is an act. A page has one reviewed act at a time,
from its first request until its outcome: a second one is refused with
"Still waiting for" and the first one's label, and is not sent later. An
act's request is sent with keepalive once it may run, and is written to
the session's storage until its outcome is shown; the next document shows
any left as sent with its result not seen. After a reload the page holds
no act. The server keeps the outcome of each act it starts under the act's
request id, sent as `X-Workspace-Request`: `GET /api/work/outcomes` lists
those no page has acknowledged, and `POST /api/work/outcomes/seen`
acknowledges finished acts and stops. The page acknowledges a result
only after showing a matching reply. A running command stays unseen.
Each POST has its own request id, including the request for confirmation.
Reusing the id of a recorded act is refused.
Discard stale work on update and release listeners on unmount. Existing file
views are read-only. Test through a signed-in client with CSRF, a current
command snapshot, two different inputs and an expired revision.
