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
       'return re.findall(r"[^\\r\\n]+(?:[\\r\\n]+|$)", text)',
       'return [f"LXNODE/{m.group(1)} rx payload={text.encode().hex()}"]')
change("a printed prompt ends a node erase question", WATCH,
       "self.erase_asked = kind == ERASE_ASKED or (self.relay and self.erase_asked)",
       "self.erase_asked = kind == ERASE_ASKED")
change("a node frame does not name its port to the watch", WATCH,
       "(_NODE_FRAME.match(line) is not None)", "False")
change("a lowercase node-like line lifts a plain guard", WATCH,
       "not _NODE_LIKE.match(line)", "not _NODE_FRAME.match(line)")
change("a node unlock takes its form from a printed alias", WATCH,
       'line = f"unlock {password}" if self.relay else unlock_line(password, self._said)',
       'line = unlock_line(password, self._said)')
change("a node gate is not restored after an unasked close", MANAGER,
       "watch.restore_relay_gate(held[1])", "pass")
change("a node guard is forgotten when its port goes away", MANAGER,
       "memory = wire.watch.remember_relay_gate() if wire is not None else None",
       "memory = None")
change("a node without a USB serial loses its guard on return", MANAGER,
       "or not previous.serial_number or not device.serial_number):",
       "or False):")
change("the person's disconnect does not clear the guard", MANAGER,
       "if clear_gate:\n                self._held_relay_gates.pop(port, None)",
       "if False:\n                self._held_relay_gates.pop(port, None)")
change("a long printed count raises from int conversion", WATCH,
       r"attempts?\s*left[:\s]*(\d{1,20})(?!\d)",
       r"attempts?\s*left[:\s]*(\d+)")
change("an ungated node is called certainly open", MANAGER,
       "The app cannot tell whether the board behind {port} is waiting",
       "The board behind {port} is not waiting")
change("a gated node broadcast is called certainly waiting", WEB,
       "printed a Dead Man's Switch gate line. A nearby device",
       "is waiting at its Dead Man's Switch prompt. A nearby device")
change("a held node stop omits its possible transmission", MANAGER,
       "The far board may still be transmitting. Use the board ",
       "The far board has stopped transmitting. Use the board ")
change("a split rx prompt loses its first part", WATCH,
       "self._rx_tail = record", 'self._rx_tail = ""')
change("an rx tail has no room for a short split prompt", WATCH,
       "len(record) <= 256", "len(record) < 0")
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
       '"again to clear this guard; an automatic link drop does not clear it. "',
       '"again; an automatic link drop does not clear it. "')
change("the erase question on a node is called certain", MANAGER,
       '"that line on an LxveNode\'s port, so the app cannot be sure the board behind it asked. "',
       '"that line on an LxveNode\'s port. The board behind it asked. "')


if __name__ == "__main__":
    raise SystemExit(base.main())
