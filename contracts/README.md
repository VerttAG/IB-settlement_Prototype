# Contracts

Two contracts for the Vertt × SBB export: `Co2Registry` (CO₂ per ride) and
`SettlementRegistry` (B2B settlement with periodic netting, paid in a stablecoin).
No customer data goes on chain.

## Co2Registry

Writes the CO₂ of single rides (booking legs) from the Vertt × SBB export on chain.

- A ride is keyed by `(booking_id, legs[].seq)` and can be recorded once (append-only).
- CO₂ is stored in whole grams: `legs[].co2_kg * 1000` (Python: `Leg.co2_grams`).
- The owner registers one reporter address per operator. Vertt reporters may only write
  `VerttRide` legs, SBB reporters only `Train` legs.
- Totals per booking (`co2OfBooking`) and per operator (`operatorCo2Grams`) are kept on chain.

## SettlementRegistry

Shared ledger of what Vertt and SBB owe each other, netted per period and paid in a stablecoin.

- **Scope:** only B2B events of the export (`b2b_transfer`, `commission`, `reversal`). Customer
  payments and refunds stay off chain. Amounts are stored in Rappen (`amount_chf * 100`).
- **Who reports:** the operator that sold the booking reports all its events (one account per
  operator, set at deployment). An event is keyed by `(booking_id, settlement_events[].seq)`
  and can be recorded once.
- **Rules checked on chain:**
  - transfer: paid by the seller who reports it (an operator can only create direct
    obligations against itself);
  - commission: must equal `commissionBps` of the referenced transfer, rounded half up to the
    Rappen. Set to 5 % for bookings Vertt sells, 0 for bookings SBB sells. This rule is
    derived from the export, where all 12 commissions follow it; it is not a confirmed
    contract term;
  - reversal: same amount as the event it refers to, opposite direction, at most once.
- **Periods:** each event goes into the period in which it is recorded (block time, not a
  timestamp the reporter submits, so nothing can be backdated). A period closes
  automatically when its time is over. Late reversals land in the current period, so closed
  periods never change. Period length is set at deployment: one week in production, 5
  minutes for demos.
- **Payment:** after a period has ended, the debtor approves the net amount and calls
  `settle(period)`. The contract moves the stablecoin directly from debtor to creditor with
  `transferFrom` and marks the period settled in the same transaction. The contract never
  holds funds.
- **Currency:** prototype assumption 1 USDC = 1 CHF. In production a CHF stablecoin such as
  Frankencoin (ZCHF) should be used instead, so that no exchange rate is needed.
- `MockUSDC` (`src/mocks/`) is a 6-decimal ERC-20 for local tests. On Sepolia, use Circle's
  testnet USDC (faucet.circle.com).

## Commands

```sh
# first time after cloning (lib/ is not committed)
forge install foundry-rs/forge-std --no-git

forge build
forge test -vv

# local chain
anvil
export VERTT_REPORTER=0x... SBB_REPORTER=0x...
forge script script/Co2Registry.s.sol:DeployCo2Registry --rpc-url http://127.0.0.1:8545 --private-key <owner key> --broadcast
# deploys MockUSDC too (1000 USDC to each operator) unless USDC_ADDRESS is set
PERIOD_SECONDS=300 \
  forge script script/SettlementRegistry.s.sol:DeploySettlementRegistry --rpc-url http://127.0.0.1:8545 --private-key <owner key> --broadcast

# record one ride (BK-683206, leg 1, Vertt ride, 1.150 kg), signed with the Vertt reporter key
REGISTRY=0x... BOOKING_ID=BK-683206 LEG_SEQ=1 LEG_TYPE=1 CO2_GRAMS=1150 BOOKED_AT=1793019711 \
  forge script script/Co2Registry.s.sol:RecordRide --rpc-url http://127.0.0.1:8545 --private-key <vertt key> --broadcast

cast call $REGISTRY "getRide(string,uint8)((uint8,uint8,uint32,uint64,uint64,address))" BK-683206 1
cast call $SETTLEMENT "netOfBooking(string)(int256)" BK-683206   # 2517 = Vertt owes SBB CHF 25.17
```

`LEG_TYPE`: 0 = Train, 1 = VerttRide. Settlement `EventType`: 0 = Transfer, 1 = Commission,
2 = Reversal. `Operator`: 0 = SBB, 1 = Vertt.
