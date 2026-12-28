(function (root) {
  'use strict';

  const count = n => Number.isSafeInteger(n) && n >= 0 ? n : 'Unknown';

  function flipperStatus(tools) {
    if (tools?.cli) return 'qFlipper-cli found';
    if (tools?.gui) return 'qFlipper GUI only';
    return tools?.present === false ? 'qFlipper not installed' : 'qFlipper capability unknown';
  }

  function reportDetails(summary) {
    const local = Array.isArray(summary?.timeline);
    const levels = local ? summary.warning_classes : summary?.counts?.by_level;
    const timeline = local ? summary.timeline : [];
    const reports = timeline.filter(entry => entry.kind === 'report');
    const coverage = local
      ? !reports.length ? 'Unknown' : timeline.every(entry => entry.coverage === 'complete' && entry.kind === 'report')
        ? 'Complete' : 'Incomplete'
      : summary?.complete === true ? 'Complete' : summary?.complete === false
        ? 'Incomplete · ' + (summary.coverage || 'Unknown') : 'Unknown';
    const values = ['High', 'Medium', 'Low'].map(key => [key, count(levels?.[key])]);
    const total = local && reports.length && values.every(([, n]) => Number.isInteger(n))
      ? values.reduce((sum, [, n]) => sum + n, 0) : count(summary?.counts?.warnings);
    const facts = [['Warnings', total], ...values];
    if (!local) facts.push(['Informational', count(summary?.counts?.informational)],
      ['Skipped', count(summary?.counts?.skipped)]);
    const intervals = timeline.map(entry => {
      const span = (entry.start || 'Unknown') + ' to ' + (entry.end || 'Unknown');
      if (entry.kind === 'gap') return 'Gap · ' + span;
      return [span, 'rayhunter ' + (entry.daemon_version || 'Unknown'),
        entry.coverage || 'Unknown', ...(entry.coverage_reasons || [])].join(' · ');
    });
    return { coverage, facts, intervals };
  }

  // Panels draw this page. The shell still opens each page's own view before it shows them.
  const mount = () => ({ update() {}, destroy() {} });

  const api = Object.freeze({ version: 1, mount, flipperStatus, reportDetails });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCAccessories = api;
})(globalThis);
