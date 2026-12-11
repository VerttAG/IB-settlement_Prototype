"""Ride simulator: writes one ride from the dataset to Co2Registry every interval.

Stands in for the mobility app: each tick a ride "completes" and its CO2 is written on chain,
signed by the reporter key of the operator that ran it.

    python -m simulator                 # every 60 s until the dataset is used up
    python -m simulator --interval 5    # faster, for demos
    python -m simulator --dry-run       # print the ride stream, send nothing

Configuration comes from environment variables or a `.env` file in the project root
(see .env.example). Rides already on chain are skipped, so a restarted simulator resumes
where it stopped.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
from pathlib import Path

from model import Operator

from .rides import RideToRecord, load_rides

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data" / "26 booking exports for InnoBooster.json"

log = logging.getLogger("simulator")


def load_dotenv(path: Path) -> None:
    """Minimal .env reader: KEY=VALUE lines; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"Missing environment variable {name} (see .env.example)")
    return value


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m simulator", description=__doc__.split("\n\n")[0])
    p.add_argument("--interval", type=float, default=float(os.environ.get("INTERVAL_SECONDS", 60)),
                   help="seconds between rides (default 60, or INTERVAL_SECONDS)")
    p.add_argument("--data", type=Path, default=Path(os.environ.get("DATA_FILE", DEFAULT_DATA)),
                   help="booking export JSON")
    p.add_argument("--limit", type=int, help="stop after sending this many rides")
    p.add_argument("--dry-run", action="store_true", help="list the rides that would be sent and exit")
    return p.parse_args()


def run(rides: list[RideToRecord], interval: float, limit: int | None, stop: threading.Event) -> int:
    from .chain import Co2RegistryClient  # web3 only needed when actually sending

    client = Co2RegistryClient(
        rpc_url=require_env("RPC_URL"),
        registry=require_env("REGISTRY_ADDRESS"),
        reporter_keys={
            Operator.VERTT: require_env("VERTT_REPORTER_KEY"),
            Operator.SBB: require_env("SBB_REPORTER_KEY"),
        },
    )
    log.info("Connected to chain %s, registry %s", client.w3.eth.chain_id, client.contract.address)
    for op in Operator:
        log.info("  %s reporter %s", op.value, client.reporter_address(op))

    pending = [r for r in rides if not client.is_recorded(r)]
    log.info("%d rides in dataset, %d already on chain, %d to send every %gs",
             len(rides), len(rides) - len(pending), len(pending), interval)

    sent = 0
    for i, ride in enumerate(pending):
        if limit is not None and sent >= limit:
            break
        if i > 0 and stop.wait(interval):
            break
        try:
            result = client.record_ride(ride)
        except Exception as exc:  # keep the simulator alive; the ride is retried on the next run
            log.error("FAILED %s: %s", ride.label, exc)
            continue
        sent += 1
        log.info("[%d/%d] %s -> tx %s (block %d, gas %d)",
                 i + 1, len(pending), ride.label, result.tx_hash, result.block, result.gas_used)
    else:
        log.info("Dataset finished.")
    log.info("Sent %d rides.", sent)
    return sent


def main() -> None:
    load_dotenv(ROOT / ".env")
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")

    rides = load_rides(args.data)
    if args.dry_run:
        for i, ride in enumerate(rides, 1):
            print(f"{i:3d}  {ride.label}  booked_at={ride.booked_at}")
        return

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: (log.info("Stopping..."), stop.set()))
    run(rides, args.interval, args.limit, stop)


if __name__ == "__main__":
    main()
