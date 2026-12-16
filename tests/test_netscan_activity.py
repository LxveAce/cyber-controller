import asyncio

from src.core.netscan import Options, engine, parse_scope, scan


def test_scan_writes_one_app_activity_record(monkeypatch):
    recorded = []
    monkeypatch.setattr(engine, "note", lambda action, details: recorded.append((action, details)))

    async def check():
        scope = await parse_scope("127.0.0.1")
        result = await scan(scope, Options(ports=(), discover=False, icmp=False),
                            started_by="tester")
        assert result.state == "done"

    asyncio.run(check())
    assert len(recorded) == 1
    action, details = recorded[0]
    assert action == "recon_netscan_complete"
    assert details["started_by"] == "tester"
    assert details["scope"]["addresses"] == ("127.0.0.1",)
    assert details["options"]["ports"] == ()
    assert details["hosts"] == 1
    assert details["ports"] == 0
    assert details["started_at"] and details["finished_at"]
