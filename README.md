# Vertt × SBB on-chain settlement prototype

Prototype for the Innovation Booster project on intermodal booking and settlement between
Vertt and SBB. Bookings from a sample export (26 bookings) are replayed by a simulator that
stands in for the intermodal booking app. For each booking it writes:

- the **CO₂ of each completed ride** to the `Co2Registry` smart contract, and
- the **B2B settlement events** between Vertt and SBB to the `SettlementRegistry` contract.
  This contract nets what the operators owe each other per period and has the debtor pay
  the net amount in a stablecoin (USDC, treated as 1 USDC = 1 CHF in this prototype).

A Streamlit dashboard shows what is on chain.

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
- macOS or Linux with bash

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

## Running the parts separately

Useful against an already deployed chain, e.g. Sepolia later on. Copy `.env.example` to
`.env` and fill in the RPC URL, contract addresses and operator keys. `.env` is
git-ignored: never commit real keys.

```sh
.venv/bin/python -m simulator --dry-run   # show the booking timeline, send nothing
.venv/bin/python -m simulator             # send bookings to the contracts in .env
.venv/bin/streamlit run explorer/app.py   # dashboard only
```

## Tests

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

- Tested on a local chain. Deployment to the Sepolia testnet with Circle's testnet USDC is
  planned.
- Prototype assumption: 1 USDC = 1 CHF. A CHF stablecoin such as Frankencoin (ZCHF) is the
  intended choice for production.
