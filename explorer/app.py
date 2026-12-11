"""CO2 explorer: dashboard of what Co2Registry holds on chain.

    .venv/bin/streamlit run explorer/app.py
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # streamlit runs this file as a script

import altair as alt  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from explorer.chain_reader import Co2RegistryReader, EventCache  # noqa: E402
from simulator.__main__ import load_dotenv  # noqa: E402

TZ = ZoneInfo("Europe/Zurich")
# Categorical slots 1 and 2 of the reference palette, fixed per operator.
OPERATOR_COLORS = {"Vertt": "#257de0", "SBB": "#f47230"}
TOTAL_COLOR = "#4a4a4a"  # neutral: a sum of both operators, not a third category
COLOR_SCALE = alt.Scale(domain=list(OPERATOR_COLORS), range=list(OPERATOR_COLORS.values()))

load_dotenv(ROOT / ".env")
st.set_page_config(page_title="CO₂ Registry Explorer", page_icon="🌱", layout="wide")


# ------------------------------------------------------------------ sidebar


with st.sidebar:
    st.header("Connection")
    rpc_url = st.text_input("RPC URL", os.environ.get("RPC_URL", "http://127.0.0.1:8545"))
    registry = st.text_input("Registry address", os.environ.get("REGISTRY_ADDRESS", ""))
    from_block = st.number_input(
        "Scan from block", min_value=0, value=int(os.environ.get("DEPLOY_BLOCK", 0)),
        help="Block the contract was deployed in. Set it on Sepolia so the explorer does not scan the whole chain.",
    )
    st.header("Refresh")
    auto = st.toggle("Auto-refresh", value=True)
    every = st.slider("Every (seconds)", 2, 60, 5, disabled=not auto)
    st.button("Refresh now")


@st.cache_resource(show_spinner=False)
def get_reader(rpc: str, address: str) -> Co2RegistryReader:
    return Co2RegistryReader(rpc, address)


def kg(grams: float) -> str:
    return f"{grams / 1000:,.3f} kg"


def short(addr: str) -> str:
    return f"{addr[:6]}…{addr[-4:]}"


def link(base: str | None, kind: str, value: str) -> str | None:
    return f"{base}/{kind}/{value}" if base else None


# ------------------------------------------------------------------ dashboard


st.title("CO₂ Registry Explorer")

if not registry:
    st.info("Enter the Co2Registry address in the sidebar (or set REGISTRY_ADDRESS in .env).")
    st.stop()

try:
    reader = get_reader(rpc_url, registry)
except Exception as exc:
    get_reader.clear()
    st.error(f"Could not connect: {exc}")
    st.stop()


# ------------------------------------------------------------------ blockchain explorer view


@st.cache_data(show_spinner=False, max_entries=500)
def cached_block(rpc: str, address: str, number: int) -> dict:
    return get_reader(rpc, address).block_info(number)  # blocks are immutable once mined


@st.cache_data(show_spinner=False, max_entries=500)
def cached_tx(rpc: str, address: str, tx_hash: str) -> dict:
    return get_reader(rpc, address).tx_info(tx_hash)


def eth(wei: int) -> str:
    return f"{wei / 1e18:.10f}".rstrip("0").rstrip(".") + " ETH"


def gwei(wei: int) -> str:
    return f"{wei / 1e9:,.4f} Gwei"


def address_labels(state) -> dict[str, str]:
    labels = {reader.contract.address.lower(): "Co2Registry contract", state.owner.lower(): "Owner"}
    for addr, (op, _active) in state.reporters.items():
        labels[addr.lower()] = f"{op} reporter"
    return labels


def blockchain_view(rides: pd.DataFrame, state, explorer: str | None) -> None:
    labels = address_labels(state)

    def who(addr: str | None) -> str:
        if not addr:
            return "—"
        label = labels.get(addr.lower())
        return f"`{addr}`" + (f" ({label})" if label else "")

    st.caption(
        "Every ride is one transaction sent to the Co2Registry contract. Below are the blocks and transactions "
        "that contain them, as a block explorer like Etherscan shows them."
    )
    m = st.columns(4)
    m[0].metric("Latest block", f"{state.latest_block:,}")
    m[1].metric("Chain ID", state.chain_id)
    m[2].metric("Blocks with rides", rides["block"].nunique())
    m[3].metric("Ride transactions", rides["tx_hash"].nunique())

    left, right = st.columns(2)
    with left:
        st.subheader("Latest blocks")
        blocks = [cached_block(rpc_url, registry, int(n)) for n in sorted(rides["block"].unique())[::-1][:10]]
        st.dataframe(
            pd.DataFrame([{
                "Block": b["number"],
                "Time": b["timestamp"].astimezone(TZ).strftime("%H:%M:%S"),
                "Hash": short(b["hash"]),
                "Txns": b["tx_count"],
                "Gas used": f"{b['gas_used']:,} ({b['gas_used'] / b['gas_limit']:.2%})",
            } for b in blocks]),
            hide_index=True, width="stretch",
        )
    with right:
        st.subheader("Latest transactions")
        latest = rides.iloc[::-1].head(10)
        st.dataframe(
            pd.DataFrame([{
                "Tx hash": short(r.tx_hash),
                "Block": r.block,
                "From": labels.get(r.reporter.lower(), short(r.reporter)),
                "To": "Co2Registry",
                "Method": "recordRide",
                "Ride": f"{r.booking_id} / leg {r.leg_seq}",
            } for r in latest.itertuples()]),
            hide_index=True, width="stretch",
        )

    st.subheader("Transaction details")
    options = rides.iloc[::-1]
    choice = st.selectbox(
        "Transaction",
        options["tx_hash"].tolist(),
        format_func=lambda h: (lambda r: f"{h[:18]}…  ·  block {r.block}  ·  {r.booking_id} leg {r.leg_seq} "
                                         f"({r.operator}, {r.co2_kg:.3f} kg)")(options[options.tx_hash == h].iloc[0]),
        key="tx_choice",
    )
    pasted = st.text_input("…or paste any transaction hash", key="tx_pasted", placeholder="0x…").strip()
    tx_hash = pasted or choice
    try:
        tx = cached_tx(rpc_url, registry, tx_hash)
    except Exception as exc:
        st.error(f"Could not load transaction {tx_hash}: {exc}")
        return

    overview, logs_tab, block_tab = st.tabs(["Overview", f"Logs ({len(tx['logs'])})", f"Block {tx['block']}"])
    with overview:
        status_icon = "✅" if tx["status"] == "Success" else "❌"
        rows = [
            ("Transaction hash", f"`{tx['hash']}`" + (f" · [Etherscan]({link(explorer, 'tx', tx['hash'])})" if explorer else "")),
            ("Status", f"{status_icon} {tx['status']}"),
            ("Block", f"{tx['block']:,}  (position {tx['tx_index']} in block)"),
            ("Timestamp", f"{tx['timestamp'].astimezone(TZ):%d.%m.%Y %H:%M:%S %Z}"),
            ("From", who(tx["from"])),
            ("To", who(tx["to"])),
            ("Value", eth(tx["value_wei"])),
            ("Transaction fee", f"{eth(tx['fee_wei'])}  (gas used × gas price)"),
            ("Gas price", gwei(tx["gas_price_wei"])),
            ("Gas used / limit", f"{tx['gas_used']:,} / {tx['gas_limit']:,}  ({tx['gas_used'] / tx['gas_limit']:.1%})"),
            ("Nonce", f"{tx['nonce']}  (the sender's transaction counter)"),
            ("Type", {0: "0 (legacy)", 2: "2 (EIP-1559)"}.get(tx["type"], str(tx["type"]))),
        ]
        st.markdown("\n".join(f"| {k} | {v} |" if i else f"| | |\n|---|---|\n| {k} | {v} |"
                              for i, (k, v) in enumerate(rows)))

        st.markdown("**Input data**: what the sender's wallet actually signed and sent")
        raw, decoded = st.columns(2)
        with raw:
            st.caption("Raw (ABI-encoded): 4-byte function selector, then 32-byte argument words")
            body = tx["input"][10:]
            words = "\n".join(body[i:i + 64] for i in range(0, len(body), 64))
            st.code(f"{tx['input'][:10]}  ← function selector\n{words}", language=None)
        with decoded:
            st.caption("Decoded with the contract ABI")
            if tx["decoded_input"]:
                st.code(tx["decoded_input"]["function"], language=None)
                args = tx["decoded_input"]["args"]
                pretty = dict(args)
                if "legType" in pretty:
                    pretty["legType"] = f"{args['legType']} ({['Train', 'VerttRide'][args['legType']]})"
                if "co2Grams" in pretty:
                    pretty["co2Grams"] = f"{args['co2Grams']} ({args['co2Grams'] / 1000:.3f} kg)"
                if "bookedAt" in pretty:
                    pretty["bookedAt"] = f"{args['bookedAt']} ({datetime.fromtimestamp(args['bookedAt'], TZ):%d.%m.%Y %H:%M:%S})"
                st.json(pretty)
            else:
                st.info("Not a call to the Co2Registry contract.")

    with logs_tab:
        st.caption("Events the contract emitted during this transaction. Topic 0 is the hash of the event signature; "
                   "indexed parameters follow as topics 1–3, everything else is ABI-encoded in data.")
        for log in tx["logs"]:
            with st.container(border=True):
                st.markdown(f"**Log {log['log_index']}** · {log['event'] or 'unknown event'} · from {who(log['address'])}")
                raw, decoded = st.columns(2)
                with raw:
                    topics = "\n".join(f"[{i}] {t}" for i, t in enumerate(log["topics"]))
                    data = log["data"][2:]
                    data_words = "\n".join(data[i:i + 64] for i in range(0, len(data), 64))
                    st.code(f"topics\n{topics}\n\ndata\n{data_words}", language=None)
                with decoded:
                    if log["args"]:
                        st.json(log["args"])

    with block_tab:
        b = cached_block(rpc_url, registry, tx["block"])
        rows = [
            ("Block height", f"{b['number']:,}"),
            ("Timestamp", f"{b['timestamp'].astimezone(TZ):%d.%m.%Y %H:%M:%S %Z}"),
            ("Transactions", f"{b['tx_count']}"),
            ("Block hash", f"`{b['hash']}`"),
            ("Parent hash", f"`{b['parent_hash']}`  (links this block to the one before it)"),
            ("Fee recipient", who(b["miner"])),
            ("Gas used / limit", f"{b['gas_used']:,} / {b['gas_limit']:,}"),
            ("Base fee", gwei(b["base_fee_wei"]) if b["base_fee_wei"] is not None else "—"),
            ("Size", f"{b['size']:,} bytes" if b["size"] else "—"),
        ]
        st.markdown("\n".join(f"| {k} | {v} |" if i else f"| | |\n|---|---|\n| {k} | {v} |"
                              for i, (k, v) in enumerate(rows)))
        if b["tx_count"] > 1:
            st.markdown("**Transactions in this block:** " + ", ".join(f"`{short(h)}`" for h in b["transactions"]))


@st.fragment(run_every=every if auto else None)
def dashboard() -> None:
    key = f"cache:{rpc_url}:{registry}"
    try:
        cache = reader.update(st.session_state.get(key, EventCache()), from_block=int(from_block))
        state = reader.state(cache.reporters)
    except Exception as exc:
        st.error(f"Reading the chain failed: {exc}")
        return
    st.session_state[key] = cache
    explorer = reader.explorer_url

    st.caption(
        f"Contract `{reader.contract.address}` · chain {state.chain_id} · block {state.latest_block:,} · "
        f"updated {datetime.now(TZ):%H:%M:%S}"
    )

    rides = pd.DataFrame([r.__dict__ for r in cache.rides])
    if rides.empty:
        st.info("No rides on chain yet. Start the simulator to stream rides into the contract.")
        return
    rides["recorded_at"] = pd.to_datetime(rides["recorded_at"]).dt.tz_convert(TZ)
    rides["booked_at"] = pd.to_datetime(rides["booked_at"]).dt.tz_convert(TZ)
    rides["co2_kg"] = rides["co2_grams"] / 1000
    rides = rides.sort_values(["block", "recorded_at"]).reset_index(drop=True)

    # --- KPIs (from contract state, not from the event sum)
    total = sum(state.co2_grams_by_operator.values())
    c = st.columns(5)
    c[0].metric("Rides on chain", f"{state.ride_count}")
    c[1].metric("Bookings", f"{rides['booking_id'].nunique()}")
    c[2].metric("Total CO₂", kg(total))
    c[3].metric("Vertt CO₂", kg(state.co2_grams_by_operator["Vertt"]))
    c[4].metric("SBB CO₂", kg(state.co2_grams_by_operator["SBB"]))
    if state.ride_count != len(rides):
        st.warning(f"Contract reports {state.ride_count} rides but {len(rides)} events were read: check 'Scan from block'.")

    tab_overview, tab_rides, tab_chain, tab_contract = st.tabs(
        ["Overview", "Rides", "Blockchain", "Contract"]
    )

    with tab_overview:
        left, right = st.columns([3, 2])
        with left:
            st.subheader("Cumulative CO₂ written on chain, by operator")
            cum = rides[["recorded_at", "operator", "co2_kg"]].copy()
            cum["cumulative_kg"] = cum.groupby("operator")["co2_kg"].cumsum()
            hover = alt.selection_point(fields=["recorded_at"], nearest=True, on="pointerover", empty=False)
            base = alt.Chart(cum).encode(
                x=alt.X("recorded_at:T", title="Recorded at", axis=alt.Axis(format="%H:%M:%S", grid=False)),
                y=alt.Y("cumulative_kg:Q", title="CO₂ (kg)"),
                color=alt.Color("operator:N", scale=COLOR_SCALE, title="Operator", legend=alt.Legend(orient="top")),
            )
            lines = base.mark_line(strokeWidth=2, interpolate="step-after")
            points = base.mark_point(size=80, filled=True, opacity=0).add_params(hover)
            dots = base.mark_point(size=64, filled=True, stroke="white", strokeWidth=2).encode(
                opacity=alt.condition(hover, alt.value(1), alt.value(0)),
                tooltip=[
                    alt.Tooltip("operator:N", title="Operator"),
                    alt.Tooltip("recorded_at:T", title="Recorded", format="%H:%M:%S"),
                    alt.Tooltip("cumulative_kg:Q", title="Cumulative kg", format=",.3f"),
                    alt.Tooltip("co2_kg:Q", title="This ride kg", format=",.3f"),
                ],
            )
            st.altair_chart((lines + points + dots).properties(height=320), width="stretch")

        with right:
            st.subheader("Latest rides")
            latest = rides.tail(8).iloc[::-1]
            for r in latest.itertuples():
                st.markdown(
                    f"**{r.booking_id}** · leg {r.leg_seq} · {r.operator} {r.leg_type.replace('_', ' ')} · "
                    f"**{r.co2_kg:.3f} kg**  \n"
                    f"<small>{r.recorded_at:%H:%M:%S} · block {r.block}</small>",
                    unsafe_allow_html=True,
                )

        st.subheader("Total CO₂ written on chain over time")
        total = rides[["recorded_at", "booking_id", "leg_seq", "operator", "co2_kg"]].copy()
        total["total_kg"] = total["co2_kg"].cumsum()
        hover_t = alt.selection_point(fields=["recorded_at"], nearest=True, on="pointerover", empty=False)
        base_t = alt.Chart(total).encode(
            x=alt.X("recorded_at:T", title="Recorded at", axis=alt.Axis(format="%H:%M:%S", grid=False)),
            y=alt.Y("total_kg:Q", title="Total CO₂ (kg)"),
        )
        line_t = base_t.mark_line(strokeWidth=2, color=TOTAL_COLOR)
        hit_t = base_t.mark_point(size=120, opacity=0).add_params(hover_t)
        rule_t = base_t.mark_rule(color="#bbbbbb", strokeWidth=1).encode(
            opacity=alt.condition(hover_t, alt.value(1), alt.value(0)))
        dot_t = base_t.mark_point(size=64, filled=True, color=TOTAL_COLOR, stroke="white", strokeWidth=2).encode(
            opacity=alt.condition(hover_t, alt.value(1), alt.value(0)),
            tooltip=[
                alt.Tooltip("recorded_at:T", title="Recorded", format="%H:%M:%S"),
                alt.Tooltip("total_kg:Q", title="Total kg", format=",.3f"),
                alt.Tooltip("booking_id:N", title="Added by booking"),
                alt.Tooltip("leg_seq:Q", title="Leg"),
                alt.Tooltip("operator:N", title="Operator"),
                alt.Tooltip("co2_kg:Q", title="This ride kg", format=",.3f"),
            ],
        )
        st.altair_chart((line_t + rule_t + hit_t + dot_t).properties(height=320), width="stretch")

    with tab_rides:
        table = rides.iloc[::-1].assign(
            tx=lambda d: [link(explorer, "tx", h) or h for h in d["tx_hash"]],
            reporter=lambda d: [short(a) for a in d["reporter"]],
        )[["recorded_at", "block", "booking_id", "leg_seq", "operator", "leg_type", "co2_kg", "booked_at", "reporter", "tx"]]
        st.dataframe(
            table,
            hide_index=True,
            width="stretch",
            column_config={
                "recorded_at": st.column_config.DatetimeColumn("Recorded", format="DD.MM.YYYY HH:mm:ss"),
                "booked_at": st.column_config.DatetimeColumn("Booked", format="DD.MM.YYYY HH:mm:ss"),
                "block": st.column_config.NumberColumn("Block", format="%d"),
                "booking_id": "Booking",
                "leg_seq": "Leg",
                "operator": "Operator",
                "leg_type": "Type",
                "co2_kg": st.column_config.NumberColumn("CO₂ (kg)", format="%.3f"),
                "reporter": "Reporter",
                "tx": st.column_config.LinkColumn("Transaction", display_text=r"https://.*/tx/(0x.{10}).*")
                if explorer else st.column_config.TextColumn("Transaction"),
            },
        )
        st.download_button("Download CSV", rides.to_csv(index=False), "co2_rides_on_chain.csv", "text/csv")

    with tab_chain:
        blockchain_view(rides, state, explorer)

    with tab_contract:
        st.markdown(f"**Address:** `{reader.contract.address}`"
                    + (f" · [view on explorer]({link(explorer, 'address', reader.contract.address)})" if explorer else ""))
        st.markdown(f"**Owner:** `{state.owner}`")
        st.markdown("**Reporters**")
        st.dataframe(
            pd.DataFrame([{"address": a, "operator": op, "active": act} for a, (op, act) in state.reporters.items()]),
            hide_index=True, width="stretch",
        )


dashboard()
