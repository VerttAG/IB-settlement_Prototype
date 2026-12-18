"""Read-only access to Co2Registry and SettlementRegistry: contract state and events."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from web3 import Web3
from web3.exceptions import BadFunctionCallOutput, ContractLogicError

from simulator.chain import ERC20_ABI, SETTLEMENT_ABI_PATH, load_abi

OPERATORS = {0: "SBB", 1: "Vertt"}  # Co2Registry.Operator == SettlementRegistry.Operator
LEG_TYPES = {0: "train", 1: "vertt_ride"}  # Co2Registry.LegType
EVENT_TYPES = {0: "b2b_transfer", 1: "commission", 2: "reversal"}  # SettlementRegistry.EventType
EXPLORERS = {11155111: "https://sepolia.etherscan.io", 1: "https://etherscan.io"}


def _logs_chunked(events: list, start: int, latest: int, size: int) -> list[list]:
    """get_logs for several event types from start to latest, halving the range if the RPC refuses it."""
    out: list[list] = [[] for _ in events]
    while start <= latest:
        end = min(start + size - 1, latest)
        try:
            batch = [ev.get_logs(from_block=start, to_block=end) for ev in events]
        except Exception:
            if size <= 10:
                raise
            size //= 2
            continue
        for acc, logs in zip(out, batch):
            acc.extend(logs)
        start = end + 1
    return out


def _hex(value) -> str:
    if isinstance(value, str):
        return value if value.startswith("0x") else "0x" + value
    return "0x" + bytes(value).hex()


def _plain(value):
    """ABI-decoded value -> something JSON/streamlit friendly."""
    if isinstance(value, (bytes, bytearray)):
        return _hex(value)
    return value


@dataclass(frozen=True)
class RideEvent:
    booking_id: str
    leg_seq: int
    operator: str
    leg_type: str
    co2_grams: int
    booked_at: datetime
    reporter: str
    ride_key: str
    tx_hash: str
    block: int
    recorded_at: datetime
    platform: str | None = None
    method: str = "recordRide"


@dataclass(frozen=True)
class ContractState:
    chain_id: int
    latest_block: int
    owner: str
    ride_count: int
    co2_grams_by_operator: dict[str, int]
    reporters: dict[str, tuple[str, bool]]  # address -> (operator, active)


@dataclass
class EventCache:
    """Events collected so far; extended incrementally from `next_block`."""

    chain_id: int | None = None
    next_block: int = 0
    rides: list[RideEvent] = field(default_factory=list)
    reporters: dict[str, tuple[str, bool]] = field(default_factory=dict)


class Co2RegistryReader:
    def __init__(self, rpc_url: str, registry: str, chunk_size: int = 5000):
        self.w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 20}))
        if not self.w3.is_connected():
            raise ConnectionError(f"Cannot reach RPC at {rpc_url}")
        address = Web3.to_checksum_address(registry)
        if not self.w3.eth.get_code(address):
            raise ValueError(f"No contract deployed at {address} on chain {self.w3.eth.chain_id}")
        self.contract = self.w3.eth.contract(address=address, abi=load_abi())
        self.chunk_size = chunk_size
        self._block_times: dict[int, datetime] = {}
        # contracts whose calls and events the explorer view decodes, by address
        self.known: dict[str, tuple[str, object]] = {address: ("Co2Registry", self.contract)}
        try:
            linked = self.contract.functions.settlementRegistry().call()
        except (BadFunctionCallOutput, ContractLogicError):
            linked = None  # standalone deployment from before registry linking
        self.settlement = None
        if linked and int(linked, 16):
            self.settlement = self.w3.eth.contract(address=linked, abi=load_abi(SETTLEMENT_ABI_PATH))
            self.add_known("SettlementRegistry", self.settlement)

    def add_known(self, name: str, contract) -> None:
        self.known[contract.address] = (name, contract)

    @property
    def explorer_url(self) -> str | None:
        return EXPLORERS.get(self.w3.eth.chain_id)

    def state(self, reporters: dict[str, tuple[str, bool]]) -> ContractState:
        f = self.contract.functions
        return ContractState(
            chain_id=self.w3.eth.chain_id,
            latest_block=self.w3.eth.block_number,
            owner=f.owner().call(),
            ride_count=f.rideCount().call(),
            co2_grams_by_operator={name: f.operatorCo2Grams(i).call() for i, name in OPERATORS.items()},
            reporters=reporters,
        )

    def co2_of_booking(self, booking_id: str) -> int:
        return self.contract.functions.co2OfBooking(booking_id).call()

    def update(self, cache: EventCache, from_block: int = 0) -> EventCache:
        """Fetch events from cache.next_block to the latest block. Starts over if the chain changed
        or was reset (e.g. a restarted anvil)."""
        chain_id = self.w3.eth.chain_id
        latest = self.w3.eth.block_number
        if cache.chain_id != chain_id or latest < cache.next_block - 1:
            cache = EventCache(chain_id=chain_id, next_block=from_block)

        start = max(cache.next_block, from_block)
        ev = self.contract.events
        rides, reporters = _logs_chunked([ev.RideRecorded, ev.ReporterSet], start, latest, self.chunk_size)
        confirmations = {}
        if self.settlement and rides:
            events = self.settlement.events
            funded, unbilled = _logs_chunked(
                [events.RideCompleted, events.UnbilledJourneyCompleted], start, latest, self.chunk_size
            )
            for logs, method in ((funded, "confirmJourneyCompletion"), (unbilled, "confirmUnbilledJourney")):
                for log in logs:
                    confirmations[log["transactionHash"]] = (log["args"]["reporter"], method)
        new_rides = [self._ride(log, *confirmations.get(log["transactionHash"], ())) for log in rides]
        cache.rides.extend(new_rides)
        for log in reporters:
            a = log["args"]
            cache.reporters[a["account"]] = (OPERATORS[a["operator"]], a["active"])
        cache.next_block = latest + 1
        return cache

    # ------------------------------------------------------------------ explorer view

    def block_info(self, number: int) -> dict:
        b = self.w3.eth.get_block(number)
        return {
            "number": b["number"],
            "hash": _hex(b["hash"]),
            "parent_hash": _hex(b["parentHash"]),
            "timestamp": datetime.fromtimestamp(b["timestamp"], timezone.utc),
            "miner": b.get("miner"),
            "gas_used": b["gasUsed"],
            "gas_limit": b["gasLimit"],
            "base_fee_wei": b.get("baseFeePerGas"),
            "size": b.get("size"),
            "tx_count": len(b["transactions"]),
            "transactions": [_hex(t) for t in b["transactions"]],
        }

    def tx_info(self, tx_hash: str) -> dict:
        """Transaction + receipt, with raw input/logs and their decoding against the known contracts' ABIs."""
        tx = self.w3.eth.get_transaction(tx_hash)
        receipt = self.w3.eth.get_transaction_receipt(tx_hash)
        to = tx.get("to")
        target = self.known.get(Web3.to_checksum_address(to)) if to else None

        decoded_input = None
        if target and tx["input"]:
            try:
                fn, args = target[1].decode_function_input(tx["input"])
                decoded_input = {"function": fn.abi_element_identifier,
                                 "args": {k: _plain(v) for k, v in args.items()}}
            except Exception:
                pass

        logs = []
        for log in receipt["logs"]:
            entry = {
                "log_index": log["logIndex"],
                "address": log["address"],
                "topics": [_hex(t) for t in log["topics"]],
                "data": _hex(log["data"]),
                "event": None,
                "args": None,
            }
            source = self.known.get(Web3.to_checksum_address(log["address"]))
            if source:
                for event in source[1].events:
                    try:
                        ev = event().process_log(log)
                    except Exception:
                        continue
                    entry["event"], entry["args"] = ev["event"], {k: _plain(v) for k, v in ev["args"].items()}
                    break
            logs.append(entry)

        gas_price = receipt.get("effectiveGasPrice") or tx.get("gasPrice") or 0
        return {
            "hash": _hex(tx["hash"]),
            "status": "Success" if receipt["status"] == 1 else "Failed",
            "block": tx["blockNumber"],
            "timestamp": self._block_time(tx["blockNumber"]),
            "from": tx["from"],
            "to": to,
            "to_name": target[0] if target else None,
            "value_wei": tx["value"],
            "nonce": tx["nonce"],
            "tx_index": tx["transactionIndex"],
            "type": tx.get("type"),
            "gas_limit": tx["gas"],
            "gas_used": receipt["gasUsed"],
            "gas_price_wei": gas_price,
            "fee_wei": receipt["gasUsed"] * gas_price,
            "input": _hex(tx["input"]),
            "decoded_input": decoded_input,
            "logs": logs,
        }

    def _ride(self, log, platform: str | None = None, method: str = "recordRide") -> RideEvent:
        a = log["args"]
        return RideEvent(
            booking_id=a["bookingId"],
            leg_seq=a["legSeq"],
            operator=OPERATORS[a["operator"]],
            leg_type=LEG_TYPES[a["legType"]],
            co2_grams=a["co2Grams"],
            booked_at=datetime.fromtimestamp(a["bookedAt"], timezone.utc),
            reporter=a["reporter"],
            ride_key="0x" + a["rideKey"].hex().removeprefix("0x"),
            platform=platform,
            method=method,
            tx_hash="0x" + log["transactionHash"].hex().removeprefix("0x"),
            block=log["blockNumber"],
            recorded_at=self._block_time(log["blockNumber"]),
        )

    def _block_time(self, number: int) -> datetime:
        if number not in self._block_times:
            ts = self.w3.eth.get_block(number)["timestamp"]
            self._block_times[number] = datetime.fromtimestamp(ts, timezone.utc)
        return self._block_times[number]


