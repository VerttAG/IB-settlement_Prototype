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
- The settlement deployment links a fresh CO₂ registry once. Linking disables standalone
  `recordRide` calls. The settlement contract alone can call `recordJourney`.
  For each leg, the active reporter signs the hash of the chain ID, registry address,
  booking ID, booking timestamp and full ordered leg list using Ethereum signed messages.
  The registry checks the signatures and operator permissions before committing the journey.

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
- **Funding.** The simulator batches related events with `recordBooking`. Each event retains
  its original sequence and log. The debtor approves and deposits the booking's net B2B
  obligation with `fundRide(bookingId, period)`. Funding freezes that booking's entries
  in the period. A fully reversed booking requires no deposit or confirmation.
- **Completion.** Only the booking platform configured at deployment can call
  `confirmJourneyCompletion(bookingId, period, journey)`. For paid bookings the demo assumes
  SBB legs succeeded and simulates Vertt completion.
  An unfunded confirmation reverts. Repeated confirmations are harmless. All
  `RideRecorded` events and `RideCompleted` share a transaction. A failed payment
  during that call also rolls back the emissions. A later period payout is separate.
  The platform uses `confirmUnbilledJourney` for paid trips without financial events.
  This entry point rejects bookings with settlement events and cannot release funds.
- **Payment.** Every nonzero booking balance must be funded and confirmed before
  the period can pay. The final confirmation settles an already closed period.
  Otherwise the existing `settle(period)` call releases funds after close. Each operator
  gets back the offset portion of its deposit and the creditor receives the difference.
  The contract emits one `PeriodSettled` record for the net amount. Missing confirmations
  keep that period's deposits locked. The demo has no timeout or post-funding refund.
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
export VERTT_REPORTER=0x... SBB_REPORTER=0x... BOOKING_PLATFORM=0x...
forge script script/Co2Registry.s.sol:DeployCo2Registry --rpc-url http://127.0.0.1:8545 --private-key <owner key> --broadcast
export REGISTRY_ADDRESS=0x...  # fresh Co2Registry address printed above
# deploys MockUSDC too (1000 USDC to each operator) unless USDC_ADDRESS is set
PERIOD_SECONDS=300 \
  forge script script/SettlementRegistry.s.sol:DeploySettlementRegistry --rpc-url http://127.0.0.1:8545 --private-key <owner key> --broadcast

# After running the simulator against the two linked registries:
cast call $REGISTRY_ADDRESS "getRide(string,uint8)((uint8,uint8,uint32,uint64,uint64,address))" BK-683206 1
cast call $SETTLEMENT_ADDRESS "netOfBooking(string)(int256)" BK-683206   # 2517 = Vertt owes SBB CHF 25.17
```

`LEG_TYPE`: 0 = Train, 1 = VerttRide. Settlement `EventType`: 0 = Transfer, 1 = Commission,
2 = Reversal. `Operator`: 0 = SBB, 1 = Vertt.
