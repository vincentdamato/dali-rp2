# Copyright 2026 Vincent Damato
# Licensed under the Apache License, Version 2.0 (same as DaLI).
"""Per-wallet cost basis engine for US crypto (2025 and later).

RP2 pools every unit of a coin across all wallets ("universal application").
From Jan 1, 2025 US taxpayers must track basis wallet by wallet (Rev. Proc.
2024-28 and Treas. Reg. 1.1012-1(j)), and RP2's README says not to use it for
2025+ US filing until its per-wallet work lands. This script fills that gap for
a small set of wallets: it reads DaLI manual CSVs (written by the converters in
this folder, or by hand), keeps a lot queue per (wallet, asset), moves lots with
the coins on transfers between your own wallets, and writes:

    realized_<year>.csv   one row per lot slice sold, with short/long term
    income_<year>.csv     rewards / staking / interest at fair value
    open_lots.csv         what you hold now, per wallet, with basis
    harvest.csv           open lots under water at the prices you give it,
                          in the order your method would sell them
    REVIEW.txt            anything the engine could not settle on its own

Everything is read from and written to the folders you pass, normally private/.
Standard library only; no network calls unless you pass --fetch-prices.

Usage:
    python -I mybasis/tools/perwallet.py --manual-dir private/manual --out-dir private/output \
        --method hifo --year 2026 --prices private/prices.csv
"""

import argparse
import csv
import json
import sys
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manual_csv import ManualSet, dec, read_manual  # noqa: E402

ZERO = Decimal(0)
UNMATCHED = "UNMATCHED-SEND"
DUST = Decimal("0.00000001")
METHODS = ("fifo", "lifo", "hifo")
INCOME_TYPES = {"INCOME", "STAKING", "INTEREST", "AIRDROP", "MINING", "WAGES", "HARDFORK"}
GIFT_IN_TYPES = {"GIFT", "DONATE"}


