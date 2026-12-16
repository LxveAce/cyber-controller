"use strict";

const snapshot = {
  documentId: "inventory",
  revision: 1,
  sections: [
    "Inventory", "Accessories", "Firmware", "LoRa", "Mesh", "Nodes",
    "OS images", "Protection", "Receivers", "Remote", "Scanner nodes",
  ],
  devices: [
    { name: "Simulated node 01", link: "Disconnected", state: "Uncertain write" },
    { name: "Simulated node 02", link: "Disconnected", state: "Unknown" },
    { name: "Simulated receiver", link: "Disconnected", state: "Unknown" },
  ],
};

const fixtures = {
  routes: {
    "GET /fixtures/inventory": { body: snapshot },
    "POST /fixtures/stop": { body: { message: "Simulated stop requested" } },
  },
};

const html = `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Cyber Controller · Offline inventory</title>
<style>
  :root {
    --canvas:#10151B; --pane:#171E26; --header:#202934; --line:#36414E; --row:#28323C;
    --text:#E4EBF2; --secondary:#ABB9C8; --focus:#86C8FF; --selected:#1C405D;
    --warning:#F4C177; --danger:#FF9696;
  }
  @media (prefers-color-scheme: light) {
    :root {
      --canvas:#FFFFFF; --pane:#F5F7FA; --header:#E9EEF3; --line:#BAC5D0; --row:#DCE3EB;
      --text:#17212E; --secondary:#495D71; --focus:#005899; --selected:#D5EAFD;
      --warning:#814800; --danger:#A31E28;
    }
  }
  * { box-sizing:border-box }
  body, dialog { background:var(--canvas); color:var(--text); font:14px "Segoe UI",system-ui,sans-serif }
  body { margin:0; min-height:100vh; display:flex; flex-direction:column }
  header, footer, .actions {
    display:flex; align-items:center; flex-wrap:wrap; gap:12px; padding:4px 12px;
    background:var(--pane); border-bottom:1px solid var(--line)
  }
  header { min-height:34px }
  h1, h2, strong { font-size:15px; font-weight:600; margin:0 }
  button {
    font:inherit; font-size:13px; color:var(--text); background:var(--pane);
    min-height:24px; padding:0 8px; border:1px solid var(--secondary); border-radius:3px
  }
  button:focus-visible { outline:2px solid var(--focus); outline-offset:2px }
  .stop { margin-left:auto; color:var(--danger); border-color:currentColor; font-weight:650 }
  .workspace { display:flex; flex:1 }
  aside { width:225px; background:var(--pane); border-right:1px solid var(--line) }
  aside h2 { font-size:11px; letter-spacing:1.4px; font-weight:650; padding:12px }
  aside strong { display:block; padding:0 12px; line-height:25px; background:var(--header) }
  ul { list-style:none; padding:0; margin:0 }
  li { padding-left:20px; line-height:22px }
  [aria-current] { background:var(--selected); border-left:3px solid var(--focus); font-weight:600 }
  main { flex:1; min-width:0 }
  .actions { min-height:36px }
  .actions span { margin-left:auto }
  table { width:100%; border-collapse:collapse; font-size:13px; text-align:left }
  th, td { padding:0 10px; height:22px; border-bottom:1px solid var(--row) }
  th { height:24px; background:var(--header); font-weight:600 }
  span, aside h2, footer { color:var(--secondary) }
  tbody tr:first-child td:last-child { color:var(--warning) }
  footer { min-height:24px; border-top:1px solid var(--line); font-size:12px; justify-content:space-between }
  dialog { padding:16px; border:1px solid var(--secondary) }
  dialog .actions { padding:8px }
  @media (max-width:1120px) {
    aside { width:195px }
    aside strong { line-height:23px }
  }
  @media (max-width:980px) { aside { display:none } }
  @media (max-width:640px) {
    td, th { padding:0 6px }
    header, .actions, footer { gap:8px }
  }
</style>
<header aria-label="Workspace">
  <strong>Cyber Controller</strong><span>Offline · Synthetic data</span>
  <button class="stop" id="stop">STOP ALL</button>
</header>
<div class="workspace">
  <aside aria-label="Workspace outline">
    <h2>WORKSPACE</h2><strong>Devices</strong><ul></ul>
  </aside>
  <main aria-labelledby="title">
    <div class="actions">
      <h1 id="title">Inventory</h1><span id="age"></span>
      <button id="review" aria-haspopup="dialog">Review write</button>
    </div>
    <table aria-label="Synthetic devices">
      <thead><tr><th>Device</th><th>Link</th><th>Last write</th></tr></thead>
      <tbody></tbody>
    </table>
  </main>
</div>
<footer><output role="status">Offline snapshot</output><span>No hardware connected</span></footer>
<dialog aria-labelledby="warning" aria-describedby="reason">
  <h2 id="warning">Uncertain write</h2>
  <p id="reason">The link dropped before verification. No retry was sent.</p>
  <div class="actions">
    <button id="close" autofocus>Close</button>
    <button class="stop" id="dialog-stop">STOP ALL</button>
  </div>
</dialog>
</html>`;

async function mount(harness) {
  const response = await harness.fetch("/fixtures/inventory");
  const data = await response.json();
  const find = selector => document.querySelector(selector);
  for (const section of data.sections) {
    const item = document.createElement("li");
    item.textContent = section;
    if (section === find("h1").textContent) item.setAttribute("aria-current", "page");
    find("ul").append(item);
  }
  for (const { name, link, state } of data.devices) {
    const row = find("tbody").insertRow();
    for (const text of [name, link, state]) row.insertCell().textContent = text;
  }
  const captured = harness.now();
  function updateAge() {
    find("#age").textContent = "Snapshot age " + (harness.now() - captured) / 1000 + " s";
  }
  updateAge();
  harness.setTimeout(updateAge, 1000);
  const dialog = find("dialog");
  find("#review").onclick = () => dialog.showModal();
  find("#close").onclick = () => dialog.close();
  dialog.onkeydown = event => {
    if (event.key !== "Tab") return;
    const first = find("#close");
    const last = find("#dialog-stop");
    if (event.target !== (event.shiftKey ? first : last)) return;
    event.preventDefault();
    (event.shiftKey ? last : first).focus();
  };
  for (const button of document.querySelectorAll(".stop")) {
    button.onclick = async () => {
      const reply = await harness.fetch("/fixtures/stop", { method: "POST" });
      find("output").textContent = (await reply.json()).message;
      if (dialog.open) dialog.close();
    };
  }
}

module.exports = { fixtures, html, mount };
