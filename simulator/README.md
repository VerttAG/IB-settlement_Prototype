# Ride simulator

Stands in for the mobility app: every interval (default 60 s) one ride "completes" and its
CO₂ is written to `Co2Registry`, signed by the reporter key of the operator that ran it
(Vertt rides by the Vertt key, train legs by the SBB key).

- Rides come from the paid bookings of the export (paid = completed for now): 45 rides
  from 19 bookings, oldest booking first, legs in order. Cancelled bookings are skipped.
- Rides already on chain are skipped, so a restarted simulator continues where it stopped.
- A failed send is logged and the simulator moves on; the ride is picked up again on the next start.

## Setup (once)

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
(cd contracts && forge install foundry-rs/forge-std --no-git && forge build)
```

## Run

```sh
# local: starts anvil, deploys the contract, runs the simulator
simulator/run_local.sh                  # one ride per minute
simulator/run_local.sh --interval 5     # faster, for demos

# against a deployed contract (e.g. Sepolia): fill in .env from .env.example, then
.venv/bin/python -m simulator
.venv/bin/python -m simulator --dry-run # list the ride stream, send nothing
.venv/bin/python -m simulator --limit 3 # send 3 rides and stop
```
