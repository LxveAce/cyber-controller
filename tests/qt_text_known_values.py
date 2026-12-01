"""The values that are let through to a Qt call that reads markup, one entry per call.

Read by ``tests/test_qt_text_is_never_markup.py``. An entry is the file, the function around
the call and the source text of the value, and why it is let through. It is matched by those
three and not by line, and an entry that matches no call fails, so the list only shrinks.

``APP_OWN`` is a value the app makes itself: its own words and numbers. Every other reason is a
debt: text that came from outside, shown raw in a Qt tab that no launch reaches. Such text has
to go through ``src.ui.qt.plain_text`` before a launch reaches those tabs, and a test fails
when one does first.
"""

APP_OWN = "the app's own words"
_NOT_YET = "not yet: a Qt tab no launch reaches; "
KINDS = {
    "AIR": _NOT_YET + "from the air",
    "BOARD": _NOT_YET + "from a board, a port or a drive",
    "ERROR": _NOT_YET + "an error's text",
    "FILE": _NOT_YET + "a file's",
    "REPLY": _NOT_YET + "a reply from the network",
    "TYPED": _NOT_YET + "what the person typed or chose",
    "TOOL": _NOT_YET + "a tool's output",
}
AIR, BOARD, ERROR, FILE, REPLY, TYPED, TOOL = (KINDS[kind] for kind in KINDS)