def parse_ts(text: str) -> datetime:
    value = text.strip().replace("Z", "+00:00")
    if " +" in value or " -" in value:
        value = value.replace(" +", "+").replace(" -", "-")
    if len(value) >= 5 and value[-5] in "+-" and value[-3] != ":":  # +0000 -> +00:00
        value = value[:-2] + ":" + value[-2:]
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def money(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def qty_str(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


def is_long_term(acquired: datetime, disposed: datetime) -> bool:
    # Held "more than one year": the holding period starts the day after acquisition.
    a, d = acquired.date(), disposed.date()
    try:
        anniversary = a.replace(year=a.year + 1)
    except ValueError:  # Feb 29
        anniversary = date(a.year + 1, 3, 1)
    return d > anniversary


@dataclass
class Lot:
    acquired: datetime
    qty: Decimal
    cost: Decimal  # total USD basis for self.qty
    origin: str
    missing_basis: bool = False

    @property
    def unit_cost(self) -> Decimal:
        return self.cost / self.qty if self.qty else ZERO


@dataclass
class Slice:
    lot: Lot
    qty: Decimal
    cost: Decimal


@dataclass
class Event:
    when: datetime
    order: int
    kind: str  # "in" | "out" | "xfer"
    data: dict


@dataclass
class Engine:
    method: str = "hifo"
    transfer_fee: str = "dispose"  # or "carry"
    method_from: Optional[datetime] = None  # before this time, FIFO applies (no recorded order yet)
    year: int = 2026
    lots: Dict[Tuple[str, str], List[Lot]] = field(default_factory=lambda: defaultdict(list))
    realized: List[dict] = field(default_factory=list)
    income: List[dict] = field(default_factory=list)
    review: List[str] = field(default_factory=list)

    # ---- lot selection -------------------------------------------------
    def method_at(self, when: Optional[datetime]) -> str:
        if self.method_from and when and when < self.method_from:
            return "fifo"
        return self.method

    def _ordered(self, queue: List[Lot], when: Optional[datetime] = None) -> List[Lot]:
        method = self.method_at(when)
        if method == "fifo":
            return sorted(queue, key=lambda l: l.acquired)
        if method == "lifo":
            return sorted(queue, key=lambda l: l.acquired, reverse=True)
        return sorted(queue, key=lambda l: (-l.unit_cost, l.acquired))  # hifo

    def take(self, wallet: str, asset: str, qty: Decimal, when: datetime, why: str) -> List[Slice]:
        queue = self.lots[(wallet, asset)]
        slices: List[Slice] = []
        remaining = qty
        for lot in self._ordered(queue, when):
            if remaining <= 0:
                break
            if lot.acquired > when:
                continue  # cannot sell a unit before it was acquired
            used = min(lot.qty, remaining)
            cost = (lot.cost * used / lot.qty) if lot.qty else ZERO
            slices.append(Slice(lot, used, cost))
            lot.qty -= used
            lot.cost -= cost
            remaining -= used
        self.lots[(wallet, asset)] = [l for l in queue if l.qty > DUST]
        if remaining > DUST:
            self.review.append(
                f"{when.isoformat()} {wallet} {asset}: {why} needs {qty_str(qty)} but only "
                f"{qty_str(qty - remaining)} was on hand; {qty_str(remaining)} treated as ZERO basis. "
                f"A buy, receive or opening lot is probably missing.")
            ghost = Lot(when, remaining, ZERO, "missing", missing_basis=True)
            slices.append(Slice(ghost, remaining, ZERO))
        return slices

    def add(self, wallet: str, asset: str, lot: Lot) -> None:
        if lot.qty > 0:
            self.lots[(wallet, asset)].append(lot)

    # ---- event handlers ------------------------------------------------
    def dispose(self, wallet: str, asset: str, qty: Decimal, proceeds: Decimal, when: datetime, label: str) -> None:
        slices = self.take(wallet, asset, qty, when, label)
        total = sum((s.qty for s in slices), ZERO)
        for s in slices:
            share = proceeds * s.qty / total if total else ZERO
            self.realized.append({
                "wallet": wallet, "asset": asset, "acquired": s.lot.acquired, "disposed": when,
                "qty": s.qty, "proceeds": share, "basis": s.cost, "gain": share - s.cost,
                "term": "LT" if is_long_term(s.lot.acquired, when) else "ST", "type": label,
                "missing_basis": s.lot.missing_basis,
            })

    def on_in(self, row, when: datetime) -> None:
        kind = row.transaction_type
        if row.fiat_in_with_fee is not None:
            value = row.fiat_in_with_fee
        elif row.fiat_in_no_fee is not None:
            value = row.fiat_in_no_fee + (row.fiat_fee or ZERO)
        elif row.spot_price is not None:
            value = row.spot_price * row.crypto_in + (row.fiat_fee or ZERO)
        else:
            value = ZERO
            self.review.append(f"{when.isoformat()} {row.exchange} {row.asset}: acquisition with no price; basis set to 0")
        if kind in INCOME_TYPES:
            fmv = row.fiat_in_no_fee if row.fiat_in_no_fee is not None else value
            value = fmv
            self.income.append({"date": when, "wallet": row.exchange, "asset": row.asset, "qty": row.crypto_in,
                                "fmv": fmv, "type": kind})
        if kind in GIFT_IN_TYPES:
            self.review.append(f"{when.isoformat()} {row.exchange} {row.asset}: gift received; donor's basis rules apply, "
                               f"engine used fair value {money(value)}")
        self.add(row.exchange, row.asset, Lot(when, row.crypto_in, value, f"{kind}:{row.unique_id}"))

    def on_out(self, row, when: datetime) -> None:
        kind = row.transaction_type
        units = row.crypto_out_no_fee + (row.crypto_fee or ZERO)
        if kind == "SELL":
            if row.fiat_out_no_fee is not None:
                proceeds = row.fiat_out_no_fee - (row.fiat_fee or ZERO)
            elif row.spot_price is not None:
                proceeds = row.spot_price * row.crypto_out_no_fee - (row.fiat_fee or ZERO)
            else:
                proceeds = ZERO
                self.review.append(f"{when.isoformat()} {row.exchange} {row.asset}: sale with no price; proceeds set to 0")
            self.dispose(row.exchange, row.asset, units, proceeds, when, "SELL")
        elif kind == "FEE":
            fmv = (row.spot_price * units) if row.spot_price is not None else ZERO
            if row.spot_price is None:
                self.review.append(f"{when.isoformat()} {row.exchange} {row.asset}: network fee with no price; proceeds 0")
            self.dispose(row.exchange, row.asset, units, fmv, when, "FEE")
        elif kind in ("GIFT", "DONATE"):
            self.take(row.exchange, row.asset, units, when, kind)
            self.review.append(f"{when.isoformat()} {row.exchange} {row.asset}: {kind} of {qty_str(units)} removed with no gain")
        else:
            self.review.append(f"{when.isoformat()} {row.exchange} {row.asset}: unknown out type {kind!r}, skipped")

    def on_transfer(self, src: str, dst: str, asset: str, sent: Decimal, received: Decimal, spot: Optional[Decimal],
                    when: datetime) -> None:
        fee = max(sent - received, ZERO)
        slices = self.take(src, asset, sent, when, "transfer out")
        moved = received
        fee_cost = ZERO
        fee_slices: List[Slice] = []
        for s in slices:
            if moved <= 0:
                fee_slices.append(s)
                continue
            part = min(s.qty, moved)
            cost = s.cost * part / s.qty if s.qty else ZERO
            self.add(dst, asset, Lot(s.lot.acquired, part, cost, s.lot.origin, s.lot.missing_basis))
            moved -= part
            if part < s.qty:
                fee_slices.append(Slice(s.lot, s.qty - part, s.cost - cost))
        if fee <= DUST:
            return
        fee_cost = sum((s.cost for s in fee_slices), ZERO)
        if self.transfer_fee == "carry":
            # Push the fee units' basis onto the units that arrived (latest lot added at dst).
            if self.lots[(dst, asset)]:
                self.lots[(dst, asset)][-1].cost += fee_cost
            return
        fmv = (spot * fee) if spot is not None else ZERO
        for s in fee_slices:
            share = fmv * s.qty / fee if fee else ZERO
            self.realized.append({
                "wallet": src, "asset": asset, "acquired": s.lot.acquired, "disposed": when, "qty": s.qty,
                "proceeds": share, "basis": s.cost, "gain": share - s.cost,
                "term": "LT" if is_long_term(s.lot.acquired, when) else "ST", "type": "TRANSFER FEE",
                "missing_basis": s.lot.missing_basis,
            })


# ---- transfer pairing ----------------------------------------------------
def pair_transfers(manual: ManualSet, window_hours: int = 72, tolerance: Decimal = Decimal("0.02")):
    """Join one-sided transfer legs (send from wallet A, receive at wallet B) into transfers."""
    paired, sends, receives = [], [], []
    for row in manual.intras:
        when = parse_ts(row.timestamp)
        if row.from_exchange and row.to_exchange:
            sent = row.crypto_sent if row.crypto_sent is not None else row.crypto_received
            recv = row.crypto_received if row.crypto_received is not None else sent
            paired.append((when, row.from_exchange, row.to_exchange, row.asset, sent, recv, row.spot_price, row.unique_id))
        elif row.from_exchange:
            sends.append([when, row, False])
        elif row.to_exchange:
            receives.append([when, row, False])
    receives.sort(key=lambda r: r[0])
    for send in sorted(sends, key=lambda s: s[0]):
        when, row = send[0], send[1]
        best = None
        for recv in receives:
            r_when, r_row, used = recv
            if used or r_row.asset != row.asset or r_row.to_exchange == row.from_exchange:
                continue
            if not (when - timedelta(hours=1) <= r_when <= when + timedelta(hours=window_hours)):
                continue
            sent, got = row.crypto_sent or ZERO, r_row.crypto_received or ZERO
            if got > sent * (1 + Decimal("0.0000001")) or sent - got > max(sent * tolerance, DUST):
                continue
            gap = abs((r_when - when).total_seconds())
            if best is None or gap < best[0]:
                best = (gap, recv)
        if best:
            recv = best[1]
            recv[2] = True
            send[2] = True
            paired.append((when, row.from_exchange, recv[1].to_exchange, row.asset, row.crypto_sent,
                           recv[1].crypto_received, row.spot_price or recv[1].spot_price, row.unique_id))
    unmatched_sends = [s for s in sends if not s[2]]
    unmatched_receives = [r for r in receives if not r[2]]
    return paired, unmatched_sends, unmatched_receives


# ---- opening lots ----------------------------------------------------------
def load_opening(path: Path, engine: Engine) -> None:
    """CSV with wallet,asset,acquired,quantity,cost_usd (e.g. per-wallet holdings at Dec 31, 2025)."""
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            engine.add(row["wallet"].strip(), row["asset"].strip().upper(),
                       Lot(parse_ts(row["acquired"]), dec(row["quantity"]) or ZERO, dec(row["cost_usd"]) or ZERO,
                           "opening"))


# ---- prices -------------------------------------------------------------------
def load_prices(path: Optional[Path], inline: List[str], fetch: bool, assets: List[str]) -> Dict[str, Decimal]:
    prices: Dict[str, Decimal] = {}
    if path and path.exists():
        with open(path, newline="", encoding="utf-8-sig") as handle:
            for row in csv.reader(handle):
                if len(row) >= 2 and row[0].strip() and row[0].strip().lower() != "asset":
                    prices[row[0].strip().upper()] = dec(row[1]) or ZERO
    for item in inline:
        asset, _, value = item.partition("=")
        prices[asset.strip().upper()] = dec(value) or ZERO
    if fetch:
        for asset in assets:
            if asset in prices:
                continue
            url = f"https://api.coinbase.com/v2/prices/{asset}-USD/spot"  # public, no key
            try:
                with urllib.request.urlopen(url, timeout=15) as response:  # nosec: fixed https host
                    prices[asset] = Decimal(json.load(response)["data"]["amount"])
            except Exception as exc:  # pylint: disable=broad-except
                print(f"  no price for {asset}: {exc}", file=sys.stderr)
    return prices


# ---- run ------------------------------------------------------------------------
def run(manual: ManualSet, out_dir: Path, method: str, year: int, transfer_fee: str,
        opening: Optional[Path], start: Optional[datetime], prices_args,
        method_from: Optional[datetime] = None) -> Engine:
    engine = Engine(method=method, transfer_fee=transfer_fee, year=year, method_from=method_from)
    engine.review.extend(manual.review)
    if opening:
        load_opening(opening, engine)
    paired, lone_sends, lone_receives = pair_transfers(manual)

    events: List[Event] = []
    for i, row in enumerate(manual.ins):
        events.append(Event(parse_ts(row.timestamp), 0, "in", {"row": row}))
    for p in paired:
        events.append(Event(p[0], 1, "xfer", {"p": p}))
    for s in lone_sends:
        events.append(Event(s[0], 1, "lone_send", {"row": s[1]}))
    for r in lone_receives:
        events.append(Event(r[0], 1, "lone_recv", {"row": r[1]}))
    for row in manual.outs:
        events.append(Event(parse_ts(row.timestamp), 2, "out", {"row": row}))
    events.sort(key=lambda e: (e.when, e.order))

    for ev in events:
        if start and ev.when < start:
            continue  # covered by the opening lots
        if ev.kind == "in":
            engine.on_in(ev.data["row"], ev.when)
        elif ev.kind == "out":
            engine.on_out(ev.data["row"], ev.when)
        elif ev.kind == "xfer":
            when, src, dst, asset, sent, recv, spot, _uid = ev.data["p"]
            engine.on_transfer(src, dst, asset, sent or ZERO, recv or ZERO, spot, when)
        elif ev.kind == "lone_send":
            row = ev.data["row"]
            engine.on_transfer(row.from_exchange, UNMATCHED, row.asset, row.crypto_sent or ZERO,
                               row.crypto_sent or ZERO, row.spot_price, ev.when)
            engine.review.append(
                f"{ev.when.isoformat()} {row.from_exchange} {row.asset}: send of {qty_str(row.crypto_sent or ZERO)} "
                f"has no matching receive in your other wallets. If it went to someone else (a payment, a gift, "
                f"another exchange you didn't export), add that leg; until then its lots sit in {UNMATCHED}.")
        elif ev.kind == "lone_recv":
            row = ev.data["row"]
            qty = row.crypto_received or ZERO
            pool = engine.lots.get((UNMATCHED, row.asset))
            if pool:
                engine.on_transfer(UNMATCHED, row.to_exchange, row.asset, min(qty, sum(l.qty for l in pool)),
                                   min(qty, sum(l.qty for l in pool)), row.spot_price, ev.when)
                engine.review.append(f"{ev.when.isoformat()} {row.to_exchange} {row.asset}: receive of {qty_str(qty)} "
                                     f"matched to an earlier unmatched send of yours (check it)")
            else:
                engine.add(row.to_exchange, row.asset, Lot(ev.when, qty, ZERO, f"receive:{row.unique_id}", True))
                engine.review.append(
                    f"{ev.when.isoformat()} {row.to_exchange} {row.asset}: receive of {qty_str(qty)} with no matching "
                    f"send, so it has ZERO basis. Export the wallet or exchange it came from, or add an opening lot.")

    write_outputs(engine, out_dir, prices_args)
    return engine


def write_outputs(engine: Engine, out_dir: Path, prices_args) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    year = engine.year
    realized = [r for r in engine.realized if r["disposed"].year == year]
    with open(out_dir / f"realized_{year}.csv", "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        w.writerow(["wallet", "asset", "acquired", "disposed", "qty", "proceeds", "basis", "gain", "term", "type",
                    "missing_basis"])
        for r in sorted(realized, key=lambda r: r["disposed"]):
            w.writerow([r["wallet"], r["asset"], r["acquired"].date(), r["disposed"].date(), qty_str(r["qty"]),
                        money(r["proceeds"]), money(r["basis"]), money(r["gain"]), r["term"], r["type"],
                        "YES" if r["missing_basis"] else ""])
    income = [i for i in engine.income if i["date"].year == year]
    with open(out_dir / f"income_{year}.csv", "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        w.writerow(["date", "wallet", "asset", "qty", "fair_value_usd", "type"])
        for i in income:
            w.writerow([i["date"].date(), i["wallet"], i["asset"], qty_str(i["qty"]), money(i["fmv"]), i["type"]])

    held = [(wallet, asset, lot) for (wallet, asset), q in engine.lots.items() for lot in q if lot.qty > DUST]
    assets = sorted({a for _, a, _ in held})
    prices = load_prices(prices_args["file"], prices_args["inline"], prices_args["fetch"], assets)
    with open(out_dir / "open_lots.csv", "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        w.writerow(["wallet", "asset", "acquired", "qty", "basis", "unit_cost", "price", "value", "unrealized",
                    "term_if_sold_today", "missing_basis"])
        now = datetime.now(timezone.utc)
        for wallet, asset, lot in sorted(held, key=lambda x: (x[0], x[1], x[2].acquired)):
            price = prices.get(asset)
            value = price * lot.qty if price is not None else None
            w.writerow([wallet, asset, lot.acquired.date(), qty_str(lot.qty), money(lot.cost), money(lot.unit_cost),
                        money(price) if price is not None else "", money(value) if value is not None else "",
                        money(value - lot.cost) if value is not None else "",
                        "LT" if is_long_term(lot.acquired, now) else "ST", "YES" if lot.missing_basis else ""])

    # Harvest view: per wallet/asset, lots in the order the method would sell them, running totals.
    harvest_rows = []
    now = datetime.now(timezone.utc)
    for (wallet, asset), queue in sorted(engine.lots.items()):
        if wallet == UNMATCHED or asset not in prices:
            continue
        running_qty, running_gain, best = ZERO, ZERO, (ZERO, ZERO)
        rows = []
        for lot in engine._ordered([l for l in queue if l.qty > DUST]):  # pylint: disable=protected-access
            gain = prices[asset] * lot.qty - lot.cost
            running_qty += lot.qty
            running_gain += gain
            if running_gain < best[1]:
                best = (running_qty, running_gain)
            rows.append([wallet, asset, lot.acquired.date(), qty_str(lot.qty), money(lot.unit_cost),
                         money(prices[asset]), money(gain), "LT" if is_long_term(lot.acquired, now) else "ST",
                         qty_str(running_qty), money(running_gain), "YES" if lot.missing_basis else ""])
        for row in rows:
            row.append(qty_str(best[0]) if best[1] < 0 else "")
            row.append(money(best[1]) if best[1] < 0 else "")
        harvest_rows.extend(rows)
    with open(out_dir / "harvest.csv", "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        w.writerow(["wallet", "asset", "acquired", "qty", "unit_cost", "price", "lot_gain", "term", "cum_qty_sold",
                    "cum_gain", "missing_basis", "best_qty_to_sell", "best_loss"])
        w.writerows(harvest_rows)

    (out_dir / "REVIEW.txt").write_text("\n".join(engine.review) + ("\n" if engine.review else ""), encoding="utf-8")

    st = sum((r["gain"] for r in realized if r["term"] == "ST"), ZERO)
    lt = sum((r["gain"] for r in realized if r["term"] == "LT"), ZERO)
    inc = sum((i["fmv"] for i in income), ZERO)
    since = f" from {engine.method_from.isoformat()} (FIFO before)" if engine.method_from else ""
    print(f"Method {engine.method.upper()}{since}, per wallet, tax year {year}")
    print(f"  Realized short-term: {money(st)}   long-term: {money(lt)}   ({len(realized)} lot slices)")
    print(f"  Ordinary income (rewards/staking): {money(inc)}")
    unpriced = [a for a in assets if a not in prices]
    if unpriced:
        print(f"  No price given for: {', '.join(unpriced)} (harvest view skips them)")
    print(f"  Review items: {len(engine.review)}  -> {out_dir / 'REVIEW.txt'}")
    print(f"  Files: {out_dir}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manual-dir", type=Path, default=Path("private/manual"),
                        help="folder with <name>_in.csv / <name>_out.csv / <name>_intra.csv files")
    parser.add_argument("--out-dir", type=Path, default=Path("private/output"))
    parser.add_argument("--method", choices=METHODS, default="hifo")
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--method-from", help="date and time your standing order was recorded, e.g. "
                        "2026-12-14T22:50:00-06:00; sales before it use FIFO")
    parser.add_argument("--transfer-fee", choices=("dispose", "carry"), default="dispose",
                        help="network fee on a move between your own wallets: dispose of the fee units at "
                             "fair value (default) or carry their basis onto the units received")
    parser.add_argument("--opening-lots", type=Path, help="per-wallet lots at --start (e.g. from Koinly, Dec 31, 2025)")
    parser.add_argument("--start", help="ignore events before this ISO date (use with --opening-lots)")
    parser.add_argument("--prices", type=Path, help="CSV of asset,price_usd for the harvest view")
    parser.add_argument("--price", action="append", default=[], help="ASSET=PRICE, repeatable")
    parser.add_argument("--fetch-prices", action="store_true", help="get spot prices from Coinbase's public API")
    args = parser.parse_args(argv)

    manual = ManualSet()
    prefixes = sorted({p.name[:-len("_in.csv")] for p in args.manual_dir.glob("*_in.csv")} |
                      {p.name[:-len("_out.csv")] for p in args.manual_dir.glob("*_out.csv")} |
                      {p.name[:-len("_intra.csv")] for p in args.manual_dir.glob("*_intra.csv")})
    if not prefixes:
        print(f"No manual CSVs found in {args.manual_dir}", file=sys.stderr)
        return 1
    for prefix in prefixes:
        manual.extend(read_manual(args.manual_dir / f"{prefix}_in.csv", args.manual_dir / f"{prefix}_out.csv",
                                  args.manual_dir / f"{prefix}_intra.csv"))
    start = parse_ts(args.start + ("T00:00:00+00:00" if len(args.start) == 10 else "")) if args.start else None
    run(manual, args.out_dir, args.method, args.year, args.transfer_fee, args.opening_lots, start,
        {"file": args.prices, "inline": args.price, "fetch": args.fetch_prices},
        parse_ts(args.method_from) if args.method_from else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
