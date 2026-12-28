CCPanel.arrange("help", "problemreport", {parts: [{omit: "help.support"}]});

window.CCProblemReport = function (root) {
  const anchor = "#report-history";
  const fromDock = location.hash === anchor;
  // The tab router accepts only page addresses. Restore the fragment once the form exists.
  if (fromDock) history.replaceState(history.state, "", location.pathname + location.search);

  function focusHistory() {
    const scope = root.querySelector('[data-family="terminal.exclude"] input');
    if (!scope) return;
    history.replaceState(history.state, "", anchor);
    scope.focus();
    scope.scrollIntoView({block: "center"});
  }

  function follow(event) {
    const link = event.target.closest("a");
    if (link?.hash !== anchor || link.origin !== location.origin || link.pathname !== location.pathname ||
        event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    focusHistory();
  }

  let note;
  const mounted = new MutationObserver(() => {
    note = root.querySelector('[data-family="help.report"] [data-field="note"]');
    if (!note) return;
    mounted.disconnect();
    note.spellcheck = false;
    const first = root.querySelector('[data-family="help.report"] [value="none"]');
    first.checked = true;
    first.dispatchEvent(new Event("change", {bubbles: true}));
    if (fromDock) focusHistory();
  });
  mounted.observe(root, {childList: true, subtree: true});
  document.addEventListener("click", follow);
  return {
    update() {
      note?.dispatchEvent(new Event("input", {bubbles: true}));
    },
    destroy() {
      mounted.disconnect();
      document.removeEventListener("click", follow);
    }
  };
};
