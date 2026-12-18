# Booking simulator

Stands in for the intermodal booking app: every interval (default 60 s) one booking from the
export happens on chain.

1. **Settlement:** its B2B events (transfer, commission, and reversals if it was cancelled)
   go to `SettlementRegistry`, signed by the operator that sold the booking.
2. **Funding.** The debtor deposits the booking's net amount in the registry.
   Use `--completion-delay 20` to pause for 20 seconds after funding.
3. **Simulated completion.** Paid bookings supply 45 legs across 19 bookings.
   Each operator signs the ordered journey data off chain. The simulated intermodal booking
   platform assumes each SBB leg succeeded for paid bookings. Actual boarding is
   unverified, so the corresponding CO₂ totals also rely on this assumption.
   The platform submits the signatures and legs with its confirmation. One transaction
   records all legs and confirms the booking. A failed write leaves the hold pending
   and all legs unrecorded for replay. Cancelled bookings only replay financial events.
   The paid booking without B2B events uses a separate platform confirmation with no payout.
4. **Netting.** The last confirmation settles a closed period. For earlier confirmations
   the simulator calls `settle` after close, including the final period on a full run.

- Bookings come oldest first. Customer payments and refunds stay off chain.
- Anything already on chain is skipped, so a restarted simulator continues where it stopped.
- A failed send is logged and the simulator moves on; it is picked up again on the next start.
- Without `SETTLEMENT_ADDRESS`, direct CO₂ reporting requires a standalone, unlinked registry.
- For a manual deployment, set `BOOKING_PLATFORM` to a separate account address when
  deploying the registry and `BOOKING_PLATFORM_KEY` to its signing key when running the
  simulator. The local demo supplies both. Older registries require redeployment.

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