KNOWN = [
    # src/ui/qt/biscuit.py
    ('src/ui/qt/biscuit.py', 'OperationCard.__init__', "icon or '•'", APP_OWN),
    ('src/ui/qt/biscuit.py', 'OperationCard.__init__', 'title', APP_OWN),
    ('src/ui/qt/biscuit.py', 'OperationCard.__init__', 'description', APP_OWN),
    ('src/ui/qt/biscuit.py', 'StatTile.__init__', 'value', APP_OWN),
    ('src/ui/qt/biscuit.py', 'StatTile.__init__', 'label', APP_OWN),
    ('src/ui/qt/biscuit.py', 'StatTile.set_value', 'str(value)', APP_OWN),
    ('src/ui/qt/biscuit.py', 'HelpSheet.__init__', "spec.get('title', 'Help')", APP_OWN),
    ('src/ui/qt/biscuit.py', 'HelpSheet.__init__', "spec['summary']", APP_OWN),
    ('src/ui/qt/biscuit.py', 'HelpSheet.__init__', "f'{i}.  {tip}'", APP_OWN),
    ('src/ui/qt/biscuit.py', 'HelpSheet._heading', 'text', APP_OWN),
    ('src/ui/qt/biscuit.py', 'HelpSheet._section', "f'{icon}  {name}'", APP_OWN),
    ('src/ui/qt/biscuit.py', 'HelpSheet._section', 'desc', APP_OWN),
    ('src/ui/qt/biscuit.py', 'OperationDetail.__init__', 'title', APP_OWN),
    ('src/ui/qt/biscuit.py', 'OperationDetail.set_running',
     "status or ('Running' if running else 'Ready')", APP_OWN),
    ('src/ui/qt/biscuit.py', 'OperationDetail.set_ready', 'reason', APP_OWN),
    # src/ui/qt/ble_analyzer_tab.py
    ('src/ui/qt/ble_analyzer_tab.py', 'BleAnalyzerTab._refresh',
     'f"{s[\'fresh\']} present · {s[\'total\']} seen · {s[\'trackers\']} tracker(s) · {s[\'named\''
     ']} named · strongest {strongest}"', APP_OWN),
    # src/ui/qt/blue_jammer_panel.py
    ('src/ui/qt/blue_jammer_panel.py', 'BlueJammerPanel.__init__',
     'f"<b style=\'color:{C.WARNING};\'>&#9888; BlueJammer-V2 &mdash; remote control</b><br>Operat'
     'ing an RF jammer is <b>illegal</b> outside an authorized RF-shielded enclosure (47&nbsp;U.S.'
     'C. &sect;333) &mdash; use only on hardware you own, in a lawful, shielded lab. <b>Remote con'
     'trol is a safety feature:</b> arm and, critically, <b>STOP</b> the device without standing n'
     'ext to an active transmitter.<br>The control frames are closed-source, so the app <b>never s'
     'ends guessed frames</b>: live arming activates once you <b>load a validated control map capt'
     'ured from your own device</b>, or drive it via its web UI. <b>STOP/Idle is always available;'
     ' arming needs the shielded-enclosure confirmation below.</b> Web UI: <code>http://192.168.1.'
     '1</code> (Wi-Fi <code>BlueJ-V2_by_@emensta</code> / <code>NoConn1337</code>, 5&nbsp;GHz)."',
     APP_OWN),
    ('src/ui/qt/blue_jammer_panel.py', 'BlueJammerPanel._bj_enqueue', 'pending_text', APP_OWN),
    ('src/ui/qt/blue_jammer_panel.py', 'BlueJammerPanel._bj_on_result', 'text', APP_OWN),
    ('src/ui/qt/blue_jammer_panel.py', 'BlueJammerPanel._bj_set_mode',
     "f'Arm BlueJammer in {mode.value} mode?\\n\\nOperating an RF jammer is illegal outside an aut"
     'horized, RF-shielded enclosure (47 U.S.C. §333), on hardware you own. STOP is always availab'
     "le.'", APP_OWN),
    ('src/ui/qt/blue_jammer_panel.py', 'BlueJammerPanel._bj_load_map',
     "f'Could not load control map: {exc}'", FILE),
    ('src/ui/qt/blue_jammer_panel.py', 'BlueJammerPanel._bj_load_map',
     'self._bj_map_summary()', APP_OWN),
    ('src/ui/qt/blue_jammer_panel.py', 'BlueJammerPanel._bj_load_map_from_settings',
     'self._bj_map_summary()', APP_OWN),
    # src/ui/qt/broadcast_tab.py
    ('src/ui/qt/broadcast_tab.py', 'BroadcastBar.__init__', 'self._set_status', ERROR),
    ('src/ui/qt/broadcast_tab.py', 'BroadcastBar._section_label', 'text', APP_OWN),
    ('src/ui/qt/broadcast_tab.py', 'BroadcastBar._refresh_enabled',
     "'No connected device can do this.' if n == 0 else f'{n} device(s) will run this.'", APP_OWN),
    ('src/ui/qt/broadcast_tab.py', 'BroadcastBar._launch',
     'f"No connected device supports \'{plan.action.label}\'."', APP_OWN),
    ('src/ui/qt/broadcast_tab.py', 'BroadcastBar._launch',
     'self._warning_text(plan, danger)', APP_OWN),
    ('src/ui/qt/broadcast_tab.py', 'BroadcastBar._launch',
     'f"Broadcast \'{plan.action.label}\' cancelled."', APP_OWN),
    ('src/ui/qt/broadcast_tab.py', 'BroadcastBar._dispatch_async',
     'f"Broadcasting \'{plan.action.label}\' to {len(plan.concrete)} device(s)…"', APP_OWN),
    # src/ui/qt/bug_report_dialog.py
    ('src/ui/qt/bug_report_dialog.py', 'BugReportDialog._save', 'str(exc)', ERROR),
    ('src/ui/qt/bug_report_dialog.py', 'BugReportDialog._save',
     "f'Bug report saved to:\\n{path}'", TYPED),
    ('src/ui/qt/bug_report_dialog.py', 'BugReportDialog._github', 'str(exc)', ERROR),
    # src/ui/qt/crack_lab_tab.py
    ('src/ui/qt/crack_lab_tab.py', '_WordlistCatalogDialog.__init__',
     'wm.install_choices_text()', APP_OWN),
    ('src/ui/qt/crack_lab_tab.py', '_WordlistCatalogDialog.__init__',
     'f"<b>{spec.name}</b> — {wm.format_size(spec.size_bytes)} [{spec.category}] · {pin}<br><span '
     'style=\'color:#8b949e;\'>{spec.description}</span>"', APP_OWN),
    ('src/ui/qt/crack_lab_tab.py', '_ToolsDialog.__init__',
     "f'<b>{pack.tool}</b> {pack.version} — bundled (encrypted). Enable to unpack it and use its f"
     "ull CLI from the terminal.'", APP_OWN),
    ('src/ui/qt/crack_lab_tab.py', '_ToolsDialog.__init__',
     "f'✓ {r.tool} already detected ({r.source}) — usable as-is.'", APP_OWN),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab.load_capture',
     'f"Could not stage this capture\'s hashline to a file: {exc}"', ERROR),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_export_captures', 'str(exc)', ERROR),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_export_captures',
     "f'Wrote {n} capture(s) to {path}'", TYPED),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._refresh_tools',
     "'   '.join(parts) or 'no tools detected'", APP_OWN),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._pick_byo_wordlist', 'str(exc)', ERROR),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_run',
     "f'{who} was already cracked — the recovered key is:\\n\\n{done.password}\\n\\nRun the dictio"
     "nary attack again anyway?'", AIR),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_run',
     "f'✓ KEY (already recovered) for {who}: {done.password}'", AIR),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_run', 'str(exc)', ERROR),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_run', 'cp.consent_prompt_text()', APP_OWN),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_done',
     "f'✓ KEY FOUND for {who}: {result.password}'", AIR),
    ('src/ui/qt/crack_lab_tab.py', 'CrackLabTab._on_done',
     'f"no key recovered — {result.detail or \'not in wordlist\'}"', TOOL),
    # src/ui/qt/cross_comm_tab.py
    ('src/ui/qt/cross_comm_tab.py', '_make_card', 'title', APP_OWN),
    ('src/ui/qt/cross_comm_tab.py', 'CrossCommTab._append_event',
     'f"<span style=\'color:#8b949e\'>[{topic}]</span> {summary}"', AIR),
    ('src/ui/qt/cross_comm_tab.py', 'CrossCommTab._refresh_pool',
     "f'{len(targets)} targets'", APP_OWN),
    ('src/ui/qt/cross_comm_tab.py', 'CrossCommTab._append_action_history',
     "f'MAC: {target_mac}\\nSSID: {target_ssid}'", AIR),
    ('src/ui/qt/cross_comm_tab.py', 'CrossCommTab._append_action_history', 'detail', BOARD),
    ('src/ui/qt/cross_comm_tab.py', 'CrossCommTab._append_action_history',
     'f"{count} action{(\'s\' if count != 1 else \'\')}"', APP_OWN),
    # src/ui/qt/detachable_tabs.py
    ('src/ui/qt/detachable_tabs.py', 'PopoutWindow.__init__', "f'❐  {tab_text}'", APP_OWN),
    # src/ui/qt/device_dashboard.py
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._card', 'title.upper()', APP_OWN),
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._card', 'meta', APP_OWN),
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._render_cross_comm',
     "f'{total} target' + ('' if total == 1 else 's') + extra", APP_OWN),
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._render_selected_device', 'health', BOARD),
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._render_selected_device',
     'cs if unknown else cs.upper()', BOARD),
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._render_selected_device', 'telem', BOARD),
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._render_selected_device', 'alert', BOARD),
    ('src/ui/qt/device_dashboard.py', 'DeviceDashboard._render_selected_device', 'snap', AIR),
    # src/ui/qt/device_tab.py
    ('src/ui/qt/device_tab.py', 'DeviceTab._build_ui',
     'f"<b style=\'color:{C.WARNING};\'>&#9888; BlueJammer-V2 &mdash; remote control</b><br>Operat'
     'ing an RF jammer is <b>illegal</b> outside an authorized RF-shielded enclosure (47&nbsp;U.S.'
     'C. &sect;333) &mdash; use only on hardware you own, in a lawful, shielded lab. <b>Remote con'
     'trol is a safety feature:</b> arm and, critically, <b>STOP</b> the device without standing n'
     'ext to an active transmitter.<br>The control frames are closed-source, so the app <b>never s'
     'ends guessed frames</b>: live arming activates once you <b>load a validated control map capt'
     'ured from your own device</b>, or drive it via its web UI. <b>STOP/Idle is always available;'
     ' arming needs the shielded-enclosure confirmation below.</b> Web UI: <code>http://192.168.1.'
     '1</code> (Wi-Fi <code>BlueJ-V2_by_@emensta</code> / <code>NoConn1337</code>, 5&nbsp;GHz)."',
     APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_device_selected',
     "f'Serial Terminal — {dev.display_name}'", BOARD),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_connect',
     "f'[cross-comm ingest attach failed: {exc}]'", ERROR),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_connect', "f'[Connected to {port}]'", BOARD),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_connect', "f'[Error: {exc}]'", ERROR),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_disconnect', "f'[Disconnected from {port}]'", BOARD),
    ('src/ui/qt/device_tab.py', 'DeviceTab._reautodetect_after_probe',
     "f'[auto-detected {proto.protocol_name} — cross-comm parser switched]'", APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._set_probing_label',
     'f"Health: <span style=\'color:{C.TEXT_MUTED};\'>&#9679; probing&hellip;</span>"', APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._update_health_label',
     'self._format_health(dev)', BOARD),
    ('src/ui/qt/device_tab.py', 'DeviceTab._update_capabilities',
     'self._caps_chip_html(caps)', BOARD),
    ('src/ui/qt/device_tab.py', 'DeviceTab._update_telemetry', 'line', BOARD),
    ('src/ui/qt/device_tab.py', 'DeviceTab._bj_on_event',
     "f'[BlueJammer {kind}: {mode.value} via {transport}]'", APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._bj_enqueue', 'pending_text', APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._bj_on_result', 'text', APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._bj_set_mode',
     "f'Arm BlueJammer in {mode.value} mode?\\n\\nOperating an RF jammer is illegal outside an aut"
     'horized, RF-shielded enclosure (47 U.S.C. §333), on hardware you own. STOP is always availab'
     "le.'", APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._bj_load_map',
     "f'Could not load control map: {exc}'", FILE),
    ('src/ui/qt/device_tab.py', 'DeviceTab._bj_load_map', 'self._bj_map_summary()', APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._bj_load_map_from_settings',
     'self._bj_map_summary()', APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._resolve_placeholders',
     "(ci.description + '\\n\\n' if ci and getattr(ci, 'description', '') else '') + cmd", APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._resolve_placeholders', "f'[cancelled: {cmd}]'", TYPED),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_send',
     'safety.lab_only_warning_text(cmd, danger)', APP_OWN),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_send', "f'[cancelled: {cmd}]'", TYPED),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_send', "f'> {cmd}'", TYPED),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_send', "f'[Send error: {exc}]'", ERROR),
    ('src/ui/qt/device_tab.py', 'DeviceTab._on_line_received', 'html.escape(line)', BOARD),
    # src/ui/qt/flash_tab.py
    ('src/ui/qt/flash_tab.py', '_make_card', 'title.upper()', APP_OWN),
    ('src/ui/qt/flash_tab.py', '_make_card', 'meta', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._refresh_profiles', 'tip', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._recolor_profiles',
     "f'Detected: {chip}' if chip else 'Detected: —'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._browse_profile',
     "f'Not a valid firmware profile ({p.name}): {exc}'", ERROR),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect',
     'f"Detection flashes a small probe to the board on {port} to read its display, OVERWRITING it'
     's current firmware.\\n\\nYou\'ll re-flash real firmware afterward. Continue?"', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect', "f'Detecting board on {port}…'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect', 'self._log', TOOL),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect_chip', "f'Reading chip on {port}…'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_chip_detected',
     "f'Detected chip on {port}: {chip}'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_chip_detected',
     "f'Could not read the chip on {port} — the board may be busy, on the wrong port, or not auto-"
     "entering download mode (hold BOOT and retry).'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect_failed', "f'Detection failed: {msg}'", ERROR),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect_done', 'result.summary', BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect_done',
     'f"Detected {result.label or result.variant}. Your current firmware \'{current_name}\' suppor'
     'ts this panel — pick the matching board under \'Board / variant\', then Flash."', BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect_done',
     'f"""⚠ Could not positively identify the panel — best guess \'{result.variant}\'. If the scre'
     "en is blank or wrong after flashing, it's likely the wrong panel: try the other ST7789 build"
     ' (cyd_2432S028_2usb <-> cyd_2432S024_guition) or the 2.8" ILI9341 (cyd_2432S028), back up fi'
     'rst, then re-flash."""', BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_detect_done',
     'f"Pre-selected variant \'{result.variant}\'. Pick Marauder firmware and click Flash to insta'
     'll the correct build."', BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._confirm_generic_ili9341', 'text', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash',
     "f'Invalid firmware profile ({Path(profile_path).name}): {exc}'", ERROR),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash',
     'f"Could not load Dead Man\'s Switch setup dialog: {exc}"', ERROR),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash',
     'f"Dead Man\'s Switch setup is unavailable before configuration or password entry: {runtime_r'
     'eason}"', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash',
     'f"Dead Man\'s Switch enabled — opening setup for {profile_name} on {port}..."', BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash',
     "f'Flashing {profile.name} [{variant}] to {port} at {profile.baud} baud...'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash',
     "f'Flashing {profile.name} to {port} at {profile.baud} baud...'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._run_op._finish', 'ok_msg if ok else fail_msg', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_backup',
     "f'Backing up flash from {port} to {path}...'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_erase',
     "f'This will ERASE ALL flash on the device at {port}.\\n\\nThis is destructive and cannot be "
     "undone. Continue?'", APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_erase', "f'Erasing flash on {port}...'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash_queue',
     "f'Batch: flashing {len(jobs)} queued device(s) sequentially...'", APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._flash_next_in_batch',
     "f'Batch complete: {self._batch_ok}/{total} succeeded.'", APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._flash_next_in_batch',
     'f"Batch [{self._batch_idx + 1}]: no profile \'{profile_name}\' — skipping."', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._flash_next_in_batch',
     "f'Batch [{self._batch_idx + 1}]: invalid profile {Path(profile_path).name}: {exc}'", ERROR),
    ('src/ui/qt/flash_tab.py', 'FlashTab._flash_next_in_batch',
     "f'Batch [{self._batch_idx + 1}/{len(self._batch_jobs)}]: flashing {profile.name} to {port} a"
     "t {profile.baud} baud...'", BOARD),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_batch_item_done',
     'f"Batch [{self._batch_idx + 1}]: {(\'succeeded\' if success else \'FAILED\')}."', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_progress', 'msg', TOOL),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_flash_done', 'self._pending_flash_hint', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._refresh_vault_status',
     "f'Cached: {total} version(s) across {len(cached)} profile(s) ({size_mb:.1f} MB) — {profiles}"
     "'", APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_vault_download',
     'f"Vault: can\'t cache {profile_name} — {reason}"', APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_vault_download',
     "f'Downloading {profile_name} to vault...'", APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_vault_download', 'self._log', REPLY),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_vault_download._done',
     "f'Vault: downloaded {name} -> {result}'", APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_vault_download._done',
     "f'Vault: download failed for {name}'", APP_OWN),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_check_updates_done',
     '_format_update_report(updates, cached_count)', REPLY),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_check_updates_failed',
     "f'Firmware Vault: update check failed — {msg}'", REPLY),
    ('src/ui/qt/flash_tab.py', 'FlashTab._on_vault_clear',
     "f'Vault: cleared {deleted} cached file(s)'", APP_OWN),
    # src/ui/qt/flock_heatmap_tab.py
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab.__init__',
     'self._tile_cache.provider.attribution', APP_OWN),
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab._on_provider_changed',
     'self._tile_cache.provider.attribution', APP_OWN),
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab._rebuild',
     "' · '.join(parts) + f'{base_note}. Drag to pan · scroll to zoom.'", APP_OWN),
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab._on_live_status',
     "f'Fix: {fix_text} · {count} camera(s)'", APP_OWN),
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab._on_export_csv',
     "f'Exported {n} camera(s) to CSV.'", APP_OWN),
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab._on_export_csv',
     "f'Could not write CSV: {exc}'", ERROR),
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab._on_osm_imported',
     "f'{count} ALPR camera(s) from OpenStreetMap · {flock_osm.ODBL_ATTRIBUTION}'", APP_OWN),
    ('src/ui/qt/flock_heatmap_tab.py', 'FlockHeatmapTab._on_osm_failed',
     'f"Couldn\'t reach OpenStreetMap / Overpass — import failed. {msg}"', REPLY),
    # src/ui/qt/gate_setup_dialog.py
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._build_ui',
     'f"Destroy the app\'s keys after N wrong secrets in a row (0 = off, or {duress_wipe.FLOOR} to'
     ' {duress_wipe.LIMIT}):"', APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._label', "f'<b>{text}</b>'", APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._refresh',
     'access_gate.state_line()', APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._apply_policy',
     'f"Policy set to \'{self._policy.currentText()}\'."', APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._apply_policy', 'str(exc)', ERROR),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._apply_wipe',
     "f'The wipe is off at 0, or set to {duress_wipe.FLOOR} or more: one slip at the prompt, or tw"
     "o, must not destroy everything. Nothing was changed.'", APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._apply_wipe', 'wipe_question(n)', APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._apply_wipe',
     "said[:1].upper() + said[1:] + ('' if said.endswith('.') else '.')", APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._apply_wipe',
     "(f'The duress wipe is on, after {n} wrong secrets in a row.' if n else 'The duress wipe is o"
     "ff.') + ' Applies immediately.'", APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._set_password',
     "f'Admin password NOT changed. {refused}'", APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._create_key',
     "f'Write a Cyber Controller key file to:\\n\\n    {drive}\\n\\nKeep this USB safe — anyone wi"
     "th the file holds the key. Continue?'", BOARD),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._create_key',
     "f'Physical key NOT created. {refused}'", APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._create_key',
     "f'Physical key NOT created: {drive} could not be written.\\n{exc}\\nNothing was changed.'",
     ERROR),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._create_key',
     "f'Physical key {kid} created on {drive}. Applies on next launch.'", BOARD),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._make_recovery_code',
     "f'No recovery code was made. {refused}'", APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._written_down', 'code', APP_OWN),
    ('src/ui/qt/gate_setup_dialog.py', 'GateSetupDialog._clear',
     "f'The access gate was NOT removed. {refused}'", APP_OWN),
    # src/ui/qt/health_tab.py
    ('src/ui/qt/health_tab.py', '_make_card', 'title', APP_OWN),
    ('src/ui/qt/health_tab.py', 'HealthTab._build_ui',
     "'Processor utilization.\\n' + _usage_legend", APP_OWN),
    ('src/ui/qt/health_tab.py', 'HealthTab._build_ui',
     "'Memory (RAM) usage.\\n' + _usage_legend", APP_OWN),
    ('src/ui/qt/health_tab.py', 'HealthTab._build_ui',
     "'Disk (storage) usage.\\n' + _usage_legend", APP_OWN),
    ('src/ui/qt/health_tab.py', 'HealthTab._update_system', "f'{cpu:.1f}%'", APP_OWN),
    ('src/ui/qt/health_tab.py', 'HealthTab._update_system', "f'{used_mb}/{total_mb} MB'", APP_OWN),
    ('src/ui/qt/health_tab.py', 'HealthTab._update_system', "f'{used_gb}/{total_gb} GB'", APP_OWN),
    ('src/ui/qt/health_tab.py', 'HealthTab._update_system', "f'{batt:.0f}%'", APP_OWN),
    # src/ui/qt/howto_tab.py
    ('src/ui/qt/howto_tab.py', 'HowToTab._load', 'text', APP_OWN),
    # src/ui/qt/loading_splash.py
    ('src/ui/qt/loading_splash.py', 'LoadingSplash.set_status', 'text', APP_OWN),
    # src/ui/qt/loadout_dialog.py
    ('src/ui/qt/loadout_dialog.py', 'LoadoutDialog._checklist', 'title', APP_OWN),
    ('src/ui/qt/loadout_dialog.py', 'LoadoutDialog._checklist', 'descriptions[i]', APP_OWN),
    # src/ui/qt/macro_tab.py
    ('src/ui/qt/macro_tab.py', '_make_card', 'title', APP_OWN),
    ('src/ui/qt/macro_tab.py', 'MacroTab._on_macro_selected',
     "f'Failed to load macro:\\n{exc}'", ERROR),
    ('src/ui/qt/macro_tab.py', 'MacroTab._on_load_file', "f'Failed to load macro:\\n{exc}'", ERROR),
    ('src/ui/qt/macro_tab.py', 'MacroTab._on_delete_macro', "f'Delete {current.text()}?'", FILE),
    ('src/ui/qt/macro_tab.py', 'MacroTab._on_delete_macro',
     "f'Failed to delete macro:\\n{exc}'", ERROR),
    ('src/ui/qt/macro_tab.py', 'MacroTab._display_macro', 'macro.name', FILE),
    ('src/ui/qt/macro_tab.py', 'MacroTab._display_macro',
     "f'{macro.step_count} steps | {macro.total_duration_ms}ms | Protocol: {proto} | {desc}'",
     FILE),
    ('src/ui/qt/macro_tab.py', 'MacroTab._on_play',
     "f'Not connected to {port}. Connect first in the Devices tab.'", APP_OWN),
    ('src/ui/qt/macro_tab.py', 'MacroTab._on_save', "f'Failed to save macro:\\n{exc}'", ERROR),
    # src/ui/qt/main_window.py
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._sync_mode_chrome',
     'f\'  Mode: <span style="color:{color};font-weight:bold;">{label} ▾</span>  \'', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_connect',
     'f\'<span style="color:#f85149;">[{msg}]</span>\'', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_connect',
     'f\'<span style="color:{color};">[{port}] Connected</span>\'', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_connect',
     'f\'<span style="color:#f85149;">[{port}] Connection error: {exc}</span>\'', ERROR),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_disconnect',
     'f\'<span style="color:{color};">[{port}] Disconnected</span>\'', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_send',
     'f\'<span style="color:#f85149;">[{first} is not a bundled tool — the Computer target runs on'
     'ly the crack tools (aircrack-ng/hashcat/…); switch to Device(s) to send it to a board]</span'
     ">'", TYPED),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_send',
     'f\'<span style="color:{color};">[{port}] &gt; {cmd}</span>\'', TYPED),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_send',
     'f\'<span style="color:#f85149;">[{port}] Send error: {exc}</span>\'', ERROR),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_line',
     'f\'<span style="color:{color};">[{port}]</span> {html.escape(line)}\'', BOARD),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._pterm_on_activity',
     'f\'<span style="color:{color};">[{html.escape(source)}]</span> {html.escape(text)}\'', TOOL),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._dms_auth_result',
     'f\'<span style="color:#3fb950; font-weight:bold;">[DMS] Authenticated: {safe}</span>\'',
     BOARD),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._dms_auth_result',
     'f\'<span style="color:#f85149; font-weight:bold;">[DMS] Auth failed: {safe}</span>\'', BOARD),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._refresh_sidebar_devices',
     'f"{connected_count}/{total} device{(\'s\' if total != 1 else \'\')}"', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._refresh_sidebar_devices',
     'f\'<span style="color:{dot_color};">&#9679;</span> {status_text}\'', BOARD),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._refresh_status',
     "f'  CPU: {cpu:.0f}%  |  RAM: {mem:.0f}%  |  Devices: {n}/{total}  |  Targets: {targets}  '",
     APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._on_quick_send_command',
     "f'Failed to send command:\\n{exc}'", ERROR),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._on_terms', 'md', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._on_user_guide', 'html_body', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._on_about',
     "f'<h2>Cyber Controller v{_VERSION}</h2><p>Flagship cyberdeck-oriented all-in-one security ha"
     'rdware controller.</p><p><a href="{_GITHUB_URL}">GitHub</a></p><p>MIT License &mdash; LxveAc'
     "e 2026</p>'", APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._on_update_check_done',
     'f"You\'re up to date — v{_VERSION} is the latest release."', APP_OWN),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._begin_self_update.on_fail',
     'f"Couldn\'t install the update automatically:\\n{msg}\\n\\nOpening the release page so you c'
     'an download it manually."', REPLY),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._finish_self_update',
     "f'Could not apply the update:\\n{exc}'", ERROR),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._on_suicide_setup',
     "f'Could not open the setup dialog: {exc}\\n\\nEnsure the deadmans-switch submodule is initia"
     "lised:\\n  git submodule update --init deadmans-switch'", ERROR),
    ('src/ui/qt/main_window.py', 'CyberControllerWindow._on_suicide_setup',
     "f'Setup is unavailable before configuration or password entry:\\n\\n{runtime_reason}'",
     APP_OWN),
    ('src/ui/qt/main_window.py', 'launch_qt',
     "f'Your Cyber Controller settings were written by a newer version (v{install.installed_versio"
     'n()}) than this one (v{_VERSION}).\\n\\nContinuing may behave unexpectedly. Keep them, or ba'
     "ck them up and start fresh (your old config is moved aside, not deleted).'", APP_OWN),
    ('src/ui/qt/main_window.py', 'launch_qt',
     "f'Previous configuration backed up to:\\n{bk}\\n\\nStarting fresh with defaults.'", APP_OWN),
    ('src/ui/qt/main_window.py', 'launch_qt._first_run_dialogs',
     'safety.legal_disclaimer_text()', APP_OWN),
    ('src/ui/qt/main_window.py', 'launch_qt._first_run_dialogs',
     'f"Cyber Controller downloaded and verified the update, but couldn\'t replace the running app'
     ':\\n\\n{_failmsg}\\n\\nThis usually means the app is in a folder that needs administrator ri'
     'ghts (such as Program Files). Move Cyber Controller to a writable location (your user folder'
     ' or Desktop) and update again, or reinstall from the release page."', APP_OWN),
    # src/ui/qt/meshtastic_panel.py
    ('src/ui/qt/meshtastic_panel.py', 'MeshtasticPanel._build_ui',
     'f"<b style=\'color:{C.ACCENT};\'>&#9673; Meshtastic &mdash; LoRa mesh</b><br><span style=\'c'
     "olor:{C.TEXT_MUTED};font-size:9pt;'>Licensed ISM-band comms (e.g. US 915&nbsp;MHz). CC drive"
     "s the node's own StreamAPI &mdash; it reads nodes/channels and sends text; it authors no RF/"
     'interference frames.</span>"', APP_OWN),
    ('src/ui/qt/meshtastic_panel.py', 'MeshtasticPanel._refresh_status',
     "' · '.join(parts)", BOARD),
    ('src/ui/qt/meshtastic_panel.py', 'MeshtasticPanel._append_log',
     'f"<span style=\'color:{C.TEXT_DIM};\'>{arrow}</span> <span style=\'color:{color};font-weight'
     ':600;\'>{who}</span>: {safe}"', AIR),
    # src/ui/qt/network_tab.py
    ('src/ui/qt/network_tab.py', 'NetworkTab._run_device_cmd',
     'safety.lab_only_warning_text(cmd, danger)', APP_OWN),
    ('src/ui/qt/network_tab.py', 'NetworkTab._publish_action',
     "f'{action_name} {status} on {port}: {detail}'", BOARD),
    ('src/ui/qt/network_tab.py', 'NetworkTab._run_target_action',
     "safety.lab_only_warning_text(getattr(action, 'command_template', ''), danger)", APP_OWN),
    # src/ui/qt/nodes_tab.py
    ('src/ui/qt/nodes_tab.py', 'NodesTab._on_provision', 'str(exc)', ERROR),
    ('src/ui/qt/nodes_tab.py', 'NodesTab._on_rotate',
     "f'Rotate the key for node {node_id}? The old key stops working — the node must be re-flashed"
     ".'", APP_OWN),
    ('src/ui/qt/nodes_tab.py', 'NodesTab._on_rotate', 'str(exc)', ERROR),
    ('src/ui/qt/nodes_tab.py', 'NodesTab._on_deprovision',
     "f'Delete node {node_id} and its key from the vault?'", APP_OWN),
    ('src/ui/qt/nodes_tab.py', 'NodesTab._on_deprovision', 'str(exc)', ERROR),
    ('src/ui/qt/nodes_tab.py', 'NodesTab._on_attach', 'str(exc)', ERROR),
    ('src/ui/qt/nodes_tab.py', 'NodesTab._on_detach', 'str(exc)', ERROR),
    # src/ui/qt/operate_home.py
    ('src/ui/qt/operate_home.py', '_HomeSummary.set_summary',
     "f'{d} device' + ('' if d == 1 else 's')", APP_OWN),
    ('src/ui/qt/operate_home.py', '_HomeSummary.set_summary',
     "f'{t} target' + ('' if t == 1 else 's')", APP_OWN),
    ('src/ui/qt/operate_home.py', '_HomeSummary.set_summary',
     "f'{c} capture' + ('' if c == 1 else 's')", APP_OWN),
    ('src/ui/qt/operate_home.py', '_HomeSummary.set_summary',
     "f'{d} device' + ('' if d == 1 else 's') + ' connected'", APP_OWN),
    ('src/ui/qt/operate_home.py', '_HomeSummary.set_summary',
     "f'·  Last capture: {lc}' if lc else ''", APP_OWN),
    # src/ui/qt/operate_tab.py
    ('src/ui/qt/operate_tab.py', 'OperateTab._rebuild_grid', 'msg', APP_OWN),
    ('src/ui/qt/operate_tab.py', 'OperateTab._rebuild_grid', 'tip', APP_OWN),
    ('src/ui/qt/operate_tab.py', 'OperateTab._send',
     'f"[blocked: \'{cmd}\' needs the device ARMED (currently {state or \'unknown\'}) — Arm first]'
     '"', TYPED),
    ('src/ui/qt/operate_tab.py', 'OperateTab._send',
     'safety.lab_only_warning_text(cmd, danger)', APP_OWN),
    ('src/ui/qt/operate_tab.py', 'OperateTab._send', "f'[cancelled: {cmd}]'", TYPED),
    ('src/ui/qt/operate_tab.py', 'OperateTab._send', "f'[send error: {exc}]'", ERROR),
    ('src/ui/qt/operate_tab.py', 'OperateTab._send', "f'> {cmd}'", TYPED),
    ('src/ui/qt/operate_tab.py', 'OperateTab._refresh',
     "base + (arm_hint if arm_fw and (not tx_armed) else '')", APP_OWN),
    ('src/ui/qt/operate_tab.py', 'OperateTab._refresh',
     "(b.property('base_tip') or '') + suffix", APP_OWN),
    # src/ui/qt/page_layout.py
    ('src/ui/qt/page_layout.py', '_Destination._render', "f'{icon}\\n{self._label}'", APP_OWN),
    ('src/ui/qt/page_layout.py', '_Destination._render', "f'{self._label}{badge}'", APP_OWN),
    ('src/ui/qt/page_layout.py', '_Destination._render',
     "f'{icon}   {self._label}{badge}'", APP_OWN),
    ('src/ui/qt/page_layout.py', 'PageLayout._icon_button', 'tip', APP_OWN),
    ('src/ui/qt/page_layout.py', 'PageLayout.set_breadcrumb',
     'f"<b style=\'color:{C.TEXT_PRIMARY}\'>{verb}</b>" + (f\' ▸ {leaf}\' if leaf else \'\')',
     APP_OWN),
    ('src/ui/qt/page_layout.py', 'PageLayout._render_safe_lamp', "f'●  {label}'", APP_OWN),
    # src/ui/qt/page_layout_binder.py
    ('src/ui/qt/page_layout_binder.py', 'PageLayoutBinder._push_device_status',
     "f'{n} device' + ('' if n == 1 else 's') if n else ''", APP_OWN),
    # src/ui/qt/primer.py
    ('src/ui/qt/primer.py', 'note_bar', 'text', APP_OWN),
    ('src/ui/qt/primer.py', 'flash_badge', 'text', APP_OWN),
    ('src/ui/qt/primer.py', 'chip', 'text', APP_OWN),
    ('src/ui/qt/primer.py', 'footnote', 'text', APP_OWN),
    ('src/ui/qt/primer.py', 'stat_tile', 'str(number)', APP_OWN),
    ('src/ui/qt/primer.py', 'stat_tile', 'label.upper()', APP_OWN),
    # src/ui/qt/quick_actions_strip.py
    ('src/ui/qt/quick_actions_strip.py', 'QuickActionsStrip._make_tile', 'tip', APP_OWN),
    ('src/ui/qt/quick_actions_strip.py', 'QuickActionsStrip._make_stop',
     'f"Stop: {getattr(self._stop_ci, \'name\', \'\')}"', APP_OWN),
    ('src/ui/qt/quick_actions_strip.py', 'QuickActionsStrip.refresh_readiness',
     "base + ('' if ok else f'\\n{reason}')", APP_OWN),
    # src/ui/qt/settings_tab.py
    ('src/ui/qt/settings_tab.py', '_make_card', 'title', APP_OWN),
    ('src/ui/qt/settings_tab.py', 'SettingsTab._on_save',
     "f'Failed to save settings:\\n{exc}'", ERROR),
    ('src/ui/qt/settings_tab.py', 'SettingsTab._on_gate_setup',
     "f'Could not open access-gate setup:\\n{exc}'", ERROR),
    ('src/ui/qt/settings_tab.py', 'SettingsTab._refresh_gate_status',
     "'Status: ' + access_gate.state_line()", APP_OWN),
    ('src/ui/qt/settings_tab.py', 'SettingsTab._refresh_update_status',
     'format_update_status(__version__, upd)', REPLY),
    # src/ui/qt/software_tab.py
    ('src/ui/qt/software_tab.py', 'SoftwareTab._load_catalog',
     "f'Could not load OS catalog: {exc}'", ERROR),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_os_changed',
     "f'{e.description}  ({e.image_type.upper()}, verify: {e.verify_model})'", APP_OWN),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_os_changed',
     'f"Bundled version: {e.pinned.get(\'version\', \'?\')}. Click \'Check latest\' to resolve the'
     ' current release."', APP_OWN),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_drives_scanned',
     "f'Drive scan failed: {error}'", ERROR),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._browse_local',
     "f'Local image: {os.path.basename(path)}'", FILE),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_resolved', 'log_text', REPLY),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_resolved',
     "f'{resolved.version}  (source: {resolved.source}, verify: {resolved.verify_model})'",
     APP_OWN),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_flash',
     "f'This will ERASE EVERYTHING on:\\n\\n    {name}\\n\\nand write {e.name} {self._resolved.ver"
     "sion}.\\n\\nContinue?'", APP_OWN),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_flash',
     "f'Flashing {e.name} {self._resolved.version} -> {device} …'", BOARD),
    ('src/ui/qt/software_tab.py', 'SoftwareTab._on_progress', 'msg', TOOL),
    # src/ui/qt/suicide_dialog.py
    ('src/ui/qt/suicide_dialog.py', 'SuicideSetupDialog._on_provision',
     "f'The setup runtime became unavailable before password collection:\\n\\n{runtime_reason}'",
     APP_OWN),
    ('src/ui/qt/suicide_dialog.py', 'SuicideSetupDialog._on_provision', 'str(exc)', ERROR),
    ('src/ui/qt/suicide_dialog.py', 'SuicideSetupDialog._on_provision', 'msg', APP_OWN),
    # src/ui/qt/tail_detect_tab.py
    ('src/ui/qt/tail_detect_tab.py', 'TailDetectTab.refresh',
     '\'No devices flagged.\' if n == 0 else f"{n} device{(\'\' if n == 1 else \'s\')} keep reappe'
     'aring"', APP_OWN),
    # src/ui/qt/targets_tab.py
    ('src/ui/qt/targets_tab.py', 'TargetsTab._build_ui',
     'f"Live view: show only targets seen in the last {int(_LIVE_VIEW_WINDOW_S)}s — i.e. what\'s c'
     'urrently in range.\\nOff (default): show everything discovered this session. The shared pool'
     ' always keeps every target; this only filters what THIS table displays."', APP_OWN),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._build_ui', '_tip', APP_OWN),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._build_ui', 'self._HINT_NEVER_SCANNED', APP_OWN),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._refresh',
     'f"{len(targets)} target{(\'s\' if len(targets) != 1 else \'\')}"', APP_OWN),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._refresh',
     'self._HINT_AFTER_CLEAR if self._cleared_empty else self._HINT_NEVER_SCANNED', APP_OWN),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._on_export_csv',
     "f'Could not write CSV:\\n{exc}'", ERROR),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._on_export_csv',
     'f"Exported {n} target{(\'s\' if n != 1 else \'\')} to:\\n{path}"', TYPED),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._notify', 'msg', APP_OWN),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._execute_action',
     "safety.lab_only_warning_text(getattr(action, 'command_template', ''), _danger)", APP_OWN),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._execute_action',
     'f"Action \'{action_name}\' {status} on {port}: {detail}"', BOARD),
    ('src/ui/qt/targets_tab.py', 'TargetsTab._execute_action', "f'Action failed: {exc}'", ERROR),
    # src/ui/qt/update_dialog.py
    ('src/ui/qt/update_dialog.py', 'UpdateAvailableDialog.__init__',
     "f'<b>{latest_tag} is available</b>'", REPLY),
    ('src/ui/qt/update_dialog.py', 'UpdateAvailableDialog.__init__', 'more + prompt', APP_OWN),
    # src/ui/qt/wardrive_multi_tab.py
    ('src/ui/qt/wardrive_multi_tab.py', 'WardriveMultiTab._apply_snapshot',
     'f"Fix: {snap.get(\'fix\', \'No Fix\')}    Total APs: {snap.get(\'total_aps\', 0)}"', BOARD),
    ('src/ui/qt/wardrive_multi_tab.py', 'WardriveMultiTab._apply_snapshot',
     "'⚠ Failed to open — ' + '    '.join((f'{port}: {msg}' for port, msg in errors))", ERROR),
    ('src/ui/qt/wardrive_multi_tab.py', 'WardriveMultiTab._on_start',
     "f'Cannot open {out}: {exc}'", ERROR),
    # src/ui/qt/wardrive_tab.py
    ('src/ui/qt/wardrive_tab.py', 'WardriveTab._on_status',
     "f'GPS: {fix_text}    APs logged: {ap_count}'", BOARD),
    # src/ui/qt/wifi_analyzer_tab.py
    ('src/ui/qt/wifi_analyzer_tab.py', 'WifiAnalyzerTab._refresh',
     'f"{prefix}{s[\'fresh\']} present · {s[\'total\']} seen · {s[\'open\']} open · {s[\'handshake'
     's\']} handshakes · {s[\'clients\']} clients · top {strongest}"', APP_OWN),
    ('src/ui/qt/wifi_analyzer_tab.py', 'WifiAnalyzerTab._fill_table', '_ENC_TIPS[_grade]', APP_OWN),
]
