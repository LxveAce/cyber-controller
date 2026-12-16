from __future__ import annotations

import argparse
import asyncio
import json
import sys

from src.core import safety
from src.core.recon.model import scan_to_json

from . import Options, parse_ports, parse_scope, preview, scan


async def main() -> int:
    parser = argparse.ArgumentParser(description="Native active network inventory scan")
    parser.add_argument("targets", help="Hostnames, addresses, CIDR blocks or IPv4 ranges")
    parser.add_argument("--exclude", default="")
    parser.add_argument("--ports", default="top:10")
    parser.add_argument("--udp", default="")
    parser.add_argument("--profile", choices=("polite", "normal", "fast"), default="polite")
    parser.add_argument("--started-by", required=True)
    parser.add_argument("--no-discovery", action="store_true")
    parser.add_argument("--no-services", action="store_true")
    parser.add_argument("--first-address", action="store_true")
    args = parser.parse_args()
    scope = await parse_scope(args.targets, args.exclude, resolve_all=not args.first_address)
    options = Options(
        parse_ports(args.ports),
        parse_ports(args.udp, "udp") if args.udp else (),
        args.profile,
        not args.no_discovery,
        not args.no_services,
        resolve_all=not args.first_address,
    )
    print(preview(scope, options, args.started_by), flush=True)
    approved = False
    if scope.needs_consent and safety.confirmation_required(safety.LAB_ONLY, None):
        answer = input("Confirm you are authorized to test every listed network [yes/no]: ")
        approved = answer.strip().lower() == "yes"
        if not approved:
            print("Scan cancelled.", file=sys.stderr)
            return 2
    result = await scan(
        scope,
        options,
        started_by=args.started_by,
        authorized=approved,
    )
    print(json.dumps(scan_to_json(result), indent=2))
    return 0 if result.state == "done" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
