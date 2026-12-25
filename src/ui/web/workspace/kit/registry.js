(function (root) {
  'use strict';

  const fields = [
    'id', 'label', 'page', 'menuPath', 'shortcut', 'dangerClass', 'qualifiers',
    'prerequisites', 'roles', 'hosts', 'context', 'handler', 'requestSchema',
    'confirmation', 'outputs',
  ];
  const menus = ['File', 'Edit', 'View', 'Go', 'Run', 'Statistics', 'Tools', 'Help'];
  const hosts = ['browser', 'webview', 'qtwebengine'];
  const classes = ['READ', 'TX', 'WRITES', 'ERASES', 'SHARES', 'ADMIN', 'STOP'];
  const chords = [
    'F5', 'Shift+F5', 'Ctrl+Enter', 'Ctrl+K', 'Ctrl+C', 'Ctrl+G', 'Ctrl+F',
    'Ctrl+PageUp', 'Ctrl+PageDown', 'Ctrl+Shift+F12', 'F10', 'Shift+F10', '/',
  ];
  const types = {
    string: value => typeof value === 'string',
    boolean: value => typeof value === 'boolean',
    integer: Number.isSafeInteger,
    number: value => Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER,
  };
  // Only a declared command may use these, and only in a version 2 snapshot. A trailing "?"
  // also accepts null, so an absent optional value still arrives under its key.
  const kinds = { ...types, list: Array.isArray, record };
  for (const [kind, accepts] of Object.entries(kinds)) {
    kinds[kind + '?'] = value => value === null || accepts(value);
  }
  const versions = { 1: types, 2: kinds };
  const newest = Math.max(...Object.keys(versions).map(Number));
  const OLDER = 'This page is older than the app. Reload it.';

  function check(ok, field) {
    if (!ok) throw new Error(field);
  }

  function record(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value)
      && Object.getPrototypeOf(value) === Object.prototype;
  }

  function shape(value, keys) {
    return record(value) && Object.keys(value).length === keys.length
      && keys.every(key => Object.hasOwn(value, key));
  }

  function text(value) {
    return typeof value === 'string' && value && value === value.trim() && !/\p{C}/u.test(value);
  }

  function identifier(value) {
    return typeof value === 'string' && /^[a-zA-Z][a-zA-Z0-9_.-]*$/.test(value);
  }

  function names(values, field, allowed, empty = false) {
    check(Array.isArray(values) && (empty || values.length)
      && new Set(values).size === values.length, field);
    for (const name of values) {
      check(identifier(name) && (allowed === null || allowed.includes(name)), field);
    }
  }

  function validate(item, catalog, allowed = types) {
    check(record(item) && Object.hasOwn(item, 'dangerClass'), 'dangerClass');
    check(shape(item, fields), 'command fields');
    check(identifier(item.id) && text(item.label), 'command');
    check(identifier(item.page) && catalog.pages.includes(item.page), 'page');
    check(identifier(item.handler) && catalog.handlers.includes(item.handler), 'handler');
    names(item.roles, 'roles', catalog.roles);
    names(item.hosts, 'hosts', hosts);
    names(item.context, 'context', [...catalog.contexts, 'global']);
    names(item.dangerClass, 'dangerClass', classes);
    names(item.qualifiers, 'qualifiers', ['lab-only', 'illegal-tx'], true);
    const standalone = item.dangerClass.some(risk => risk === 'READ' || risk === 'STOP');
    if (standalone) check(item.dangerClass.length === 1 && !item.qualifiers.length, 'dangerClass');
    check(item.confirmation === (standalone ? 'none' : 'required'), 'confirmation');

    const path = item.menuPath;
    check(Array.isArray(path) && path.length >= 2 && menus.includes(path[0])
      && path.every(text), 'menuPath');
    check(item.shortcut === null || chords.includes(item.shortcut), 'shortcut');
    check(Array.isArray(item.prerequisites), 'prerequisites');
    if (item.shortcut === 'Ctrl+Shift+F12') {
      check(item.dangerClass[0] === 'STOP' && path[0] === 'Run' && item.context.length === 1
        && item.context[0] === 'global' && !item.prerequisites.length, 'shortcut');
    }
    const seen = new Set();
    for (const rule of item.prerequisites) {
      check(shape(rule, ['capability', 'equals', 'reason']) && identifier(rule.capability)
        && catalog.capabilities.includes(rule.capability) && !seen.has(rule.capability)
        && typeof rule.equals === 'boolean' && text(rule.reason), 'prerequisites');
      seen.add(rule.capability);
    }
    check(record(item.requestSchema), 'requestSchema');
    for (const [name, kind] of Object.entries(item.requestSchema)) {
      check(identifier(name) && typeof kind === 'string' && Object.hasOwn(allowed, kind), 'requestSchema');
    }
    check(Array.isArray(item.outputs), 'outputs');
    for (const output of item.outputs) {
      check(shape(output, ['type', 'redact']) && identifier(output.type), 'outputs');
      names(output.redact, 'redact', null, true);
    }
  }

  function freeze(value) {
    if (value && typeof value === 'object') {
      Object.values(value).forEach(freeze);
      Object.freeze(value);
    }
    return value;
  }

  function createRegistry(snapshot, catalog, {serverChecks = false} = {}) {
    // A page kept open across an update meets a version it was written before.
    if (Number.isInteger(snapshot?.version) && snapshot.version > newest) {
      throw Object.assign(new Error(OLDER), { older: true });
    }
    check(shape(snapshot, ['version', 'revision', 'commands', 'disabled'])
      && Number.isInteger(snapshot.version) && Object.hasOwn(versions, snapshot.version)
      && text(snapshot.revision)
      && Array.isArray(snapshot.commands) && record(snapshot.disabled), 'registry');
    const { version, commands, revision, disabled } = structuredClone(snapshot);
    let extended = false;
    const byId = new Map();
    const paths = [];
    const shortcuts = new Map();
    for (const item of commands) {
      validate(item, catalog, versions[version]);
      extended ||= Object.values(item.requestSchema).some(kind => !Object.hasOwn(types, kind));
      check(!byId.has(item.id), 'duplicate id');
      byId.set(item.id, item);
      const path = item.menuPath.map(part => part.toLowerCase().replace(/\s+/g, ' '));
      check(!paths.some(other => other.slice(0, path.length).every((part, i) => path[i] === part)),
        'duplicate menuPath');
      paths.push(path);
      if (item.shortcut) {
        const used = shortcuts.get(item.shortcut) || new Set();
        check(!used.size || (!used.has('global') && !item.context.includes('global')
          && item.context.every(name => !used.has(name))), 'duplicate shortcut');
        item.context.forEach(name => used.add(name));
        shortcuts.set(item.shortcut, used);
      }
    }
    // The server sends version 2 exactly when a command needs a kind version 1 cannot carry.
    check(extended === (version === 2), 'registry');
    for (const [id, reason] of Object.entries(disabled)) {
      check(byId.has(id) && text(reason), 'disabled');
    }
    freeze(commands);

    function reason(id, current) {
      const item = byId.get(id);
      if (!item || !item.hosts.includes(current.host)) return 'Command unavailable.';
      if (Object.hasOwn(disabled, id)) return disabled[id];
      if (!item.roles.includes(current.role)) return 'Command unavailable.';
      if (!item.context.includes('global') && !item.context.includes(current.context)) {
        return 'Move focus to the command area.';
      }
      for (const rule of item.prerequisites) {
        if (!Object.hasOwn(current.capabilities, rule.capability)
          || current.capabilities[rule.capability] !== rule.equals) return rule.reason;
      }
      return null;
    }

    function resolve(event, current) {
      check(shape(event, ['id', 'registryRevision', 'documentId', 'revision', 'request']), 'event');
      check(text(event.registryRevision) && text(current.documentId)
        && event.documentId === current.documentId && Number.isSafeInteger(event.revision),
        'stale command');
      const blocked = reason(event.id, current);
      if (blocked) throw new Error(blocked);
      const item = byId.get(event.id);
      // Standalone previews have no server to recheck the target and current access.
      if (!serverChecks || item.confirmation === 'required') {
        check(event.registryRevision === revision && event.revision === current.revision, 'stale command');
      }
      check(shape(event.request, Object.keys(item.requestSchema)), 'request');
      for (const [key, kind] of Object.entries(item.requestSchema)) {
        check(kinds[kind](event.request[key]), 'request');
      }
      return item;
    }

    return Object.freeze({ commands, revision, reason, resolve });
  }

  const api = Object.freeze({ createRegistry });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCCommandRegistry = api;
})(globalThis);
