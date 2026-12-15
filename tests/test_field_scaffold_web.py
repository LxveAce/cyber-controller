from pathlib import Path

from src.config import settings

WEB = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
HTML = (WEB / "templates" / "reform.html").read_text(encoding="utf-8")


def test_field_assets_load_before_navigation():
    scripts = (
        "drive_panel drive_report_panel field_status geo_map hostradio_panel scanners_panel "
        "qm_import_panel qm_link_panel sdr_panel listen_panel aircraft_panel lora_panel "
        "alerts_panel alerts_banner finder_panel uploads_panel"
    )
    before_nav = HTML[:HTML.index("filename='reform.js'")]
    script = """<script nonce="{{ csp_nonce }}" src="{{ url_for('static', filename='%s.js') }}">"""
    for name in scripts.split():
        assert (WEB / "static" / f"{name}.js").is_file()
        assert script % name in before_nav
    for name in "field drive geo_map scanners sdr aircraft lora alerts uploads".split():
        assert (WEB / "static" / f"{name}.css").is_file()
        assert f"filename='{name}.css'" in before_nav


def test_field_mounts_are_in_their_subpanels():
    assert 'id="field-status-root"' in HTML.split("</header>")[0]
    assert 'id="field-banner-root" aria-live="polite"' in HTML
    panels = {
        "drive": {"session": "drive-session", "sources": "drive-sources hostradio",
                  "files": "drive-files qm-import qm-link", "report": "drive-report", "share": "uploads"},
        "scanners": {tab: f"scanners-{tab}" for tab in ("boards", "plan", "hub", "firmware")},
        "radio": {"receivers": "sdr-receivers", "decoders": "sdr-decoders", "spectrum": "sdr-spectrum",
                  "listen": "listen", "aircraft": "aircraft"},
        "lora": {tab: f"lora-{tab}" for tab in ("radio", "nodes", "chat", "packets", "operators")},
        "alerts": {"feed": "alerts-feed", "recon": "alerts-recon", "prefs": "alerts-prefs", "finder": "finder"},
        "map": {"layers": "geo-map"},
    }
    for view, tabs in panels.items():
        section = HTML.split(f'id="view-{view}"')[1].split("</section>")[0]
        for tab, names in tabs.items():
            panel = section.split(f'id="subpanel-{view}-{tab}"')[1].split('id="subpanel-')[0]
            for name in names.split():
                assert f'id="{name}-root"' in panel
    share = HTML.split('id="subpanel-drive-share"')[1].split("</section>")[0]
    assert share.index('id="wd-upload-path"') < share.index('id="wd-upload-go"') < share.index('id="uploads-root"')


def test_field_defaults_are_independent_for_new_and_partial_settings():
    for current in (settings._defaults_copy(), settings._deep_merge(settings.DEFAULTS, {"sdr": {"gain": 1}})):
        current["drive"]["ignore"].append("example")
        current["sdr"]["receivers"]["example"] = {}
        assert settings.DEFAULTS["drive"]["ignore"] == []
        assert settings.DEFAULTS["sdr"]["receivers"] == {}
        assert current["uploads"]["auto_upload"] is False
        assert current["lora"]["sending"] is False
