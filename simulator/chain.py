"""Thin web3 clients for the Co2Registry and SettlementRegistry contracts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from eth_abi import encode
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from web3 import Web3

from model import Operator

from .rides import CHAIN_LEG_TYPE, RideToRecord
from .settlement import EventToRecord

OUT_DIR = Path(__file__).resolve().parent.parent / "contracts" / "out"
ABI_PATH = OUT_DIR / "Co2Registry.sol" / "Co2Registry.json"
SETTLEMENT_ABI_PATH = OUT_DIR / "SettlementRegistry.sol" / "SettlementRegistry.json"

GAS_HEADROOM = 100_000

ERC20_ABI = [
    {"type": "function", "name": "approve", "stateMutability": "nonpayable",
     "inputs": [{"name": "spender", "type": "address"}, {"name": "amount", "type": "uint256"}],
     "outputs": [{"name": "", "type": "bool"}]},
    {"type": "function", "name": "balanceOf", "stateMutability": "view",
     "inputs": [{"name": "account", "type": "address"}], "outputs": [{"name": "", "type": "uint256"}]},
    {"type": "function", "name": "decimals", "stateMutability": "view",
     "inputs": [], "outputs": [{"name": "", "type": "uint8"}]},
    {"type": "function", "name": "symbol", "stateMutability": "view",
     "inputs": [], "outputs": [{"name": "", "type": "string"}]},
    {"type": "event", "name": "Transfer", "anonymous": False,
     "inputs": [{"name": "from", "type": "address", "indexed": True},
                {"name": "to", "type": "address", "indexed": True},
                {"name": "value", "type": "uint256", "indexed": False}]},
    {"type": "event", "name": "Approval", "anonymous": False,
     "inputs": [{"name": "owner", "type": "address", "indexed": True},
                {"name": "spender", "type": "address", "indexed": True},
                {"name": "value", "type": "uint256", "indexed": False}]},
]


def load_abi(path: Path = ABI_PATH) -> list:
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run `forge build` in contracts/ first")
    return json.loads(path.read_text())["abi"]


@dataclass(frozen=True)
class TxResult:
    tx_hash: str
    block: int
    gas_used: int


class _Client:
    def __init__(self, rpc_url: str, address: str, abi: list, keys: dict[Operator, str], timeout: int = 180):
        self.w3 = Web3(Web3.HTTPProvider(rpc_url))
        if not self.w3.is_connected():
            raise ConnectionError(f"Cannot reach RPC at {rpc_url}")
        self.contract = self.w3.eth.contract(address=Web3.to_checksum_address(address), abi=abi)
        self.accounts: dict[Operator, LocalAccount] = {op: Account.from_key(k) for op, k in keys.items()}
        self.timeout = timeout

    def address_of(self, operator: Operator) -> str:
        return self.accounts[operator].address

    def _send(self, operator: Operator, call) -> TxResult:
        """Sign with the operator's key, send, and wait for the receipt.

        Reverts (e.g. a broken contract rule) surface here as web3 ContractCustomError during gas
        estimation, before anything is sent.
        """
        return self._send_signed(self.accounts[operator], call)

    def _send_signed(self, account: LocalAccount, call) -> TxResult:
        tx = call.build_transaction({
            "from": account.address,
            "nonce": self.w3.eth.get_transaction_count(account.address, "pending"),
            "chainId": self.w3.eth.chain_id,
        })
        # Headroom over the estimate: the estimate runs against the latest block, so the first event
        # of a new netting period is estimated in the old one, but then writes three fresh period
        # storage slots (~60k gas more). Unused gas is not charged.
        tx["gas"] += GAS_HEADROOM
        signed = account.sign_transaction(tx)
        tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=self.timeout)
        if receipt.status != 1:
            raise RuntimeError(f"Transaction {tx_hash.hex()} reverted")
        return TxResult(tx_hash="0x" + tx_hash.hex().removeprefix("0x"), block=receipt.blockNumber, gas_used=receipt.gasUsed)


class Co2RegistryClient(_Client):
    def __init__(self, rpc_url: str, registry: str, reporter_keys: dict[Operator, str], timeout: int = 180):
        super().__init__(rpc_url, registry, load_abi(), reporter_keys, timeout)

    def reporter_address(self, operator: Operator) -> str:
        return self.address_of(operator)

    def is_recorded(self, ride: RideToRecord) -> bool:
        return self.contract.functions.isRecorded(ride.booking_id, ride.leg_seq).call()

    def co2_of_booking(self, booking_id: str) -> int:
        return self.contract.functions.co2OfBooking(booking_id).call()

    def sign_journey(self, booking_id: str, rides: list[RideToRecord]) -> tuple:
        """Bind each operator signature to the full ordered set of legs on this deployment."""
        booked_at = rides[0].booked_at
        if any(r.booking_id != booking_id or r.booked_at != booked_at for r in rides):
            raise ValueError("Journey legs must share the booking ID and timestamp")
        legs = [(r.leg_seq, CHAIN_LEG_TYPE[r.leg_type], r.co2_grams) for r in rides]
        manifest = encode(
            ["uint256", "address", "string", "uint64", "(uint8,uint8,uint32)[]"],
            [self.w3.eth.chain_id, self.contract.address, booking_id, booked_at, legs],
        )
        message = encode_defunct(primitive=Web3.keccak(manifest))
        signatures = []
        for ride in rides:
            signed = self.accounts[ride.operator].sign_message(message)
            signatures.append((signed.v, signed.r.to_bytes(32, "big"), signed.s.to_bytes(32, "big")))
        return booked_at, legs, signatures

    def record_ride(self, ride: RideToRecord) -> TxResult:
        return self._send(ride.operator, self.contract.functions.recordRide(
            ride.booking_id, ride.leg_seq, CHAIN_LEG_TYPE[ride.leg_type], ride.co2_grams, ride.booked_at
        ))


@dataclass(frozen=True)
class PeriodState:
    number: int
    net_rappen: int  # > 0: Vertt owes SBB
    gross_rappen: int
    event_count: int
    settled: bool

    @property
    def debtor(self) -> Operator:
        return Operator.VERTT if self.net_rappen > 0 else Operator.SBB


@dataclass(frozen=True)
class RideHold:
    period: int
    net_rappen: int
    funded: bool
    completed: bool


class SettlementClient(_Client):
    def __init__(self, rpc_url: str, registry: str, operator_keys: dict[Operator, str], timeout: int = 180):
        super().__init__(rpc_url, registry, load_abi(SETTLEMENT_ABI_PATH), operator_keys, timeout)
        self.token = self.w3.eth.contract(address=self.contract.functions.token().call(), abi=ERC20_ABI)
        self.token_decimals = self.token.functions.decimals().call()

    def is_recorded(self, event: EventToRecord) -> bool:
        return self.contract.functions.isRecorded(event.booking_id, event.seq).call()

    def net_of_booking(self, booking_id: str) -> int:
        return self.contract.functions.netOfBooking(booking_id).call()

    def record_booking(self, events: list[EventToRecord]) -> TxResult:
        first = events[0]
        inputs = [(e.seq, e.chain_event_type, e.amount_rappen, e.refers_to_seq) for e in events]
        if len(events) == 1:
            return self._send(first.seller, self.contract.functions.recordEvent(first.booking_id, *inputs[0]))
        return self._send(first.seller, self.contract.functions.recordBooking(first.booking_id, inputs))

    def ride_hold(self, event: EventToRecord) -> RideHold:
        functions = self.contract.functions
        period = functions.getEvent(event.booking_id, event.seq).call()[4]
        return RideHold(period, *functions.getRideHold(event.booking_id, period).call())

    def fund_ride(self, booking_id: str, hold: RideHold) -> TxResult:
        debtor = Operator.VERTT if hold.net_rappen > 0 else Operator.SBB
        amount = abs(hold.net_rappen) * self.contract.functions.unitsPerRappen().call()
        self._send(debtor, self.token.functions.approve(self.contract.address, amount))
        return self._send(debtor, self.contract.functions.fundRide(booking_id, hold.period))

    def confirm_journey_completion(self, signer: LocalAccount, booking_id: str, period: int | None,
                                   journey: tuple) -> TxResult:
        functions = self.contract.functions
        if period is None:
            call = functions.confirmUnbilledJourney(booking_id, journey)
        else:
            call = functions.confirmJourneyCompletion(booking_id, period, journey)
        return self._send_signed(signer, call)

    def current_period(self) -> int:
        return self.contract.functions.currentPeriod().call()

    def period_end(self, number: int) -> int:
        return self.contract.functions.periodBounds(number).call()[1]

    def period(self, number: int) -> PeriodState:
        net, gross, count, settled, _ = self.contract.functions.getPeriod(number).call()
        return PeriodState(number, net, gross, count, settled)

    def chain_time(self) -> int:
        return self.w3.eth.get_block("latest")["timestamp"]

    def token_balance(self, operator: Operator) -> int:
        return self.token.functions.balanceOf(self.address_of(operator)).call()

    def settle(self, period: PeriodState) -> TxResult:
        caller = period.debtor if period.net_rappen else Operator.VERTT
        return self._send(caller, self.contract.functions.settle(period.number))