# ====================================================================== settlement


@dataclass(frozen=True)
class SettlementRow:
    booking_id: str
    seq: int
    event_type: str
    payer: str
    payee: str
    amount_rappen: int
    refers_to_seq: int
    period: int
    reporter: str
    tx_hash: str
    block: int
    recorded_at: datetime


@dataclass(frozen=True)
class PaymentRow:
    period: int
    debtor: str
    creditor: str
    amount_rappen: int
    token_amount: int
    payer: str
    tx_hash: str
    block: int
    settled_at: datetime


@dataclass(frozen=True)
class PeriodRow:
    period: int
    start: datetime
    end: datetime
    net_chf: float  # > 0: Vertt owes SBB
    gross_chf: float
    event_count: int
    settled: bool
    pending_rides: int = 0


@dataclass(frozen=True)
class SettlementState:
    address: str
    period_length: int
    current_period: int
    current_period_end: datetime
    commission_bps: int
    accounts: dict[str, str]  # operator -> address
    token_address: str
    token_symbol: str
    token_decimals: int
    balances: dict[str, float]  # operator -> token balance
    event_count: int
    total_gross_chf: float
    total_settled_chf: float
    periods: list[PeriodRow]
    escrow_balance: float = 0


@dataclass
class SettlementCache:
    chain_id: int | None = None
    next_block: int = 0
    events: list[SettlementRow] = field(default_factory=list)
    payments: list[PaymentRow] = field(default_factory=list)
    ride_transactions: list[dict] = field(default_factory=list)


