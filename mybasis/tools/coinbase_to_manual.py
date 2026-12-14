# Copyright 2026 Vincent Damato
# Licensed under the Apache License, Version 2.0 (same as DaLI).
"""Convert a Coinbase "Transaction history" CSV report into DaLI manual CSVs.

Why: DaLI's Coinbase REST plugin signs requests with Coinbase's legacy HMAC
API keys, which Coinbase expired in February 2025. The CSV report (Coinbase >
Profile > Reports / Statements > Transaction history > CSV) needs no key at all,
so nothing secret ever touches this repo.

Usage:
    python -I mybasis/tools/coinbase_to_manual.py private/raw/coinbase.csv \
        --holder Vincent --out-dir private/manual --prefix coinbase

Every row type it does not understand goes to <prefix>_REVIEW.txt instead of
being guessed. Read that file before trusting any number.
"""

import argparse
import csv
import hashlib
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manual_csv import InRow, IntraRow, ManualSet, OutRow, dec  # noqa: E402

WALLET = "Coinbase"

# Header aliases across Coinbase report versions (2021-2026).
ALIASES = {
    "id": ["ID"],
    "timestamp": ["Timestamp"],
    "type": ["Transaction Type"],
    "asset": ["Asset"],
    "qty": ["Quantity Transacted"],
    "price_ccy": ["Price Currency", "Spot Price Currency"],
    "price": ["Price at Transaction", "Spot Price at Transaction"],
    "subtotal": ["Subtotal"],
    "total": ["Total (inclusive of fees and/or spread)", "Total (inclusive of fees)", "Total"],
    "fees": ["Fees and/or Spread", "Fees", "Fee"],
    "notes": ["Notes"],
}

BUY_TYPES = {"BUY", "ADVANCED TRADE BUY", "ADVANCE TRADE BUY", "RECURRING BUY"}
SELL_TYPES = {"SELL", "ADVANCED TRADE SELL", "ADVANCE TRADE SELL"}
INCOME_TYPES = {
    "REWARDS INCOME": "INCOME", "COINBASE EARN": "INCOME", "LEARNING REWARD": "INCOME",
    "STAKING INCOME": "STAKING", "INFLATION REWARD": "STAKING", "INTEREST": "INTEREST",
    "AIRDROP": "AIRDROP",
}
SAME_WALLET_TYPES = {  # moves inside Coinbase: not a transfer between wallets
    "RETAIL STAKING TRANSFER", "RETAIL UNSTAKING TRANSFER", "PRO DEPOSIT", "PRO WITHDRAWAL",
    "EXCHANGE DEPOSIT", "EXCHANGE WITHDRAWAL", "STAKE", "UNSTAKE",
}
FIAT = {"USD", "USDC_FIAT"}
CONVERT_RE = re.compile(r"Converted\s+([\d.,]+)\s+(\S+)\s+to\s+([\d.,]+)\s+(\S+)", re.IGNORECASE)


def _iso(ts: str) -> str:
    text = ts.strip().replace(" UTC", "").replace("Z", "")
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    raise ValueError(f"unrecognised Coinbase timestamp: {ts!r}")


def _find_header(rows: List[List[str]]) -> int:
    for index, row in enumerate(rows):
        if "Transaction Type" in [cell.strip() for cell in row]:
            return index
    raise ValueError("no 'Transaction Type' header row found: is this the Coinbase transaction history CSV?")


def _column_map(header: List[str]) -> Dict[str, int]:
    cleaned = [cell.strip() for cell in header]
    mapping: Dict[str, int] = {}
    for key, names in ALIASES.items():
        for name in names:
            if name in cleaned:
                mapping[key] = cleaned.index(name)
                break
    for required in ("timestamp", "type", "asset", "qty"):
        if required not in mapping:
            raise ValueError(f"Coinbase CSV is missing the {ALIASES[required][0]!r} column")
    return mapping


