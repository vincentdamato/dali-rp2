# Copyright 2026 Vincent Damato
# Licensed under the Apache License, Version 2.0 (same as DaLI).
"""Convert a Ledger Live operations export into DaLI manual CSVs.

Ledger Live > Accounts > ... > Export operations (CSV). Columns used:
Operation Date, Currency Ticker, Operation Type, Operation Amount, Operation Fees,
Operation Hash, Account Name, Countervalue at Operation Date.

Each Ledger Live account becomes its own wallet ("Ledger:<Account Name>"),
because per-wallet basis (Rev. Proc. 2024-28) treats each account separately.
DaLI's own Ledger plugin also reads this file; this converter exists so the
per-wallet engine sees the same data.

Usage:
    python -I mybasis/tools/ledger_to_manual.py private/raw/ledger.csv \
        --holder Vincent --out-dir private/manual --prefix ledger
"""

import argparse
import csv
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manual_csv import InRow, IntraRow, ManualSet, OutRow, dec  # noqa: E402

REWARD_TYPES = {"REWARD", "REWARD_PAYOUT", "WITHDRAW_UNBONDED_REWARD", "CLAIM_REWARD"}
FEE_ONLY_TYPES = {"FEES", "DELEGATE", "UNDELEGATE", "REDELEGATE", "OPT_IN", "APPROVE", "NFT_OUT", "BOND", "UNBOND",
                  "STAKE", "UNSTAKE", "VOTE", "FREEZE", "UNFREEZE"}


def _iso(ts: str) -> str:
    text = ts.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def convert(path: Path, holder: str) -> ManualSet:
    result = ManualSet()
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for line_no, row in enumerate(reader, start=2):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            op = row.get("Operation Type", "").upper()
            asset = row.get("Currency Ticker", "").upper()
            ts = _iso(row["Operation Date"])
            amount = abs(dec(row.get("Operation Amount")) or Decimal(0))
            fee = abs(dec(row.get("Operation Fees")) or Decimal(0))
            uid = row.get("Operation Hash") or f"ledger-{line_no}"
            wallet = f"Ledger:{row.get('Account Name') or 'default'}"
            fiat_value = dec(row.get("Countervalue at Operation Date"))
            spot = (abs(fiat_value) / amount) if fiat_value is not None and amount else None
            if op == "OUT":
                # Ledger reports the amount and the network fee separately.
                result.intras.append(IntraRow(uid, ts, asset, wallet, holder, "", "", spot, amount + fee, None,
                                              f"Ledger OUT, network fee {fee}"))
            elif op == "IN":
                result.intras.append(IntraRow(uid, ts, asset, "", "", wallet, holder, spot, None, amount, "Ledger IN"))
            elif op in REWARD_TYPES:
                result.ins.append(InRow(uid, ts, asset, wallet, holder, "STAKING", spot, amount,
                                        fiat_in_no_fee=abs(fiat_value) if fiat_value is not None else None,
                                        notes=f"Ledger {op}"))
            elif op in FEE_ONLY_TYPES:
                if fee:
                    result.outs.append(OutRow(uid, ts, asset, wallet, holder, "FEE", None, Decimal(0), crypto_fee=fee,
                                              notes=f"Ledger {op} network fee"))
            else:
                result.review.append(f"line {line_no}: unhandled Ledger operation {op!r}, skipped: {row}")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--holder", required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("private/manual"))
    parser.add_argument("--prefix", default="ledger")
    args = parser.parse_args(argv)
    result = convert(args.csv_file, args.holder)
    paths = result.write(args.out_dir, args.prefix)
    print(f"Ledger: {len(result.ins)} in, {len(result.outs)} out, {len(result.intras)} transfer legs")
    for key, path in paths.items():
        print(f"  {key}: {path}")
    if result.review:
        print(f"  {len(result.review)} rows need review, see {paths['review']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
