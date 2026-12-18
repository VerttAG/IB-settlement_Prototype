"""Booking simulator: replays one booking from the dataset on chain every interval.

Each booking's B2B events are recorded together. For paid journeys, the debtor
escrows the net share before the platform confirms completion and records
all signed legs in one transaction. Closed periods release only confirmed funds.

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

from .settlement import net_rappen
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
    p.add_argument("--completion-delay", type=float, default=0,
                   help="seconds to pause after funding before simulating completion")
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
                    if self.client.contract.functions.pendingRides(p.number).call():
                        log.info("Period %d awaiting funded ride completions", p.number)
                        # The final confirmation releases this closed period on chain.
                        self.next_period += 1
                        continue
                    tx = self.client.settle(p)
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


def replay_booking(step: BookingStep, co2, settlement, signer, delay: float, stop: threading.Event) -> None:
    """Resume at the first missing transaction, including a previously interrupted hold."""
    hold = None
    if settlement and step.events:
        if not settlement.is_recorded(step.events[0]):
            tx = settlement.record_booking(step.events)
            log.info("  Recorded %d events -> tx %s", len(step.events), tx.tx_hash)
        hold = settlement.ride_hold(step.events[0])
        if hold.net_rappen != net_rappen(step.events):
            raise ValueError("Booking balance differs from the export")
        if hold.net_rappen and not step.rides:
            raise ValueError("No eligible ride for this obligation")
        if hold.net_rappen and not hold.funded:
            tx = settlement.fund_ride(step.booking_id, hold)
            log.info("  FUNDED %s %s -> tx %s", step.booking_id, chf(abs(hold.net_rappen)), tx.tx_hash)

    if not step.rides:
        return
    if settlement is None:
        # A standalone CO2 deployment has no settlement or platform account.
        for ride in step.rides:
            if not co2.is_recorded(ride):
                tx = co2.record_ride(ride)
                log.info("  %s -> tx %s", ride.label, tx.tx_hash)
        return

    if hold and hold.completed:
        return
    if stop.wait(delay):
        return
    if any(ride.operator is Operator.SBB for ride in step.rides):
        log.info("  Booking platform assumes successful SBB travel for %s (boarding unverified)", step.booking_id)
    journey = co2.sign_journey(step.booking_id, step.rides)
    period = hold.period if hold else None
    tx = settlement.confirm_journey_completion(signer, step.booking_id, period, journey)
    log.info("  COMPLETED %s with %d CO2 records -> tx %s", step.booking_id, len(step.rides), tx.tx_hash)
    if hold and settlement.period(period).settled:
        log.info("  SETTLED period %d on completion", period)


def run(steps: list[BookingStep], interval: float, limit: int | None, stop: threading.Event,
        completion_delay: float = 0) -> int:
    from eth_account import Account
    from .chain import Co2RegistryClient, SettlementClient

    rpc = require_env("RPC_URL")
    keys = {Operator.VERTT: require_env("VERTT_REPORTER_KEY"), Operator.SBB: require_env("SBB_REPORTER_KEY")}
    co2 = Co2RegistryClient(rpc, require_env("REGISTRY_ADDRESS"), keys)
    settlement_address = os.environ.get("SETTLEMENT_ADDRESS")
    settlement = SettlementClient(rpc, settlement_address, keys) if settlement_address else None
    settler = Settler(settlement) if settlement else None

    log.info("Connected to chain %s", co2.w3.eth.chain_id)
    log.info("  Co2Registry        %s", co2.contract.address)
    signer = None
    if settlement:
        if (settlement.contract.functions.co2Registry().call() != co2.contract.address
                or co2.contract.functions.settlementRegistry().call() != settlement.contract.address):
            raise SystemExit("Settlement and CO2 registries must be linked to each other")
        signer = Account.from_key(require_env("BOOKING_PLATFORM_KEY"))
        if signer.address != settlement.contract.functions.bookingPlatform().call():
            raise SystemExit("BOOKING_PLATFORM_KEY does not match the deployed booking platform")
        log.info("  SettlementRegistry %s (period %ds, token %s)", settlement.contract.address,
                 settler.length, settlement.token.address)
    else:
        log.info("  SETTLEMENT_ADDRESS not set: writing CO2 only")
    for op in Operator:
        log.info("  %s account %s", op.value, co2.address_of(op))

    def needs_replay(step: BookingStep) -> bool:
        if settlement and step.events:
            first = step.events[0]
            if not settlement.is_recorded(first):
                return True
            hold = settlement.ride_hold(first)
            if hold.net_rappen and not hold.completed:
                return True
        return any(not co2.is_recorded(ride) for ride in step.rides)

    pending = [step for step in steps if needs_replay(step)]
    log.info("%d bookings in dataset, %d with something left to send, one every %gs",
             len(steps), len(pending), interval)

    sent = 0
    for i, step in enumerate(pending):
        if limit is not None and sent >= limit:
            break
        if i > 0 and stop.wait(interval):
            break
        log.info("[%d/%d] %s", i + 1, len(pending), step.label)
        try:
            replay_booking(step, co2, settlement, signer, completion_delay, stop)
        except Exception as exc:
            log.error("  FAILED %s: %s", step.booking_id, exc)
        if stop.is_set():
            break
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
    run(steps, args.interval, args.limit, stop, args.completion_delay)


if __name__ == "__main__":
    main()
