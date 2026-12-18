# On-chain settlement prototype

Prototype for the Innovation Booster project on intermodal booking and settlement between
Vertt and SBB. Bookings from a sample export (26 bookings) are replayed by a simulator that
stands in for the intermodal booking app. For each booking it writes:

- the **B2B settlement events** between Vertt and SBB to the `SettlementRegistry` contract.
  This contract holds each booking's net B2B share until ride completion and period close
  (USDC, treated as 1 USDC = 1 CHF in this prototype) and
- the **CO₂ of each completed ride** to the `Co2Registry` smart contract

A Streamlit dashboard shows what is on chain.

The **Settlement** tab automatically compares each recorded booking with the booking
export. It calculates each operator's share from the fare after refunds and the
on-chain transfers, commissions and reversals. A warning shows the booking ID,
expected and calculated shares, and differences in CHF. Bookings with no on-chain
events are excluded during replay. The dashboard also checks each reported period
payment against that period's net obligations, including payment direction and token
amount. These checks read contract events and do not independently verify wallet transfers.

The local demo uses the same export for both processes, including when launched with
`--data`. For a separately started dashboard, set `DATA_FILE` to the original booking export.

## Repository structure

| Folder | Content |
|---|---|
| `data/` | The booking export (JSON) and its overview (PDF) |
| `model/` | Python data model of the export |
| `contracts/` | Solidity contracts, tests and deploy scripts (Foundry); see [contracts/README.md](contracts/README.md) |
| `simulator/` | Replays the bookings on chain; see [simulator/README.md](simulator/README.md) |
| `explorer/` | Streamlit dashboard |
| `tests/` | Python tests |

## Prerequisites

- Python 3.11 or newer (tested with 3.14)
- [Foundry](https://book.getfoundry.sh/getting-started/installation) (`forge`, `anvil`, `cast`):
  `curl -L https://foundry.paradigm.xyz | bash && foundryup`

## Setup (once)

Run from the repository root:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cd contracts
forge install foundry-rs/forge-std --no-git   # contracts/lib/ is not committed
forge build
cd ..
```

## Start the local demo

To show a split discrepancy in the **Settlement** tab, run this separate one-booking demo.

```sh
simulator/run_local.sh --data data/demo-split-mismatch.json
```

SBB sells booking `DEMO-SPLIT-001` for CHF 100. The booking summary allocates CHF 70
to Vertt and CHF 30 to SBB, but the simulated transfer gives Vertt only CHF 60.
Once the event appears, the warning below the summary cards shows CHF −10 for Vertt
and CHF +10 for SBB. The warning does not block payment. Stop the demo with Ctrl+C.

For the original 26 bookings, run the default demo.

```sh
simulator/run_local.sh
```

The script does everything on a local test chain:

1. starts a local blockchain (`anvil`) on port 8545;
2. deploys `Co2Registry`, a mock USDC token (1000 USDC for each operator) and
   `SettlementRegistry` with 5-minute netting periods;
3. starts the dashboard at <http://localhost:8501> and opens it in the browser;
4. runs the simulator, which sends one booking per minute.

When the dataset is finished, the simulator waits for the last period to end and pays it.
The chain and the dashboard keep running until you press **Ctrl+C**. A full run with the
defaults takes about 30 minutes.

Options:

```sh
simulator/run_local.sh --interval 5               # one booking every 5 seconds
PERIOD_SECONDS=60 simulator/run_local.sh --interval 5  # 1-minute netting periods
NO_EXPLORER=1 simulator/run_local.sh              # without the dashboard
ANVIL_PORT=8546 simulator/run_local.sh            # if port 8545 is taken
```

Everything is in memory: after Ctrl+C the local chain is gone, and the next start begins
from scratch.

## Tests

To watch a single booking settle, start a fresh local demo with

```sh
PERIOD_SECONDS=10 simulator/run_local.sh --limit 1 --completion-delay 20
```

For BK-683206, Vertt retains the CHF 1.33 commission on CHF 26.50 and deposits
25.17 mock USDC. During the pause, the Settlement tab shows 25.17 held and zero
paid, even after the period ends. The intermodal booking platform (Anvil account 3)
assumes the paid SBB leg succeeded and submits both operators' signed emissions with
the journey confirmation after simulated Vertt completion. Both legs and the confirmation
share one transaction hash. If any leg fails validation the whole transaction reverts.
The registry pays SBB once. Look for
`FUNDED`, `COMPLETED` and `SETTLED` in the terminal. Stop the local demo with Ctrl+C.

Run the automated tests with

```sh
.venv/bin/python -m unittest              # data model and simulator
cd contracts && forge test                # smart contracts
```

## Troubleshooting

- **`Address already in use` / port 8545:** another `anvil` is still running. Stop it with
  `pkill anvil`, or use `ANVIL_PORT`.
- **`Co2Registry.json not found`:** run `forge build` in `contracts/`.
- **Dashboard shows "Nothing on chain yet":** the simulator has not sent the first booking yet,
  or the addresses in the sidebar do not match the deployed contracts.

## Status

- Tested on a local chain. Deployment to the Sepolia testnet with testnet USDC is planned.
- Prototype assumption: 1 USDC = 1 CHF. A CHF stablecoin such as Frankencoin (ZCHF) is a potential implementation choice.

## Disclamer
Any concepts, models, data, software elements, or recommendations included are provided solely for research, demonstration, or illustrative purposes. They are not intended for production use, system integration, or operational implementation and do not constitute any representation regarding regulatory compliance. Any use in operational or regulatory-relevant contexts is outside the scope of responsibility of the IFZ HSLU.
