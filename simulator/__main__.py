"""Booking simulator: replays one booking from the dataset on chain every interval.

Stands in for the intermodal booking app. Each tick one booking happens:
  1. its B2B settlement events (transfer, commission, and reversals if it was cancelled)
     go to SettlementRegistry, signed by the operator that sold the booking;
  2. the CO2 of its rides goes to Co2Registry, signed by the operator that ran each ride
     (paid bookings only, as stand-in for 'completed').
After each tick, every netting period that has ended is settled: the operator that owes the
net amount approves it and pays it in the stablecoin through the contract. When the dataset is
finished, the simulator waits for the last period to end and settles it too.

    python -m simulator                 # one booking every 60 s
    python -m simulator --interval 5    # faster, for demos
    python -m simulator --dry-run       # print the timeline, send nothing

Configuration comes from environment variables or a `.env` file in the project root
(see .env.example). Without SETTLEMENT_ADDRESS only CO2 is written. Anything already on
chain is skipped, so a restarted simulator resumes where it stopped.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from decimal import Decimal
from pathlib import Path

from model import Operator

from .timeline import BookingStep, load_steps

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data" / "26 booking exports for InnoBooster.json"
# Wait this long after a period's end before settling, so block time has passed it too.
SETTLE_MARGIN_SECONDS = 15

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
                   help="seconds between bookings (default 60, or INTERVAL_SECONDS)")
    p.add_argument("--data", type=Path, default=Path(os.environ.get("DATA_FILE", DEFAULT_DATA)),
                   help="booking export JSON")
    p.add_argument("--limit", type=int, help="stop after this many bookings")
    p.add_argument("--dry-run", action="store_true", help="list the timeline and exit")
    return p.parse_args()


def chf(rappen: int) -> str:
    return f"CHF {Decimal(rappen) / 100:.2f}"


class Settler:
    """Settles every ended period with events, oldest first."""

    def __init__(self, client):
        self.client = client
        self.genesis = client.contract.functions.genesis().call()
        self.length = client.contract.functions.periodLength().call()
        self.next_period = 0  # all periods before this are settled or empty

    def now(self) -> int:
        return max(int(time.time()), self.client.chain_time())

    def period_at(self, ts: int) -> int:
        return (ts - self.genesis) // self.length

    def end_of(self, period: int) -> int:
        return self.genesis + (period + 1) * self.length

    def settle_due(self) -> None:
        due_before = self.period_at(self.now() - SETTLE_MARGIN_SECONDS)
        while self.next_period < due_before:
            p = self.client.period(self.next_period)
            if p.event_count and not p.settled:
                try:
                    approve, tx = self.client.settle(p)
                except Exception as exc:  # retried after the next tick
                    log.error("FAILED settling period %d: %s", p.number, exc)
                    return
                if p.net_rappen:
                    payee = Operator.SBB if p.debtor is Operator.VERTT else Operator.VERTT
                    log.info("SETTLED period %d: %s pays %s %s net (gross %s, %d events) -> tx %s",
                             p.number, p.debtor.value, payee.value, chf(abs(p.net_rappen)),
                             chf(p.gross_rappen), p.event_count, tx.tx_hash)
                else:
                    log.info("SETTLED period %d: net 0, nothing to pay (gross %s) -> tx %s",
                             p.number, chf(p.gross_rappen), tx.tx_hash)
            self.next_period += 1

    def finish(self, stop: threading.Event) -> None:
        """Wait until the current period has ended, then settle what is left."""
        last = self.period_at(self.now())
        wait = self.end_of(last) + SETTLE_MARGIN_SECONDS - int(time.time())
        if wait > 0:
            log.info("Waiting %ds for period %d to end before the final settlement...", wait, last)
            if stop.wait(wait + 1):
                return
        self.settle_due()
        for op in Operator:
            log.info("  %s balance: %s", op.value,
                     f"{Decimal(self.client.token_balance(op)) / 10 ** self.client.token_decimals:.2f} USDC")


def run(steps: list[BookingStep], interval: float, limit: int | None, stop: threading.Event) -> int:
    from .chain import Co2RegistryClient, SettlementClient  # web3 only needed when actually sending

    rpc = require_env("RPC_URL")
    keys = {Operator.VERTT: require_env("VERTT_REPORTER_KEY"), Operator.SBB: require_env("SBB_REPORTER_KEY")}
    co2 = Co2RegistryClient(rpc, require_env("REGISTRY_ADDRESS"), keys)
    settlement_address = os.environ.get("SETTLEMENT_ADDRESS")
    settlement = SettlementClient(rpc, settlement_address, keys) if settlement_address else None
    settler = Settler(settlement) if settlement else None

    log.info("Connected to chain %s", co2.w3.eth.chain_id)
    log.info("  Co2Registry        %s", co2.contract.address)
    if settlement:
        log.info("  SettlementRegistry %s (period %ds, token %s)", settlement.contract.address,
                 settler.length, settlement.token.address)
    else:
        log.info("  SETTLEMENT_ADDRESS not set: writing CO2 only")
    for op in Operator:
        log.info("  %s account %s", op.value, co2.address_of(op))

    def todo(step: BookingStep):
        events = [e for e in step.events if settlement and not settlement.is_recorded(e)]
        rides = [r for r in step.rides if not co2.is_recorded(r)]
        return events, rides

    pending = [(s, *todo(s)) for s in steps]
    pending = [p for p in pending if p[1] or p[2]]
    log.info("%d bookings in dataset, %d with something left to send, one every %gs",
             len(steps), len(pending), interval)

    sent = 0
    for i, (step, events, rides) in enumerate(pending):
        if limit is not None and sent >= limit:
            break
        if i > 0 and stop.wait(interval):
            break
        log.info("[%d/%d] %s", i + 1, len(pending), step.label)
        for item, send in [*((e, settlement.record_event) for e in events), *((r, co2.record_ride) for r in rides)]:
            try:
                result = send(item)
            except Exception as exc:  # keep the simulator alive; retried on the next run
                log.error("  FAILED %s: %s", item.label, exc)
                continue
            log.info("  %s -> tx %s (block %d, gas %d)", item.label, result.tx_hash, result.block, result.gas_used)
        sent += 1
        if settler:
            settler.settle_due()
    else:
        log.info("Dataset finished.")
        if settler:
            settler.finish(stop)
    log.info("Sent %d bookings.", sent)
    return sent


def main() -> None:
    load_dotenv(ROOT / ".env")
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")

    steps = load_steps(args.data)
    if args.dry_run:
        for i, step in enumerate(steps, 1):
            print(f"{i:3d}  {step.label}")
            for item in [*step.events, *step.rides]:
                print(f"       {item.label}")
        return

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: (log.info("Stopping..."), stop.set()))
    run(steps, args.interval, args.limit, stop)


if __name__ == "__main__":
    main()