def convert(path: Path, holder: str) -> ManualSet:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.reader(handle))
    start = _find_header(rows)
    col = _column_map(rows[start])
    result = ManualSet()

    def get(row: List[str], key: str) -> str:
        index = col.get(key)
        return row[index].strip() if index is not None and index < len(row) else ""

    for line_no, row in enumerate(rows[start + 1:], start=start + 2):
        if not row or not any(cell.strip() for cell in row):
            continue
        tx_type = get(row, "type").upper()
        asset = get(row, "asset").upper()
        if asset in FIAT:
            continue  # cash in/out of the account, no crypto basis effect
        ts = _iso(get(row, "timestamp"))
        qty = abs(dec(get(row, "qty")) or Decimal(0))
        price_ccy = (get(row, "price_ccy") or "USD").upper()
        price = dec(get(row, "price"))
        subtotal = dec(get(row, "subtotal"))
        total = dec(get(row, "total"))
        fees = dec(get(row, "fees"))
        notes = get(row, "notes")
        uid = get(row, "id") or hashlib.sha1("|".join(row).encode()).hexdigest()[:16]
        subtotal = abs(subtotal) if subtotal is not None else None
        total = abs(total) if total is not None else None
        fees = abs(fees) if fees is not None else None

        if price_ccy != "USD":
            result.review.append(f"line {line_no}: price currency {price_ccy} not USD, skipped: {row}")
            continue

        if tx_type in BUY_TYPES:
            result.ins.append(InRow(uid, ts, asset, WALLET, holder, "BUY", price, qty,
                                    fiat_in_no_fee=subtotal, fiat_in_with_fee=total, fiat_fee=fees, notes=notes))
        elif tx_type in SELL_TYPES:
            result.outs.append(OutRow(uid, ts, asset, WALLET, holder, "SELL", price, qty,
                                      fiat_out_no_fee=subtotal, fiat_fee=fees, notes=notes))
        elif tx_type in INCOME_TYPES:
            value = subtotal if subtotal is not None else (price * qty if price is not None else None)
            result.ins.append(InRow(uid, ts, asset, WALLET, holder, INCOME_TYPES[tx_type], price, qty,
                                    fiat_in_no_fee=value, fiat_in_with_fee=value, notes=notes))
        elif tx_type == "CONVERT":
            match = CONVERT_RE.search(notes)
            if not match:
                result.review.append(f"line {line_no}: Convert without a parsable note, skipped: {row}")
                continue
            to_qty = dec(match.group(3)) or Decimal(0)
            to_asset = match.group(4).upper()
            # Disposal of the source asset: proceeds = value received (subtotal), spread already netted.
            # Acquisition of the target asset: basis = same value.
            value = subtotal if subtotal is not None else total
            result.outs.append(OutRow(uid + "-out", ts, asset, WALLET, holder, "SELL", price, qty,
                                      fiat_out_no_fee=value, fiat_fee=Decimal(0), notes=notes))
            if to_asset not in FIAT:
                to_price = (value / to_qty) if value is not None and to_qty else None
                result.ins.append(InRow(uid + "-in", ts, to_asset, WALLET, holder, "BUY", to_price, to_qty,
                                        fiat_in_no_fee=value, fiat_in_with_fee=value, fiat_fee=Decimal(0), notes=notes))
        elif tx_type in ("SEND", "WITHDRAWAL", "WITHDRAW"):
            result.intras.append(IntraRow(uid, ts, asset, WALLET, holder, "", "", price, qty, None, notes))
        elif tx_type in ("RECEIVE", "DEPOSIT"):
            result.intras.append(IntraRow(uid, ts, asset, "", "", WALLET, holder, price, None, qty, notes))
        elif tx_type in SAME_WALLET_TYPES:
            continue
        else:
            result.review.append(f"line {line_no}: unhandled type {tx_type!r}, skipped: {row}")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--holder", required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("private/manual"))
    parser.add_argument("--prefix", default="coinbase")
    args = parser.parse_args(argv)
    result = convert(args.csv_file, args.holder)
    paths = result.write(args.out_dir, args.prefix)
    print(f"Coinbase: {len(result.ins)} in, {len(result.outs)} out, {len(result.intras)} transfer legs")
    for key, path in paths.items():
        print(f"  {key}: {path}")
    if result.review:
        print(f"  {len(result.review)} rows need review, see {paths['review']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
