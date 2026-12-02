"""Break one relay gate rule at a time and run the reader-loop acceptance tests.

Run from the unit tree with its isolated test environment::

    py -3.12 mutations/e3mg_mutate.py --check
    MUT_CAUGHT_BY=1 py -3.12 mutations/e3mg_mutate.py --out <scratch>/mutations.txt

The runner restores each source file after its test and never mutates a test file.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
import e1a_mutate as base  # noqa: E402

base.TREE = ROOT
base.KEPT = Path(os.environ["CC_ISO_HOME"]) / "mutation-kept"
base.MAY_BE_UNDER_TESTS = set()
base.SUITES = {"gate": ["tests/test_gate_on_relay_port.py"]}
base.MUTATIONS = []

WATCH = "src/core/deadman_auth.py"
MANAGER = "src/core/device_manager.py"
FRAMES = "src/protocols/lxvenode.py"
WEB = "src/ui/web/app.py"
STOP = "src/core/broadcast.py"


def change(name: str, file: str, old: str, new: str) -> None:
    base.MUTATIONS.append((name, "gate", file, old, new))


change("a port known as a node at open is treated as plain", MANAGER,
       'relay=resolve_protocol_name(fw) == "lxvenode",', "relay=False,")
change("naming a live port as a node does not latch the guard", MANAGER,
       'if wire is not None and resolve_protocol_name(firmware) == "lxvenode":',
       "if wire is not None and False:")
change("replacing a live record with a node does not latch the guard", MANAGER,
       "if wire is not None and self._relay_on_port(device.port):",
       "if wire is not None and False:")
change("the reader does not look up the current port record", MANAGER,
       "relay_now=lambda: self._relay_on_port(port))",
       "relay_now=lambda: False)")
change("the current port record is ignored", MANAGER,
       "device = self._devices.get(port)\n        return device is not None",
       "device = None\n        return device is not None")
change("a plain port is treated as a node", MANAGER,
       'return device is not None and resolve_protocol_name(device.firmware) == "lxvenode"',
       "return device is not None")
change("the watch does not cut a relayed frame", WATCH,
       "records = LxveNodeProtocol().frames(line, payloads=True)", "records = [line]")
change("the watch sees the rx wrapper instead of its text", WATCH,
       "records = LxveNodeProtocol().frames(line, payloads=True)",
       "records = LxveNodeProtocol().frames(line)")
change("the shared cut wraps the gate's text again", FRAMES,
       'part if payloads else f"LXNODE/{m.group(1)} rx payload={part.encode().hex()}"',
       'f"LXNODE/{m.group(1)} rx payload={part.encode().hex()}"')
change("a relay gate lifts on a forged unlocked line", WATCH,
       "elif self.gated and self.relay:", "elif self.gated and False:")
change("a printed answer on a node is called unlocked", WATCH,
       "self.notice = line.strip()\n            answer = NOT_SURE",
       "self.notice = line.strip()\n            answer = UNLOCKED")
change("a printed answer on a node is not shown", WATCH,
       "self.notice = line.strip()\n            answer = NOT_SURE",
       'self.notice = ""\n            answer = NOT_SURE')
change("the watch calls a node gate sure", WATCH,
       "return not self.doubt and not self.relay", "return not self.doubt")
change("a command held at a node gate gets ordinary gate words", MANAGER,
       "if relay:\n            words = (RELAY_ERASE if erase_asked else RELAY_GATE).format(port=port)",
       "if False:\n            words = (RELAY_ERASE if erase_asked else RELAY_GATE).format(port=port)")
change("an erase question on a node gets ordinary refusal words", MANAGER,
       "if relay:\n        return SendRefused(RELAY_ERASE.format(port=port)",
       "if False:\n        return SendRefused(RELAY_ERASE.format(port=port)")
change("a gate refusal does not pass the relay state", MANAGER,
       "relay=wire.watch.relay)\n        if (wire is not None",
       "relay=False)\n        if (wire is not None")
change("the web body calls a node gate certain", WEB,
       'if gate.relay:\n            body["relay"] = True',
       'if False:\n            body["relay"] = True')
change("the web body gives no reason for a node gate", WEB,
       'if gate.relay else\n                        str(PortGated',
       'if False else\n                        str(PortGated')
change("STOP ALL does not name a held relay gate", STOP,
       "if gate is not None and gate.relay and verb is BroadcastVerb.STOP_ALL:", "if False:")
change("STOP ALL does not say the far board may still transmit", MANAGER,
       'It may still be transmitting. Use the ',
       'Use the ')
change("the node gate words omit reconnecting the node", MANAGER,
       '"again to clear this guard.")', '"again.")')
change("the erase question on a node is called certain", MANAGER,
       '"that line on an LxveNode\'s port, so the app cannot be sure the board behind it asked. "',
       '"that line on an LxveNode\'s port. The board behind it asked. "')


if __name__ == "__main__":
    raise SystemExit(base.main())