class SettlementReader:
    """Reads SettlementRegistry through the connection of a Co2RegistryReader (same chain)."""

    def __init__(self, base: Co2RegistryReader, address: str):
        self.base = base
        self.w3 = base.w3
        address = Web3.to_checksum_address(address)
        if not self.w3.eth.get_code(address):
            raise ValueError(f"No contract deployed at {address} on chain {self.w3.eth.chain_id}")
        self.contract = self.w3.eth.contract(address=address, abi=load_abi(SETTLEMENT_ABI_PATH))
        f = self.contract.functions
        self.token = self.w3.eth.contract(address=f.token().call(), abi=ERC20_ABI)
        self.token_symbol = self.token.functions.symbol().call()
        self.token_decimals = self.token.functions.decimals().call()
        self.genesis = f.genesis().call()
        self.period_length = f.periodLength().call()
        try:
            self.booking_platform = f.bookingPlatform().call()
        except (BadFunctionCallOutput, ContractLogicError):
            # Older deployments have no escrow or booking-platform getter.
            self.booking_platform = None
        base.add_known("SettlementRegistry", self.contract)
        base.add_known(f"{self.token_symbol} token", self.token)

    def _time(self, ts: int) -> datetime:
        return datetime.fromtimestamp(ts, timezone.utc)

    def update(self, cache: SettlementCache, from_block: int = 0) -> SettlementCache:
        chain_id = self.w3.eth.chain_id
        latest = self.w3.eth.block_number
        if cache.chain_id != chain_id or latest < cache.next_block - 1:
            cache = SettlementCache(chain_id=chain_id, next_block=from_block)
        start = max(cache.next_block, from_block)
        ev = self.contract.events
        recorded, settled = _logs_chunked([ev.SettlementEventRecorded, ev.PeriodSettled], start, latest,
                                          self.base.chunk_size)
        funded, completed = [], []
        if self.booking_platform:
            funded, completed = _logs_chunked([ev.RideFunded, ev.RideCompleted], start, latest, self.base.chunk_size)
        updates = SettlementCache()
        for logs, method, sender in ((funded, "fundRide", "payer"), (completed, "confirmJourneyCompletion", "reporter")):
            for log in logs:
                args = log["args"]
                updates.ride_transactions.append({
                    "tx_hash": _hex(log["transactionHash"]), "block": log["blockNumber"],
                    "sender": args[sender], "contract": "SettlementRegistry", "method": method,
                    "what": f"{args['bookingId']} · period {args['period']}",
                })
        for log in recorded:
            a = log["args"]
            payer = OPERATORS[a["payer"]]
            updates.events.append(SettlementRow(
                booking_id=a["bookingId"], seq=a["seq"], event_type=EVENT_TYPES[a["eventType"]],
                payer=payer, payee="SBB" if payer == "Vertt" else "Vertt", amount_rappen=a["amountRappen"],
                refers_to_seq=a["refersToSeq"], period=a["period"], reporter=a["reporter"],
                tx_hash=_hex(log["transactionHash"]), block=log["blockNumber"],
                recorded_at=self.base._block_time(log["blockNumber"]),
            ))
        for log in settled:
            a = log["args"]
            debtor = OPERATORS[a["debtor"]]
            updates.payments.append(PaymentRow(
                period=a["period"], debtor=debtor, creditor="SBB" if debtor == "Vertt" else "Vertt",
                amount_rappen=a["amountRappen"], token_amount=a["tokenAmount"], payer=a["payer"],
                tx_hash=_hex(log["transactionHash"]), block=log["blockNumber"],
                settled_at=self.base._block_time(log["blockNumber"]),
            ))
        cache.events.extend(updates.events)
        cache.payments.extend(updates.payments)
        cache.ride_transactions.extend(updates.ride_transactions)
        cache.next_block = latest + 1
        return cache

    def state(self, cache: SettlementCache) -> SettlementState:
        f = self.contract.functions
        now = self.w3.eth.get_block("latest")["timestamp"]
        current = (now - self.genesis) // self.period_length
        accounts = {name: f.accountOf(i).call() for i, name in OPERATORS.items()}
        numbers = sorted({e.period for e in cache.events} | {current})
        periods = []
        for n in numbers:
            net, gross, count, settled, _ = f.getPeriod(n).call()
            start = self.genesis + n * self.period_length
            pending = f.pendingRides(n).call() if self.booking_platform and count and not settled else 0
            periods.append(PeriodRow(n, self._time(start), self._time(start + self.period_length),
                                     net / 100, gross / 100, count, settled, pending))
        return SettlementState(
            address=self.contract.address,
            period_length=self.period_length,
            current_period=current,
            current_period_end=self._time(self.genesis + (current + 1) * self.period_length),
            commission_bps=f.commissionBps(1).call(),
            accounts=accounts,
            token_address=self.token.address,
            token_symbol=self.token_symbol,
            token_decimals=self.token_decimals,
            balances={op: self.token.functions.balanceOf(a).call() / 10 ** self.token_decimals
                      for op, a in accounts.items()},
            event_count=f.eventCount().call(),
            total_gross_chf=f.totalGrossRappen().call() / 100,
            total_settled_chf=f.totalSettledRappen().call() / 100,
            periods=periods,
            escrow_balance=self.token.functions.balanceOf(self.contract.address).call() / 10 ** self.token_decimals,
        )
