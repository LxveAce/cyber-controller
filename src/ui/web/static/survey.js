(function () {
  "use strict";

  const hunt = document.getElementById("view-hunt");
  const wifi = document.getElementById("subpanel-hunt-wifi");
  const tiles = document.getElementById("hunt-wifi-tiles");
  if (!hunt || !wifi || !tiles) return;

  function surveyCount(value) {
    if (!Number.isSafeInteger(value) || value < 0) throw new Error("Invalid survey count");
    return value;
  }

  function channelSummary(data) {
    if (typeof data.per_channel !== "object" || Array.isArray(data.per_channel)) throw new Error("Invalid channels");
    const counts = Object.entries(data.per_channel)
      .sort(([a], [b]) => Number(a) - Number(b))
      .map(([channel, count]) => `Ch ${surveyCount(Number(channel))} · ${surveyCount(count)} ${count === 1 ? "AP" : "APs"}`);
    if (!counts.length) return ["No APs with a known channel.", ""];
    const advice = data.recommend_24 == null ? "No 2.4 GHz APs seen." :
      `Suggested 2.4 GHz channel ${surveyCount(data.recommend_24)} (overlap load ${surveyCount(data.recommend_24_load)})`;
    return [counts.join(" / "), advice];
  }

  function freshnessSummary(data) {
    if (surveyCount(data.total) === 0) return ["No targets with a last-seen time.", ""];
    [data.fresh, data.recent, data.stale, data.fresh_within_sec, data.recent_within_sec].forEach(surveyCount);
    const counts = `${data.fresh} live (≤ ${data.fresh_within_sec}s) · ` +
      `${data.recent} going stale · ${data.stale} stale (> ${data.recent_within_sec}s)`;
    const age = seconds => Number.isFinite(seconds) && seconds >= 0 ? `${Math.round(seconds)}s ago` : "unknown";
    return [counts, `Last seen · newest ${age(data.newest_age_sec)}, oldest ${age(data.oldest_age_sec)}`];
  }

  function summary(url, mainId, detailId, format) {
    const main = document.getElementById(mainId);
    const detail = document.getElementById(detailId);
    let active;
    return async function (visible) {
      if (!visible) {
        if (active) active.abort();
        active = null;
        main.textContent = "Loading…";
        detail.textContent = "";
        return;
      }
      if (active) return;
      const request = new AbortController();
      active = request;
      const timeout = setTimeout(() => request.abort(), 10000);
      let lines;
      try {
        const response = await fetch(url, { signal: request.signal, cache: "no-store" });
        if (response.status === 401 || response.status === 403) lines = ["Sign in again to refresh.", ""];
        else if (!response.ok) lines = ["Unavailable", ""];
        else lines = format(await response.json());
      } catch {
        lines = ["Unavailable", ""];
      } finally {
        clearTimeout(timeout);
      }
      if (active !== request) return;
      active = null;
      main.textContent = lines[0];
      detail.textContent = lines[1];
    };
  }

  const channels = summary("/api/channels", "hunt-channel-occupancy", "hunt-channel-advice", channelSummary);
  const freshness = summary("/api/freshness", "hunt-pool-freshness", "hunt-pool-ages", freshnessSummary);
  let showing = false;
  function refreshSurvey() {
    const visible = !document.hidden && hunt.classList.contains("on") && wifi.classList.contains("on");
    if (!visible && !showing) return;
    showing = visible;
    channels(visible);
    freshness(visible);
  }

  // Hunt replaces the tiles on each pool snapshot, including adaptive refreshes.
  const observer = new MutationObserver(refreshSurvey);
  observer.observe(tiles, { childList: true });
  observer.observe(hunt, { attributeFilter: ["class"] });
  observer.observe(wifi, { attributeFilter: ["class"] });
  document.addEventListener("visibilitychange", refreshSurvey);
  refreshSurvey();
})();
