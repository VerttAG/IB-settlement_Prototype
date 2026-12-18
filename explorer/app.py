"""On-chain explorer: dashboard of what Co2Registry and SettlementRegistry hold on chain.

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

from explorer.chain_reader import Co2RegistryReader, EventCache, SettlementCache, SettlementReader  # noqa: E402
from explorer.reconciliation import check_bookings, payment_mismatches  # noqa: E402
from model import load_bookings  # noqa: E402
from simulator.__main__ import DEFAULT_DATA, load_dotenv  # noqa: E402

TZ = ZoneInfo("Europe/Zurich")
OPERATOR_COLORS = {"Vertt": "#257de0", "SBB": "#f47230"}
TOTAL_COLOR = "#64748b"

load_dotenv(ROOT / ".env")
from_block = int(os.environ.get("DEPLOY_BLOCK", 0))
default_registry = os.environ.get("REGISTRY_ADDRESS", "")
default_settlement = os.environ.get("SETTLEMENT_ADDRESS", "")
st.set_page_config(
    page_title="CO₂ & Settlement Explorer", layout="wide",
    initial_sidebar_state="collapsed" if default_registry and default_settlement else "auto",
)


# ------------------------------------------------------------------ sidebar


with st.sidebar:
    st.header("Settings")
    with st.expander("Chain connection", expanded=not (default_registry and default_settlement)):
        rpc_url = st.text_input("RPC URL", os.environ.get("RPC_URL", "http://127.0.0.1:8545"))
        registry = st.text_input("Co2Registry address", default_registry)
        settlement_address = st.text_input("SettlementRegistry address", default_settlement)
    auto = st.toggle("Auto-refresh", value=True)
    every = st.slider("Refresh interval (seconds)", 2, 60, 5, disabled=not auto)
    st.button("Refresh now")


@st.cache_resource(show_spinner=False)
def get_reader(rpc: str, address: str) -> Co2RegistryReader:
    return Co2RegistryReader(rpc, address)


@st.cache_resource(show_spinner=False)
def get_settlement(rpc: str, address: str, settlement: str) -> SettlementReader:
    return SettlementReader(get_reader(rpc, address), settlement)


def kg(grams: float) -> str:
    return f"{grams / 1000:,.3f} kg"


def short(addr: str) -> str:
    return f"{addr[:6]}…{addr[-4:]}"


def link(base: str | None, kind: str, value: str) -> str | None:
    return f"{base}/{kind}/{value}" if base else None


def address_line(label: str, addr: str, explorer: str | None) -> None:
    st.markdown(f"**{label}:** `{addr}`"
                + (f" · [view on explorer]({link(explorer, 'address', addr)})" if explorer else ""))


def metric_card(label: str, value: str, detail: str = "") -> None:
    with st.container(border=True):
        st.metric(label, value)
        if detail:
            st.caption(detail)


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


def chf(amount: float) -> str:
    return f"CHF {amount:,.2f}"


def transactions(
    *, rides: pd.DataFrame | None = None, events: pd.DataFrame | None = None, payments: pd.DataFrame | None = None,
    ride_transactions: list[dict] | None = None,
) -> pd.DataFrame:
    """Transactions for the current registry, one row each, oldest first."""
    rows = [{"tx_hash": r.tx_hash, "block": r.block, "sender": r.platform or r.reporter,
             "contract": "SettlementRegistry" if r.platform else "Co2Registry",
             "method": r.method, "what": f"{r.booking_id} leg {r.leg_seq} ({r.operator}, {r.co2_kg:.3f} kg CO₂)"}
            for r in rides.itertuples()] if rides is not None else []
    rows += [{"tx_hash": e.tx_hash, "block": e.block, "sender": e.reporter, "contract": "SettlementRegistry",
              "method": "recordEvent",
              "what": f"{e.booking_id} ev{e.seq} {e.event_type} {e.payer}→{e.payee} {chf(e.amount_chf)}"}
             for e in events.itertuples()] if events is not None else []
    rows.extend(ride_transactions or [])
    rows += [{"tx_hash": p.tx_hash, "block": p.block, "sender": p.payer, "contract": "SettlementRegistry",
              "method": "settle", "what": f"period {p.period}: {p.debtor} pays {p.creditor} {chf(p.amount_chf)}"}
             for p in payments.itertuples()] if payments is not None else []
    txs = pd.DataFrame(rows)
    if txs.empty:
        return txs
    # A booking can emit several entries and the last completion can also settle a period.
    batches = txs["tx_hash"].duplicated(keep=False) & (txs["method"] == "recordEvent")
    txs.loc[batches, "method"] = "recordBooking"
    txs["what"] = txs.groupby("tx_hash")["what"].transform(" · ".join)
    return txs.drop_duplicates("tx_hash").sort_values("block", kind="stable").reset_index(drop=True)


def blockchain_view(
    txs: pd.DataFrame, reader: Co2RegistryReader, chain_id: int | None, latest_block: int,
    labels: dict[str, str], explorer: str | None, key: str,
) -> None:
    if txs.empty:
        st.info("No transactions for this registry yet.")
        return

    labels.update({addr.lower(): f"{name} contract" for addr, (name, _) in reader.known.items()})

    def who(addr: str | None) -> str:
        if not addr:
            return "—"
        label = labels.get(addr.lower())
        return f"`{addr}`" + (f" ({label})" if label else "")

    st.caption(
        f"Chain {chain_id} · latest block {latest_block:,} · "
        f"{txs['tx_hash'].nunique():,} transactions across {txs['block'].nunique():,} blocks"
    )

    left, right = st.columns(2)
    with left:
        st.subheader("Latest blocks")
        blocks = [cached_block(rpc_url, registry, int(n)) for n in sorted(txs["block"].unique())[::-1][:10]]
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
        latest = txs.iloc[::-1].head(10)
        st.dataframe(
            pd.DataFrame([{
                "Tx hash": short(r.tx_hash),
                "Block": r.block,
                "From": labels.get(r.sender.lower(), short(r.sender)),
                "To": r.contract,
                "Method": r.method,
            } for r in latest.itertuples()]),
            hide_index=True, width="stretch",
        )

    st.subheader("Transaction details")
    options = txs.iloc[::-1]
    what = dict(zip(options["tx_hash"], options["block"].astype(str) + "  ·  " + options["method"] + "  ·  " + options["what"]))
    choice = st.selectbox(
        "Transaction",
        options["tx_hash"].tolist(),
        format_func=lambda h: f"{h[:18]}…  ·  block {what[h]}",
        key=f"{key}_tx_choice",
    )
    pasted = st.text_input("…or paste any transaction hash", key=f"{key}_tx_pasted", placeholder="0x…").strip()
    tx_hash = pasted or choice
    try:
        tx = cached_tx(rpc_url, registry, tx_hash)
    except Exception as exc:
        st.error(f"Could not load transaction {tx_hash}: {exc}")
        return

    view = st.radio("Inspect transaction", ["Summary", "Event logs", "Block"], horizontal=True, key=f"{key}_tx_view")
    if view == "Summary":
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

    elif view == "Event logs":
        if not tx["logs"]:
            st.info("This transaction emitted no events.")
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

    else:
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


# ------------------------------------------------------------------ settlement view

def duration(seconds: int) -> str:
    if seconds % 86400 == 0:
        days = seconds // 86400
        return "1 week" if days == 7 else f"{days} days"
    return f"{seconds // 60} min" if seconds % 60 == 0 else f"{seconds} s"


def direction(net: float) -> str:
    return "Vertt → SBB" if net > 0 else "SBB → Vertt" if net < 0 else "Nothing owed"


def reconciliation_view(cache: SettlementCache, decimals: int, symbol: str) -> None:
    for payment, net in payment_mismatches(cache.events, cache.payments, decimals):
        st.error(
            f"Period {payment.period} payment mismatch. Settlement events imply "
            f"{direction(net)} {chf(abs(net) / 100)}. The contract reported "
            f"{payment.debtor} → {payment.creditor} {chf(payment.amount_rappen / 100)} "
            f"({payment.token_amount / 10**decimals:,.2f} {symbol})."
        )

    if not cache.events:
        return
    path = Path(os.environ.get("DATA_FILE", DEFAULT_DATA))
    try:
        checks = check_bookings(load_bookings(path), cache.events, {p.period for p in cache.payments})
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        st.warning(f"Booking checks unavailable. Check the booking export ({path.name}) and DATA_FILE.")
        return

    issues = [c for c in checks if c.status not in ("Matched", "Pending")]
    pending = sum(c.status == "Pending" for c in checks)
    matched = len(checks) - pending - len(issues)
    if issues:
        st.warning(f"Settlement discrepancies found in {len(issues)} of {len(checks)} recorded bookings.")
        rows = []
        for check in issues:
            for i, operator in enumerate(("Vertt", "SBB")):
                row = {"Booking": check.booking_id, "Issue": check.status, "Operator": operator}
                if check.expected is not None and check.recorded is not None:
                    expected, recorded = check.expected[i], check.recorded[i]
                    row.update({"Expected": chf(expected / 100), "Calculated": chf(recorded / 100),
                                "Difference": f"CHF {(recorded - expected) / 100:+,.2f}"})
                rows.append(row)
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption("Calculated shares use the exported fare after refunds and on-chain settlement events. "
                   "Payments are made per period.")
    st.caption(f"Booking checks against {path.name} · {matched} matched · {pending} awaiting more events")


def settlement_view(s, events: pd.DataFrame, payments: pd.DataFrame, explorer: str | None,
                    cache: SettlementCache) -> None:
    gross_settled = sum(p.gross_chf for p in s.periods if p.settled)
    gross, paid, held = st.columns(3)
    with gross:
        metric_card("Gross obligations", chf(s.total_gross_chf), f"{s.event_count:,} settlement events")
    with paid:
        reduction = (
            f"{1 - s.total_settled_chf / gross_settled:.0%} below gross in settled periods"
            if gross_settled else "No gross obligations settled yet"
        )
        metric_card("Paid after netting", chf(s.total_settled_chf), reduction)
    with held:
        metric_card("Held for settlement", f"{s.escrow_balance:,.2f} {s.token_symbol}", "Registry token balance")

    reconciliation_view(cache, s.token_decimals, s.token_symbol)
    if events.empty:
        st.info("No settlement events on chain yet.")
        return

    paid_tx = {p.period: p.tx_hash for p in payments.itertuples()} if not payments.empty else {}
    paid_at = {p.period: p.settled_at for p in payments.itertuples()} if not payments.empty else {}
    now = datetime.now(TZ)

    def status(p) -> str:
        if p.settled:
            return f"Settled {paid_at[p.period]:%H:%M:%S}" if p.period in paid_at else "Settled"
        if p.pending_rides:
            return f"Awaiting funding or completion ({p.pending_rides})"
        if p.end.astimezone(TZ) > now:
            return f"Open until {p.end.astimezone(TZ):%H:%M:%S}"
        return "Due: waiting for payment"

    periods = pd.DataFrame([{
        "period": p.period,
        "start": p.start.astimezone(TZ),
        "end": p.end.astimezone(TZ),
        "events": p.event_count,
        "gross": p.gross_chf,
        "net": abs(p.net_chf),
        "direction": direction(p.net_chf),
        "status": status(p),
        "tx": (link(explorer, "tx", paid_tx[p.period]) or paid_tx[p.period]) if p.period in paid_tx else None,
    } for p in s.periods if p.event_count])

    with st.container(border=True):
        st.subheader("Gross vs. net by period")
        series = ["Gross obligations", "Net amount"]
        chart = (
            alt.Chart(periods.drop(columns="tx").rename(columns={"gross": series[0], "net": series[1]}))
            .transform_fold(series, as_=["amount_type", "amount"])
            .mark_bar(cornerRadiusEnd=3, width={"band": 0.8})
            .encode(
                x=alt.X("period:O", title="Netting period", axis=alt.Axis(labelAngle=0)),
                xOffset=alt.XOffset("amount_type:N", sort=series),
                y=alt.Y("amount:Q", title="CHF"),
                color=alt.Color(
                    "amount_type:N", title=None, legend=alt.Legend(orient="top"),
                    scale=alt.Scale(domain=series, range=["#94a3b8", "#2563eb"]),
                ),
                tooltip=[
                    alt.Tooltip("period:O", title="Period"),
                    alt.Tooltip("Gross obligations:Q", title="Gross CHF", format=",.2f"),
                    alt.Tooltip("Net amount:Q", title="Net CHF", format=",.2f"),
                    alt.Tooltip("direction:N", title="Net direction"),
                    alt.Tooltip("status:N", title="Status"),
                ],
            )
        )
        st.altair_chart(chart.properties(height=250), width="stretch")

    st.subheader("Netting periods")
    st.dataframe(
        periods.iloc[::-1], hide_index=True, width="stretch",
        column_order=("period", "status", "gross", "net", "direction", "events", "start", "end", "tx"),
        column_config={
            "period": st.column_config.NumberColumn("Period", format="%d"),
            "start": st.column_config.DatetimeColumn("Start", format="HH:mm:ss"),
            "end": st.column_config.DatetimeColumn("End", format="HH:mm:ss"),
            "events": "Events",
            "gross": st.column_config.NumberColumn("Gross CHF", format="%.2f"),
            "net": st.column_config.NumberColumn("Net CHF", format="%.2f"),
            "direction": "Net direction",
            "status": "Status",
            "tx": st.column_config.LinkColumn("Payment tx", display_text=r"https://.*/tx/(0x.{10}).*")
            if explorer else st.column_config.TextColumn("Payment tx"),
        },
    )


def settlement_events_view(events: pd.DataFrame, explorer: str | None) -> None:
    table = events.iloc[::-1].assign(
        flow=lambda d: d["payer"] + " → " + d["payee"],
        refers=lambda d: ["" if r == 0 else f"ev{r}" for r in d["refers_to_seq"]],
        tx=lambda d: [link(explorer, "tx", h) or h for h in d["tx_hash"]],
    )[["recorded_at", "period", "booking_id", "seq", "event_type", "flow", "amount_chf", "refers", "tx"]]
    st.dataframe(
        table, hide_index=True, width="stretch",
        column_config={
            "recorded_at": st.column_config.DatetimeColumn("Recorded", format="DD.MM.YYYY HH:mm:ss"),
            "period": st.column_config.NumberColumn("Period", format="%d"),
            "booking_id": "Booking",
            "seq": st.column_config.NumberColumn("Event", format="ev%d"),
            "event_type": "Type",
            "flow": "Payer → payee",
            "amount_chf": st.column_config.NumberColumn("CHF", format="%.2f"),
            "refers": "Refers to",
            "tx": st.column_config.LinkColumn("Transaction", display_text=r"https://.*/tx/(0x.{10}).*")
            if explorer else st.column_config.TextColumn("Transaction"),
        },
    )
    st.download_button("Download events CSV", events.to_csv(index=False), "settlement_events_on_chain.csv", "text/csv")


def emissions_chart(rides: pd.DataFrame) -> None:
    series = ["Total", *OPERATOR_COLORS]
    timeline = (
        rides.pivot_table(index="recorded_at", columns="operator", values="co2_kg", aggfunc="sum", fill_value=0)
        .reindex(columns=list(OPERATOR_COLORS), fill_value=0)
        .cumsum()
    )
    timeline["Total"] = timeline.sum(axis=1)
    base = alt.Chart(timeline.reset_index()).encode(
        x=alt.X("recorded_at:T", title=None, axis=alt.Axis(grid=False)),
    )
    lines = (
        base.transform_fold(series, as_=["series", "cumulative_kg"])
        .mark_line(interpolate="step-after", strokeWidth=2.5, point=alt.OverlayMarkDef(filled=True, size=26))
        .encode(
            y=alt.Y("cumulative_kg:Q", title="CO₂ (kg)"),
            color=alt.Color(
                "series:N", title=None, legend=alt.Legend(orient="top"),
                scale=alt.Scale(domain=series, range=[TOTAL_COLOR, *OPERATOR_COLORS.values()]),
            ),
        )
    )
    hover = alt.selection_point(fields=["recorded_at"], nearest=True, on="pointerover", empty=False)
    selectors = base.mark_point(opacity=0).encode(
        tooltip=[
            alt.Tooltip("recorded_at:T", title="Recorded", format="%d.%m.%Y %H:%M:%S"),
            *[alt.Tooltip(f"{label}:Q", title=f"{label} (kg)", format=",.3f") for label in series],
        ],
    ).add_params(hover)
    rule = base.transform_filter(hover).mark_rule(opacity=0.5)
    st.altair_chart((lines + rule + selectors).properties(height=270), width="stretch")


def co2_dashboard(reader: Co2RegistryReader) -> None:
    key = f"cache:{rpc_url}:{registry}"
    try:
        cache = reader.update(st.session_state.get(key, EventCache()), from_block=from_block)
        state = reader.state(cache.reporters)
        explorer = reader.explorer_url
    except Exception as exc:
        st.error(f"Could not read Co2Registry: {exc}")
        return
    st.session_state[key] = cache

    rides = pd.DataFrame([r.__dict__ for r in cache.rides])
    totals = state.co2_grams_by_operator
    total, ride_count, bookings = st.columns(3)
    with total:
        metric_card("Total CO₂", kg(sum(totals.values())))
    with ride_count:
        metric_card("Ride legs", f"{state.ride_count:,}")
    with bookings:
        count = rides["booking_id"].nunique() if not rides.empty else 0
        metric_card("Bookings", f"{count:,}")

    if state.ride_count != len(rides):
        st.warning(f"Contract reports {state.ride_count} rides but the explorer read {len(rides)} ride events.")

    if rides.empty:
        st.info("No CO₂ rides on chain yet. Start the simulator to record rides.")
    else:
        rides["recorded_at"] = pd.to_datetime(rides["recorded_at"]).dt.tz_convert(TZ)
        rides["booked_at"] = pd.to_datetime(rides["booked_at"]).dt.tz_convert(TZ)
        rides["co2_kg"] = rides["co2_grams"] / 1000
        rides = rides.sort_values(["block", "recorded_at"]).reset_index(drop=True)

        with st.container(border=True):
            st.subheader("Cumulative emissions")
            st.caption(" · ".join(f"{operator} {kg(grams)}" for operator, grams in totals.items()))
            emissions_chart(rides)

        st.subheader("Recorded rides")
        table = rides.iloc[::-1].assign(
            tx=lambda d: [link(explorer, "tx", h) or h for h in d["tx_hash"]],
            reporter=lambda d: [short(a) for a in d["reporter"]],
        )[["recorded_at", "block", "booking_id", "leg_seq", "operator", "leg_type", "co2_kg", "booked_at", "reporter", "tx"]]
        st.dataframe(
            table,
            hide_index=True,
            width="stretch",
            column_order=("recorded_at", "operator", "co2_kg", "booking_id", "leg_seq", "leg_type",
                          "booked_at", "block", "reporter", "tx"),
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
        st.download_button("Download rides CSV", rides.to_csv(index=False), "co2_rides_on_chain.csv", "text/csv")

    with st.expander("Blockchain activity"):
        labels = {addr.lower(): f"{op} account" for addr, (op, _) in state.reporters.items()}
        labels.setdefault(state.owner.lower(), "Owner")
        blockchain_view(transactions(rides=rides), reader, state.chain_id, state.latest_block, labels, explorer, "co2")

    with st.expander("Co2Registry contract"):
        address_line("Address", reader.contract.address, explorer)
        st.markdown(f"**Owner:** `{state.owner}`")
        st.markdown("**Reporters**")
        st.dataframe(
            pd.DataFrame([{"address": a, "operator": op, "active": act} for a, (op, act) in state.reporters.items()]),
            hide_index=True, width="stretch",
        )


def settlement_dashboard(reader: Co2RegistryReader) -> None:
    key = f"settlement:{rpc_url}:{settlement_address}"
    try:
        settlement = get_settlement(rpc_url, registry, settlement_address)
        cache = settlement.update(st.session_state.get(key, SettlementCache()), from_block=from_block)
        state = settlement.state(cache)
        explorer = reader.explorer_url
    except Exception as exc:
        st.error(f"Could not read SettlementRegistry: {exc}")
        return
    st.session_state[key] = cache

    events = pd.DataFrame([e.__dict__ for e in cache.events])
    payments = pd.DataFrame([p.__dict__ for p in cache.payments])
    for df, col in ((events, "recorded_at"), (payments, "settled_at")):
        if not df.empty:
            df["amount_chf"] = df.pop("amount_rappen") / 100
            df[col] = pd.to_datetime(df[col]).dt.tz_convert(TZ)

    settlement_view(state, events, payments, explorer, cache)
    if not events.empty:
        with st.expander("Settlement events"):
            settlement_events_view(events, explorer)

    with st.expander("Blockchain activity"):
        labels = {addr.lower(): f"{op} account" for op, addr in state.accounts.items()}
        blockchain_view(
            transactions(events=events, payments=payments, ride_transactions=cache.ride_transactions),
            reader, cache.chain_id, cache.next_block - 1,
            labels, explorer, "settlement",
        )

    with st.expander("Settlement accounts and contract"):
        address_line("Address", state.address, explorer)
        address_line(f"Stablecoin ({state.token_symbol}, {state.token_decimals} decimals)", state.token_address, explorer)
        st.markdown(
            f"**Netting period:** {duration(state.period_length)} · "
            f"**Commission** SBB pays Vertt on train tickets Vertt sells: {state.commission_bps / 100:g} % "
            f"(rounded half up to the Rappen) · **Assumption:** 1 {state.token_symbol} = 1 CHF"
        )
        st.dataframe(
            pd.DataFrame([{"operator": op, "account": a, f"{state.token_symbol} balance": state.balances[op]}
                          for op, a in state.accounts.items()]),
            hide_index=True, width="stretch",
        )


@st.fragment(run_every=every if auto else None)
def dashboard() -> None:
    tab_settlement, tab_co2 = st.tabs(["Settlement", "CO₂"])
    reader = None
    with tab_co2:
        if not registry:
            st.info("Enter the Co2Registry address in the sidebar (or set REGISTRY_ADDRESS in .env).")
        else:
            try:
                reader = get_reader(rpc_url, registry)
            except Exception as exc:
                st.error(f"Could not connect: {exc}")
            else:
                co2_dashboard(reader)

    with tab_settlement:
        if not settlement_address:
            st.info("Enter the SettlementRegistry address in the sidebar (or set SETTLEMENT_ADDRESS in .env).")
        elif reader is None:
            st.info("Connect to the Co2Registry to establish the chain connection for settlement.")
        else:
            settlement_dashboard(reader)


heading, cover = st.columns([3, 2], vertical_alignment="center")
with heading:
    st.title("CO₂ & Settlement Explorer")
    st.caption("Vertt and SBB on-chain activity")
with cover:
    st.image(Path(__file__).with_name("coverimage.png"), width=480)
dashboard()
