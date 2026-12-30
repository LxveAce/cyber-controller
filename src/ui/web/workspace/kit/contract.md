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

## Described panels

A command declared in Python on a `Panel` (`kit/commands.py`) needs no page
script. The kit draws its panel from `GET /api/work/describe?page=<slug>`
beside the page's hand-written panels: fields by their type, one control per
command id by default, the last outcome and the result by its type.
The loader lists such a panel as `{"name", "title", "described": true}`.
A `Panel` whose commands the page's own script already draws says `drawn="page"`,
and the kit adds nothing for it. Without that the kit's plain form takes the
place of a page that draws no table, and stands beside one that does.
A page that wants another arrangement adds `<panel>.panel.js` calling
`CCPanel.arrange(page, panel, {parts})`; one that needs a drawing the kit
does not have adds `<view>.view.js` calling `CCPanel.view(name, mount)`.
Either file with no declared panel to name it stops the start, and so does a
declared panel with the name of an extension. A converted extension can keep
its original script for the views beside its `<name>.panel.js` by replacing title and commands in its
manifest with `"layout": true`. Only the described panel gets a heading.

Use `list[Annotated[FileRef, Limit(high=bytes)]]` for one selection of up to 100 files. Set `Limit(high=count, total_bytes=bytes)` on the list for a smaller group. Each transfer has its own key. Subsequent transfers name the first key in X-Stage-First. A new selection replaces the whole list. Set `folders` in the arrangement to the command IDs that choose a directory.

For a list of integer indices, `checks` maps a field path to `{rows: results => results[id]?.files, reset: "confirmationField"}`. Rows have index, name, reason and eligible. Editing the selection clears the named checkbox.

Alongside `parts`, optional `steps` lists read families in order. Editing or sending an earlier step clears later results and offers and discards their pending replies.
An entry may list alternatives, as in `["pick", ["map", "table"], "detail"]`. Choosing one also clears its peers and discards their pending replies.
Optional `draft: {field, spent}` displays one Secret as multiline text with a byte count and in the local confirmation dialog. A true `spent(result)` clears the unchanged draft.
Optional `localFile: {field, kind}` shows a Secret path as plain text for local entry and confirmation. A native picker, where available, fills the draft only.
Optional `privateResults: true` withholds the panel's results from Raw.
Optional `says` maps command IDs to functions that take a completed result and return the outcome line in place of “Done.” or an empty string to omit it.
Optional `unknown` maps command IDs to messages to show when the outcome is uncertain.

After a confirmed web login change or reset succeeds, the shell calls
`live.recoverAfterLogin()`. It reconnects the existing stream once both
the new cookie and the server disconnect have arrived. The window's
`webLoginStream` event carries the connection message in `detail`.

A described control sends `CCPanel.resolve`'s request through the kit, which
takes a read ticket or opens the gate by `CCTickets.laneOf`. A refusal marks
the field it names. While the panel is mounted it keeps the request of each
command with no open field and no secret or typed line in
`context.requests`, so the menu, the palette and a shortcut send the same
request. While a field is open they show the panel's hint and the shortcut
moves the focus there. `CCPanel.explain(page, panel)` lists where each field
of each request comes from; the same facts are on the page as `data-from`
and `data-why`.

Use `Panel("evidence", "finder", "Finder", above="history")` to place a panel
before another on the same page. Panels with the same anchor keep their
declaration order. Leave out `above` to append the panel.

A list of records gets a table with a filter and sortable columns. Give
each row a stable `id: str`. Rows with an offer or a run require it.
The first visible column stays in sight. Row actions share a column and
wrap or stack to fit. If keeping both columns would leave fewer than
eight characters for the rest, the actions scroll into view on focus.
Keep action labels short. The
caption need not repeat the first column. Use Left and Right on the
headers to read a wide column before moving to the next one.

Drag a column grip or press Shift+Left/Right on its header. Reset widths
restores automatic sizing. Widths last until the table closes. Pick rows
toggles selection. Space marks a focused row. Copy picked writes
tab-separated values without headings. CSV includes all loaded matches
in displayed order. Both omit IDs, hidden fields, actions, runs and
custom views.

