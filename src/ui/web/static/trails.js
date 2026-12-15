(function () {
  "use strict";

  const card = document.getElementById("drive-trails");
  if (!card) return;
  const saved = document.getElementById("trail-saved");
  const sessions = document.getElementById("trail-session");
  const name = document.getElementById("trail-name");
  const status = document.getElementById("trail-result");
  const save = document.getElementById("trail-save");
  const trails = "/api/maps/trails";
  let points = [];

  function action(button, progress, run) {
    button.addEventListener("click", async () => {
      if (card.disabled || button.disabled) return;
      card.disabled = true;
      status.textContent = progress;
      try {
        await run();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        card.disabled = false;
      }
    });
  }

  async function request(url, draft) {
    let response, data;
    try {
      response = await fetch(url, draft ? {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN },
        body: JSON.stringify(draft)
      } : { credentials: "same-origin" });
      data = await response.json();
    } catch {
      throw new Error(draft ? "Could not confirm the save. Check the saved trails before trying again." :
        "Could not read the result. Refresh the workspace and try again.");
    }
    if (response.ok) return data;
    if (response.status === 409 && draft && !draft.replace && typeof data.exists === "string" && data.exists) {
      if (!window.confirm('Replace the saved trail "' + data.exists + '" with the loaded points?')) {
        throw new Error("Kept " + data.exists + " unchanged. Choose another name to save a copy.");
      }
      return request(trails, { ...draft, replace: data.exists });
    }
    throw new Error(data.error || "Could not complete the trail request.");
  }

  function choices(select, button, rows, empty) {
    select.replaceChildren();
    for (const row of rows) {
      const option = document.createElement("option");
      option.value = row.name ?? row.id;
      option.textContent = row.name ?? row.id + " · " + row.state;
      select.appendChild(option);
    }
    if (!rows.length) {
      const option = document.createElement("option");
      option.textContent = empty;
      select.appendChild(option);
    }
    select.disabled = button.disabled = !rows.length;
  }

  async function listTrails() {
    const data = await request(trails);
    choices(saved, document.getElementById("trail-open"), data.trails, "No saved trails");
  }

  action(document.getElementById("trail-refresh"), "Listing trails and sessions…", async () => {
    await listTrails();
    const rows = [];
    let cursor = 0;
    while (true) {
      const page = await request("/api/geo/layers?cursor=" + cursor);
      rows.push(...page.sessions);
      if (!page.more || page.next_cursor <= cursor) break;
      cursor = page.next_cursor;
    }
    choices(sessions, document.getElementById("trail-load"), rows, "No sessions");
    status.textContent = "Lists updated.";
  });

  function pointCount(count) {
    return count + (count === 1 ? " point" : " points");
  }

  function showTrail(label, pairs, fileName, total) {
    const coordinates = pairs.map(pair => pair.join(", ")).join("\n");
    const count = total > pairs.length ?
      "Sampled track. This snapshot contains " + pairs.length + " of " + total + " GPS fixes." :
      pointCount(pairs.length) + ".";
    points = pairs;
    document.getElementById("trail-points").textContent = coordinates;
    document.getElementById("trail-preview").hidden = false;
    document.getElementById("trail-summary").textContent = label + " · " + count;
    name.value = fileName;
    name.disabled = save.disabled = false;
    status.textContent = "Trail loaded.";
  }

  action(document.getElementById("trail-load"), "Reading the GPS track…", async () => {
    const id = sessions.value;
    if (!id) throw new Error("Choose a drive session.");
    const data = await request("/api/geo/tracks?session=" + encodeURIComponent(id));
    const track = data.tracks.find(row => row.session === id);
    if (!track?.points.length) throw new Error("This session has no GPS track.");
    showTrail("Map snapshot from " + id, track.points.map(p => [p.lat, p.lon]), "", track.total);
  });

  action(document.getElementById("trail-open"), "Opening trail…", async () => {
    const data = await request(trails + "/" + encodeURIComponent(saved.value));
    showTrail("Past trail · " + data.name, data.points, data.name);
  });

  action(save, "Saving trail…", async () => {
    if (!name.value.trim()) throw new Error("Give the trail a name.");
    const result = await request(trails, { name: name.value, points });
    const message = "Saved " + result.name + " · " + pointCount(result.count) + ".";
    status.textContent = message;
    try {
      await listTrails();
      saved.value = result.name;
    } catch (error) {
      status.textContent = message + " " + error.message;
    }
  });
})();
