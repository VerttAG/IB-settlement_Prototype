#!/usr/bin/env bash
# Local demo: start an anvil chain, deploy Co2Registry, open the explorer dashboard and run the
# simulator. Everything keeps running after the dataset is finished, until Ctrl+C.
# Extra arguments go to the simulator, e.g.:  simulator/run_local.sh --interval 5
# Set NO_EXPLORER=1 to skip the dashboard.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RPC=http://127.0.0.1:8545
EXPLORER_PORT=8501
# anvil default accounts 0 (owner), 1 (Vertt), 2 (SBB): public test keys, local use only
OWNER_KEY=0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80
VERTT_KEY=0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d
SBB_KEY=0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a

PIDS=()
trap 'kill "${PIDS[@]}" 2>/dev/null' EXIT

anvil --silent --port 8545 &
PIDS+=($!)
sleep 2

cd "$ROOT/contracts"
forge build --quiet
REGISTRY=$(VERTT_REPORTER=$(cast wallet address $VERTT_KEY) SBB_REPORTER=$(cast wallet address $SBB_KEY) \
  forge script script/Co2Registry.s.sol:DeployCo2Registry --rpc-url $RPC --private-key $OWNER_KEY --broadcast 2>&1 \
  | sed -n 's/.*Co2Registry deployed at \(0x[0-9a-fA-F]*\).*/\1/p')
rm -rf broadcast/Co2Registry.s.sol/31337
echo "Co2Registry deployed at $REGISTRY"

cd "$ROOT"
export RPC_URL=$RPC REGISTRY_ADDRESS=$REGISTRY DEPLOY_BLOCK=0

if [[ "${NO_EXPLORER:-0}" != 1 ]]; then
  .venv/bin/streamlit run explorer/app.py --server.port $EXPLORER_PORT --server.headless true \
    --browser.gatherUsageStats false >/dev/null 2>&1 &
  PIDS+=($!)
  echo "Explorer: http://localhost:$EXPLORER_PORT"
  (sleep 3 && open "http://localhost:$EXPLORER_PORT" 2>/dev/null) &
fi

VERTT_REPORTER_KEY=$VERTT_KEY SBB_REPORTER_KEY=$SBB_KEY .venv/bin/python -m simulator "$@"

echo "Simulator done. Chain and explorer keep running: Ctrl+C to stop."
wait "${PIDS[0]}"