The table hides the ID. Use `Shown(hidden=True)` for other values that
belong in Raw only. A hidden request field must accept null or be a
`Key` that an offer fills. For sizes, use a number with `Shown(unit="B")`
so the column sorts by size. Use a view for a record within a row.

Use `Annotated[Literal["wifi", "other"], Words({"wifi": "Wi-Fi"})]` to
give a choice its spelling. Filters match the displayed spelling. The
request, Raw and the declared order still use the wire values.

A command that needs a non-null hidden field has no standing button.
Place `{press: "items.save"}` in a row to add one when a choice fills that
field. To leave out another standing button, use `{omit: "items.remove"}`
in the arrangement. Keep STOP available. An offer in a row replaces the
same offer in a record. An offer for a table row stays in the table.
A blocked button gives its reason in its title. Put words everyone must
read in a result field so readers can reach them without a mouse.

The result container keeps `data-result` and carries `data-stale="true"`
while dimmed. Open and edit queries run again after an action, with the
last answered request and current filter. An edit does not replace the
request a loop repeats. The query can return `again` in seconds to
continue polling. Leave it out to end the loop.

A command without a standing control shows a field while an available
offer still needs it. Dimmed results count. When the last such offer
disappears, the field returns to its default.

Use `fixed=True` on an action with a `Secret` only if every reply, review,
refusal, subject and audit entry uses words independent of the request.
This disables matching by value and the four-character floor. Field
masking remains in force. Set `Limit(low=0)` to accept an empty password.
An offer can supply only an empty password and cannot supply a `Line`.

Use `Once` only for a direct text field of an action result. Send it
from the panel. The panel shows the text with Copy and Hide, and replaces
it with a character count in the shared reply. Hide, leaving the page,
rebuilding the panel or completing another action clears the text. A
copy made to the system clipboard remains there until cleared.
STOP ALL closes a review and leaves any displayed code and unsent draft in place.
Releasing a pointer or key held across STOP ALL cannot start a command or
open a row. A stop still goes through if its row and job are unchanged.
A touch stays active through its click, even when the browser delays that
click after lift. If no click follows, the next press, cancellation, lift
outside the panel or one second after lift releases the pending drawing.
A click without a prior press uses the displayed control and checks its
row and job against the latest reply.

A different request returns a table to the top only if none of the
visible row IDs remain. The table scrolls just far enough to show a new
current row, and waits while the order is held. A hold ends after ten
seconds without a pointer move, wheel event or key in the table. The
focused row keeps its node when the other rows move around it.

Return up to 500 rows at once. For longer lists, declare one nullable
`Sift` field on a query and return `Paged[Row]` directly or as a field of
the result. The table supplies the current sort and filter on each read.

```python
from dataclasses import dataclass

from src.ui.web.workspace.kit.commands import Paged, Sift
from src.ui.web.workspace.kit.listing import listed


@dataclass(frozen=True)
class Ask:
    sift: Sift | None


@panel.query("items.read", label="Items", menu=("Tools",))
def read(call, request: Ask) -> Paged[Row]:
    return listed(rows_for(call), request.sift)
```

Before a page's script, extension or manifest is deleted, run
`py scripts/workspace_page_move.py check <page> --delete <paths>` and record
the step with `record` once it is clear.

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
The reply that asks for a review names in `withheld` the request fields the
command declares as a `Secret`. The review shows `[withheld]` in their place,
as it does for the names in the command's `redact`, and shows a typed line in
full. A hand-written command names its secret fields in `redact`.

A reviewed command whose classes are TX, or TX and WRITES, follows the Safety
switches, and so does one whose callable sets `follows_safety = True`. A send
that also changes a setting or access goes in `ALWAYS_ASKS`, in `dispatch.py`
and `tickets.js`, and `test_dispatch.py` names every command that follows. While
the `asking` capability is false, the reply that asks for its review also holds
`unasked: true`, and the page confirms it without showing the review. The
decision, the subjects and the start guard are checked as for any other review.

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
