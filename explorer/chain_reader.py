"""Read-only access to Co2Registry: contract state and RideRecorded events."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from web3 import Web3

from simulator.chain import load_abi

OPERATORS = {0: "SBB", 1: "Vertt"}  # Co2Registry.Operator
LEG_TYPES = {0: "train", 1: "vertt_ride"}  # Co2Registry.LegType
EXPLORERS = {11155111: "https://sepolia.etherscan.io", 1: "https://etherscan.io"}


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
        size = self.chunk_size
        while start <= latest:
            end = min(start + size - 1, latest)
            try:
                rides = self.contract.events.RideRecorded.get_logs(from_block=start, to_block=end)
                reporters = self.contract.events.ReporterSet.get_logs(from_block=start, to_block=end)
            except Exception:
                if size <= 10:
                    raise
                size //= 2  # RPC refused the range: retry smaller
                continue
            cache.rides.extend(self._ride(log) for log in rides)
            for log in reporters:
                a = log["args"]
                cache.reporters[a["account"]] = (OPERATORS[a["operator"]], a["active"])
            start = end + 1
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
        """Transaction + receipt, with raw input/logs and their decoding against the Co2Registry ABI."""
        tx = self.w3.eth.get_transaction(tx_hash)
        receipt = self.w3.eth.get_transaction_receipt(tx_hash)
        to = tx.get("to")
        ours = to is not None and Web3.to_checksum_address(to) == self.contract.address

        decoded_input = None
        if ours and tx["input"]:
            fn, args = self.contract.decode_function_input(tx["input"])
            decoded_input = {"function": fn.abi_element_identifier, "args": {k: _plain(v) for k, v in args.items()}}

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
            if Web3.to_checksum_address(log["address"]) == self.contract.address:
                for event in self.contract.events:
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
            "to_is_registry": ours,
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

    def _ride(self, log) -> RideEvent:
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
            tx_hash="0x" + log["transactionHash"].hex().removeprefix("0x"),
            block=log["blockNumber"],
            recorded_at=self._block_time(log["blockNumber"]),
        )

    def _block_time(self, number: int) -> datetime:
        if number not in self._block_times:
            ts = self.w3.eth.get_block(number)["timestamp"]
            self._block_times[number] = datetime.fromtimestamp(ts, timezone.utc)
        return self._block_times[number]
