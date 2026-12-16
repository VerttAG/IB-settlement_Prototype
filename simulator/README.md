# Booking simulator

Stands in for the intermodal booking app: every interval (default 60 s) one booking from the
export happens on chain.

1. **Settlement:** its B2B events (transfer, commission, and reversals if it was cancelled)
   go to `SettlementRegistry`, signed by the operator that sold the booking.
2. **CO₂:** the CO₂ of its rides goes to `Co2Registry`, signed by the operator that ran each
   ride (Vertt rides by the Vertt key, train legs by the SBB key). Only paid bookings have
   rides (paid = completed for now): 45 rides from 19 bookings.
3. **Netting:** after each booking, every netting period that has ended is settled. The
   operator that owes the net amount approves exactly that amount of the stablecoin and calls
   `settle`. When the dataset is finished, the simulator waits for the last period to end and
   settles it too.

- Bookings come oldest first. Customer payments and refunds stay off chain.
- Anything already on chain is skipped, so a restarted simulator continues where it stopped.
- A failed send is logged and the simulator moves on; it is picked up again on the next start.
- Without `SETTLEMENT_ADDRESS`, only CO₂ is written.

## Setup (once)

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
(cd contracts && forge install foundry-rs/forge-std --no-git && forge build)
```

## Run

```sh
# local: starts anvil, deploys Co2Registry, MockUSDC and SettlementRegistry (5-minute
# periods), opens the explorer and runs the simulator
simulator/run_local.sh                  # one booking per minute
simulator/run_local.sh --interval 5     # faster, for demos
PERIOD_SECONDS=60 simulator/run_local.sh --interval 5

# against deployed contracts (e.g. Sepolia): fill in .env from .env.example, then
.venv/bin/python -m simulator
.venv/bin/python -m simulator --dry-run # list the timeline, send nothing
.venv/bin/python -m simulator --limit 3 # send 3 bookings and stop
```
