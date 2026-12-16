"""Share node provisioning and DeviceManager operations across frontends. A locked access gate
raises VaultLockedError. Never return or log key bytes. Rows contain only node_id, label,
role, tx_epoch, rx_epoch, port, connected, attached and status verification for live links.

Attach reserves a crash-safe epoch through node_provision and registers the caller's
gateway-backed NodeLink as a managed serial device. Detach persists the replay head before
teardown. Masks are user-defined identity labels. DEFAULT_MASKS only suggests names.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from src.core import node_provision
from src.core.device_manager import Origin, SendRefused
from src.core.node_enrollment import EnrollmentAdapter
from src.core.node_link import NodeLink
from src.models.device import BoardType, Device

log = logging.getLogger(__name__)

# Labels are optional and contain no secrets.
DEFAULT_MASKS: tuple[str, ...] = ("pager", "scanner", "relay", "sensor", "beacon")

# Why wireless nodes cannot be used yet, one clause for each cause. A cause that is gone is taken
# out of REASONS and nothing else changes; with none left the sentence says the nodes were not
# tried.
NO_KEY_WRITE = "the app cannot put a key into a node"
KEYS_DIFFER = "the node firmware in firmware/node does not use the keys the app uses"
REASONS: tuple[str, ...] = (NO_KEY_WRITE, KEYS_DIFFER)

__all__ = ["NodesController", "AlreadyAttachedError", "DEFAULT_MASKS", "NO_KEY_WRITE",
           "KEYS_DIFFER", "REASONS"]


def _why() -> str:
    if not REASONS:
        return "Wireless nodes have not been tried on a board yet."
    causes = ", and ".join(REASONS)
    sentence = causes[0].upper() + causes[1:]
    if KEYS_DIFFER in REASONS:
        sentence += ", so no message gets through"
    return f"Wireless nodes cannot be used yet. {sentence}."


class AlreadyAttachedError(Exception):
    """Refusing to attach a node that already has a live link (detach it first)."""


class NodesController:
    """View-model/orchestration over provisioned wireless nodes. Construct with the app's
    :class:`DeviceManager`; ``vault_getter`` defaults to the gate-keyed vault and is injectable for tests."""

    # Checkpoint the replay window in batches to limit vault writes on the receive thread and
    # bound replay after a crash.
    _RX_PERSIST_EVERY = 8

    def __init__(
        self,
        device_manager: Any,
        *,
        vault_getter: Optional[Callable[[], Any]] = None,
        enrollment: EnrollmentAdapter | None = None,
        owner: str = "nodes",
    ) -> None:
        self._dm = device_manager
        self._owner = owner
        self._vault_getter = vault_getter or node_provision.current_vault
        self._enrollment = enrollment
        self._links: dict[int, NodeLink] = {}
        # Only track gateway owners that registered successfully. Untagged gateways belong to
        # their original holders.
        self._gateway_owned: dict[int, str] = {}
        self._lock = threading.RLock()   # guards the attach/detach check-and-set on _links

    def is_unlocked(self) -> bool:
        """True if the access gate is unlocked (node ops are possible). Never raises."""
        try:
            self._vault_getter()
            return True
        except node_provision.VaultLockedError:
            return False

    def _vault(self) -> Any:
        """The unlocked vault, or raise ``VaultLockedError`` (fail closed)."""
        return self._vault_getter()

    def readiness(self) -> dict:
        """Whether wireless nodes can be used, and the sentence that says why not. Reads no vault,
        so it answers the same locked or unlocked. Only the owner lifts ``usable``."""
        return {"usable": False, "why": _why()}

    def list_rows(self) -> list[dict]:
        """Key-free rows for the table: provisioning summary + live connected/attached state."""
        rows = node_provision.list_nodes(self._vault())
        for r in rows:
            # An attached node can have a custom port name.
            link = self._links.get(r["node_id"])
            port = link.port if link is not None else f"node:{r['node_id']}"
            r["port"] = port
            r["attached"] = link is not None
            if link is None:
                r["connected"] = bool(getattr(self._dm.get_device(port), "connected", False))
            else:
                r["connected"] = link.is_connected and self._dm.get_connection(port) is link
                gateway = self._dm.get_connection(link.gateway_port)
                r["verified"] = r["connected"] and link.uses_gateway(gateway) and link.verified
        return rows

    def masks(self) -> list[str]:
        """Suggested identity labels for the UI (the catalogue is owner-defined)."""
        return list(DEFAULT_MASKS)

    def provision(self, node_id: int, *, role: str = "host", label: str = "") -> dict:
        return node_provision.provision_node(self._vault(), node_id, role=role, label=label)

    def pair(self, node_id: int, *, label: str = "", rotate: bool = False) -> dict:
        """Only a locally supplied adapter can authenticate the enrollment endpoint."""
        with self._lock:
            self._vault()
            if self._enrollment is None:
                raise ValueError("Pairing requires a compatible local enrollment adapter.")
            summary = node_provision.enroll_node(
                node_id, self._enrollment, label=label, rotate=rotate,
            )
            if rotate:
                self.detach(node_id)
            return summary

    def request_status(
        self, node_id: int, *, busy: Callable[[str], bool] | None = None,
        on_write: Callable[[str, Exception | None], None] | None = None,
    ) -> None:
        """Send one fixed request. The reply arrives through the gateway's line callback."""
        with self._lock:
            if not node_provision._table(self._vault()).get(str(node_id), {}).get("enrolled"):
                raise ValueError("Pair this node before requesting status.")
            link = self._links.get(node_id)
            if link is None:
                raise ValueError("Attach the node to a connected gateway first.")
            if not link.uses_gateway(self._dm.get_connection(link.gateway_port)):
                link.forget_authentication()
                raise ValueError("The gateway changed. Detach the node and attach it again.")
            if busy and busy(link.gateway_port):
                raise SendRefused("The gateway is busy.")
            request = link.begin_status()
            try:
                self._dm.send_bytes(link.port, link, request, origin=Origin.PERSON)
            except Exception as failure:
                link.forget_authentication()
                if on_write:
                    on_write(link.port, failure)
                raise
            if on_write:
                on_write(link.port, None)

    def rotate(self, node_id: int) -> dict:
        return node_provision.rotate_key(self._vault(), node_id)

    def deprovision(self, node_id: int) -> bool:
        with self._lock:
            vault = self._vault()
            self.detach(node_id)
            return node_provision.deprovision_node(vault, node_id)

    def attach(self, node_id: int, gateway: Any, *, label: Optional[str] = None, **link_kw: Any) -> NodeLink:
        """Open a crash-safe NodeLink for *node_id* over *gateway* and register it as a managed device.

        Reserves an epoch (via ``node_provision.open_node_link``) so a restart can't reuse a nonce. Raises
        :class:`AlreadyAttachedError` if the node already has a live link.
        """
        # A custom port can hide a NodeLink behind an ordinary name. Never allow one node to
        # serve as another's gateway.
        if isinstance(gateway, NodeLink):
            raise ValueError("a NodeLink cannot be a gateway for another node (no self-attach loop)")
        with self._lock:
            if node_id in self._links:
                raise AlreadyAttachedError(f"node {node_id} is already attached; detach first")
            vault = self._vault()
            if label is None:
                rec = next((r for r in node_provision.list_nodes(vault) if r["node_id"] == node_id), None)
                label = (rec or {}).get("label") or f"node {node_id}"
            link = node_provision.open_node_link(
                vault, node_id, gateway, sibling=self._links.get, **link_kw,
            )
            device = Device(
                port=link.port,
                name=label,
                firmware="node",
                board_type=BoardType.UNKNOWN,
                connected=bool(link.is_connected),
            )
            self._dm.attach_connection(device, link, owner=self._owner)
            self._links[node_id] = link
            # Register the physical port as well as the node's synthetic port so a direct
            # owner disconnecting cannot close the dongle under this node. Only release a
            # borrow that actually registered.
            self._gateway_owned.pop(node_id, None)
            gw_port = link.gateway_port
            if gw_port and gw_port != link.port and \
                    self._dm.add_connection_owner(gw_port, self._gateway_owner_tag(node_id)):
                self._gateway_owned[node_id] = gw_port
            # Waiting until detach would allow replay of the entire session after a crash.
            link.on_rx_advance(self._make_rx_persister(node_id, link))
        log.info("attached node %s as %s", node_id, link.port)
        return link

    @staticmethod
    def _gateway_owner_tag(node_id: int) -> str:
        """The owner tag a node uses when borrowing its gateway's refcount (distinct from any panel owner
        like 'devices_tab', so releasing one never drops the other)."""
        return f"node:{node_id}"

    def _make_rx_persister(self, node_id: int, link: NodeLink) -> Callable[[], None]:
        """Build the throttled on_rx_advance callback for a link: persist the replay head every
        _RX_PERSIST_EVERY accepted frames. Runs on the RX thread, so it stays cheap and never raises."""
        state = {"n": 0}

        def _persist() -> None:
            state["n"] += 1
            if state["n"] % self._RX_PERSIST_EVERY:
                return
            try:
                node_provision.persist_rx_state(self._vault(), node_id, link)
            except node_provision.VaultLockedError:
                pass  # locked mid-session; a later accepted frame (or detach) retries
            except Exception:  # noqa: BLE001 — never let persistence break the RX path
                log.debug("periodic replay-head persist failed for node %s", node_id, exc_info=True)

        return _persist

    def available_gateways(self) -> list[dict]:
        """Return only port and name for connected devices with live links. Exclude node links
        to prevent self-attachment. Several nodes can share one gateway.
        """
        out: list[dict] = []
        for dev in self._dm.list_devices():
            port = getattr(dev, "port", "")
            if not getattr(dev, "connected", False):
                continue
            conn = self._dm.get_connection(port)
            if conn is None:
                continue
            if isinstance(conn, NodeLink) or port.startswith("node:"):
                continue
            out.append({"port": port, "name": getattr(dev, "name", "") or port})
        return out

    def attach_via_port(self, node_id: int, gateway_port: str, **link_kw: Any) -> NodeLink:
        """Attach *node_id* over the live connection at *gateway_port* (looked up in DeviceManager).

        Guards against using a node link as a gateway (no self-attach loop) and against a dead port before
        delegating to :meth:`attach` (which gate-checks and reserves the epoch)."""
        if gateway_port.startswith("node:"):
            raise ValueError("a node link cannot be used as a gateway")
        conn = self._dm.get_connection(gateway_port)
        if conn is None or not conn.is_connected:
            raise ValueError(f"no live connection on {gateway_port!r}")
        # attach() has the authoritative identity guard; this catches a custom-port node link early too.
        return self.attach(node_id, conn, **link_kw)

    def detach(self, node_id: int) -> bool:
        """Persist the replay head, close the link and unregister the device. Continue teardown
        through persistence or close failures so stale links cannot keep decoding frames or
        leave phantom devices in routing.
        """
        with self._lock:
            link = self._links.pop(node_id, None)
            if link is None:
                return False
            # Keep the lock after removing the node from _links. Otherwise attach could
            # register a replacement while teardown is still closing its port and removing its
            # device.
            link.on_rx_advance(None)
            # Only the last registered owner can close the dongle.
            gw_port = self._gateway_owned.pop(node_id, None)
            if gw_port:
                try:
                    self._dm.close_connection(gw_port, owner=self._gateway_owner_tag(node_id))
                except Exception:  # noqa: BLE001 — teardown must always continue
                    log.debug("could not release gateway for node %s", node_id, exc_info=True)
            # Stop the receiver before reading rx_epoch and rx_highest separately. An epoch
            # change between reads would save an inconsistent replay window and could let old
            # frames through after restart. Still try to save if close fails.
            try:
                link.close()
            except Exception:
                log.warning("error closing link for node %s; unregistering anyway", node_id)
            # A failed checkpoint must not prevent teardown.
            try:
                node_provision.persist_rx_state(self._vault(), node_id, link)
            except node_provision.VaultLockedError:
                log.warning("gate locked; replay head for node %s not persisted", node_id)
            except Exception:  # e.g. the node was deprovisioned by another process mid-session
                log.warning("could not persist replay head for node %s", node_id)
            self._dm.remove_device(link.port)
            log.info("detached node %s", node_id)
            return True

    def attached_ids(self) -> list[int]:
        return sorted(self._links)
