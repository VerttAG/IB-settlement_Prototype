#!/usr/bin/env bash
# Local demo: start an anvil chain, deploy Co2Registry, MockUSDC and SettlementRegistry, open
# the explorer dashboard and run the simulator. Everything keeps running after the dataset is
# finished, until Ctrl+C.
# Extra arguments go to the simulator, e.g.:  simulator/run_local.sh --interval 5
# Set NO_EXPLORER=1 to skip the dashboard, PERIOD_SECONDS to change the netting period (default 300).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RPC=http://127.0.0.1:${ANVIL_PORT:-8545}
EXPLORER_PORT=8501
# Anvil account 3 represents the intermodal booking platform.
BOOKING_PLATFORM_KEY=$(cast wallet private-key "test test test test test test test test test test test junk" 3)
BOOKING_PLATFORM=$(cast wallet address "$BOOKING_PLATFORM_KEY")
export BOOKING_PLATFORM
OWNER_KEY=0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80
VERTT_KEY=0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d
SBB_KEY=0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a

PIDS=()
trap 'kill "${PIDS[@]}" 2>/dev/null' EXIT

anvil --silent --port "${ANVIL_PORT:-8545}" &
PIDS+=($!)
sleep 2

cd "$ROOT/contracts"
forge build --quiet
export VERTT_REPORTER=$(cast wallet address $VERTT_KEY) SBB_REPORTER=$(cast wallet address $SBB_KEY)
deploy() {  # deploy <script file:contract> <name printed in "<name> deployed at">
  forge script "script/$1" --rpc-url $RPC --private-key $OWNER_KEY --broadcast 2>&1 \
    | sed -n "s/.*$2 deployed at \(0x[0-9a-fA-F]*\).*/\1/p"
}
REGISTRY=$(deploy Co2Registry.s.sol:DeployCo2Registry Co2Registry)
export REGISTRY_ADDRESS=$REGISTRY
# MockUSDC (1000 USDC minted to each operator) + settlement with 5-minute netting periods
SETTLEMENT=$(PERIOD_SECONDS=${PERIOD_SECONDS:-300} deploy SettlementRegistry.s.sol:DeploySettlementRegistry SettlementRegistry)
rm -rf broadcast/*/31337
echo "Co2Registry deployed at $REGISTRY"
echo "SettlementRegistry deployed at $SETTLEMENT (period ${PERIOD_SECONDS:-300}s)"

cd "$ROOT"
export RPC_URL=$RPC REGISTRY_ADDRESS=$REGISTRY SETTLEMENT_ADDRESS=$SETTLEMENT DEPLOY_BLOCK=0

# Keep the explorer's booking reference in sync with simulator CLI overrides.
previous=""
for arg in "$@"; do
  if [[ "$previous" == --data ]]; then export DATA_FILE="$arg"; fi
  if [[ "$arg" == --data=* ]]; then export DATA_FILE="${arg#--data=}"; fi
  previous="$arg"
done

if [[ "${NO_EXPLORER:-0}" != 1 ]]; then
  .venv/bin/streamlit run explorer/app.py --server.port $EXPLORER_PORT --server.headless true \
    --browser.gatherUsageStats false >/dev/null 2>&1 &
  PIDS+=($!)
  echo "Explorer: http://localhost:$EXPLORER_PORT"
  (sleep 3 && open "http://localhost:$EXPLORER_PORT" 2>/dev/null) &
fi

BOOKING_PLATFORM_KEY=$BOOKING_PLATFORM_KEY VERTT_REPORTER_KEY=$VERTT_KEY SBB_REPORTER_KEY=$SBB_KEY \
  .venv/bin/python -m simulator "$@"

echo "Simulator done. Chain and explorer keep running: Ctrl+C to stop."
wait "${PIDS[0]}"
