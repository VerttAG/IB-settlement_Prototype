"""Thin web3 client for the Co2Registry contract."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from eth_account import Account
from eth_account.signers.local import LocalAccount
from web3 import Web3

from model import Operator

from .rides import CHAIN_LEG_TYPE, RideToRecord

ABI_PATH = Path(__file__).resolve().parent.parent / "contracts" / "out" / "Co2Registry.sol" / "Co2Registry.json"


def load_abi(path: Path = ABI_PATH) -> list:
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run `forge build` in contracts/ first")
    return json.loads(path.read_text())["abi"]


@dataclass(frozen=True)
class TxResult:
    tx_hash: str
    block: int
    gas_used: int


class Co2RegistryClient:
    def __init__(self, rpc_url: str, registry: str, reporter_keys: dict[Operator, str], timeout: int = 180):
        self.w3 = Web3(Web3.HTTPProvider(rpc_url))
        if not self.w3.is_connected():
            raise ConnectionError(f"Cannot reach RPC at {rpc_url}")
        self.contract = self.w3.eth.contract(address=Web3.to_checksum_address(registry), abi=load_abi())
        self.reporters: dict[Operator, LocalAccount] = {op: Account.from_key(k) for op, k in reporter_keys.items()}
        self.timeout = timeout

    def reporter_address(self, operator: Operator) -> str:
        return self.reporters[operator].address

    def is_recorded(self, ride: RideToRecord) -> bool:
        return self.contract.functions.isRecorded(ride.booking_id, ride.leg_seq).call()

    def co2_of_booking(self, booking_id: str) -> int:
        return self.contract.functions.co2OfBooking(booking_id).call()

    def record_ride(self, ride: RideToRecord) -> TxResult:
        """Sign with the ride operator's reporter key, send, and wait for the receipt.

        Reverts (e.g. NotReporter) surface here as web3 ContractCustomError during gas estimation,
        before anything is sent.
        """
        account = self.reporters[ride.operator]
        tx = self.contract.functions.recordRide(
            ride.booking_id, ride.leg_seq, CHAIN_LEG_TYPE[ride.leg_type], ride.co2_grams, ride.booked_at
        ).build_transaction(
            {
                "from": account.address,
                "nonce": self.w3.eth.get_transaction_count(account.address, "pending"),
                "chainId": self.w3.eth.chain_id,
            }
        )
        signed = account.sign_transaction(tx)
        tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=self.timeout)
        if receipt.status != 1:
            raise RuntimeError(f"Transaction {tx_hash.hex()} reverted")
        return TxResult(tx_hash="0x" + tx_hash.hex().removeprefix("0x"), block=receipt.blockNumber, gas_used=receipt.gasUsed)
