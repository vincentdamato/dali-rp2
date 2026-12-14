# Copyright 2026 Vincent Damato
# Licensed under the Apache License, Version 2.0 (same as DaLI).
"""Read and write DaLI manual-plugin CSV files (in / out / intra).

Column order matches src/dali/plugin/input/csv/manual.py so the files the
converters write can be fed straight to DaLI as well as to perwallet.py.
Standard library only.
"""

import csv
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, Iterable, List, Optional

IN_HEADER = [
    "Unique ID", "Timestamp", "Asset", "Exchange", "Holder", "Transaction Type", "Spot Price",
    "Crypto In", "Crypto Fee", "USD In No Fee", "USD In With Fee", "USD Fee", "Notes",
]
OUT_HEADER = [
    "Unique ID", "Timestamp", "Asset", "Exchange", "Holder", "Transaction Type", "Spot Price",
    "Crypto Out No Fee", "Crypto Fee", "Crypto Out With Fee", "Fiat Out No Fee", "Fiat Fee", "Notes",
]
INTRA_HEADER = [
    "Unique ID", "Timestamp", "Asset", "From Exchange", "From Holder", "To Exchange", "To Holder",
    "Spot Price", "Crypto Sent", "Crypto Received", "Notes",
]


def dec(value: Optional[str]) -> Optional[Decimal]:
    """Parse '1,234.50', '$-12.00', '(3.1)', '' or '__unknown' into a Decimal or None."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("$", "").replace("USD", "").strip()
    if text in ("", "-", "__unknown", "N/A", "n/a"):
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {value!r}") from exc
    return -number if negative else number


def fmt(value: Optional[Decimal]) -> str:
    if value is None:
        return ""
    return format(value.normalize(), "f") if value != 0 else "0"


@dataclass
class InRow:
    unique_id: str
    timestamp: str
    asset: str
    exchange: str
    holder: str
    transaction_type: str
    spot_price: Optional[Decimal]
    crypto_in: Decimal
    crypto_fee: Optional[Decimal] = None
    fiat_in_no_fee: Optional[Decimal] = None
    fiat_in_with_fee: Optional[Decimal] = None
    fiat_fee: Optional[Decimal] = None
    notes: str = ""

    def as_list(self) -> List[str]:
        return [self.unique_id, self.timestamp, self.asset, self.exchange, self.holder, self.transaction_type,
                fmt(self.spot_price) or "__unknown", fmt(self.crypto_in), fmt(self.crypto_fee),
                fmt(self.fiat_in_no_fee), fmt(self.fiat_in_with_fee), fmt(self.fiat_fee), self.notes]


@dataclass
class OutRow:
    unique_id: str
    timestamp: str
    asset: str
    exchange: str
    holder: str
    transaction_type: str
    spot_price: Optional[Decimal]
    crypto_out_no_fee: Decimal
    crypto_fee: Decimal = Decimal(0)
    crypto_out_with_fee: Optional[Decimal] = None
    fiat_out_no_fee: Optional[Decimal] = None
    fiat_fee: Optional[Decimal] = None
    notes: str = ""

    def as_list(self) -> List[str]:
        return [self.unique_id, self.timestamp, self.asset, self.exchange, self.holder, self.transaction_type,
                fmt(self.spot_price) or "__unknown", fmt(self.crypto_out_no_fee), fmt(self.crypto_fee),
                fmt(self.crypto_out_with_fee), fmt(self.fiat_out_no_fee), fmt(self.fiat_fee), self.notes]


@dataclass
class IntraRow:
    unique_id: str
    timestamp: str
    asset: str
    from_exchange: str
    from_holder: str
    to_exchange: str
    to_holder: str
    spot_price: Optional[Decimal]
    crypto_sent: Optional[Decimal]
    crypto_received: Optional[Decimal]
    notes: str = ""

    def as_list(self) -> List[str]:
        return [self.unique_id, self.timestamp, self.asset, self.from_exchange, self.from_holder, self.to_exchange,
                self.to_holder, fmt(self.spot_price), fmt(self.crypto_sent), fmt(self.crypto_received), self.notes]


@dataclass
class ManualSet:
    ins: List[InRow] = field(default_factory=list)
    outs: List[OutRow] = field(default_factory=list)
    intras: List[IntraRow] = field(default_factory=list)
    review: List[str] = field(default_factory=list)  # rows a human must look at

    def extend(self, other: "ManualSet") -> None:
        self.ins.extend(other.ins)
        self.outs.extend(other.outs)
        self.intras.extend(other.intras)
        self.review.extend(other.review)

    def write(self, directory: Path, prefix: str) -> Dict[str, Path]:
        directory.mkdir(parents=True, exist_ok=True)
        paths = {
            "in": directory / f"{prefix}_in.csv",
            "out": directory / f"{prefix}_out.csv",
            "intra": directory / f"{prefix}_intra.csv",
        }
        for key, header, rows in (("in", IN_HEADER, self.ins), ("out", OUT_HEADER, self.outs),
                                  ("intra", INTRA_HEADER, self.intras)):
            with open(paths[key], "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(header)
                for row in rows:
                    writer.writerow(row.as_list())
        if self.review:
            paths["review"] = directory / f"{prefix}_REVIEW.txt"
            paths["review"].write_text("\n".join(self.review) + "\n", encoding="utf-8")
        return paths


def _rows(path: Path) -> Iterable[List[str]]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        next(reader, None)  # header
        for row in reader:
            if row and any(cell.strip() for cell in row):
                yield row + [""] * 13


def read_manual(in_path: Optional[Path], out_path: Optional[Path], intra_path: Optional[Path]) -> ManualSet:
    result = ManualSet()
    if in_path and in_path.exists():
        for r in _rows(in_path):
            result.ins.append(InRow(r[0], r[1], r[2].upper(), r[3], r[4], r[5].upper(), dec(r[6]), dec(r[7]) or Decimal(0),
                                    dec(r[8]), dec(r[9]), dec(r[10]), dec(r[11]), r[12]))
    if out_path and out_path.exists():
        for r in _rows(out_path):
            result.outs.append(OutRow(r[0], r[1], r[2].upper(), r[3], r[4], r[5].upper(), dec(r[6]), dec(r[7]) or Decimal(0),
                                      dec(r[8]) or Decimal(0), dec(r[9]), dec(r[10]), dec(r[11]), r[12]))
    if intra_path and intra_path.exists():
        for r in _rows(intra_path):
            result.intras.append(IntraRow(r[0], r[1], r[2].upper(), r[3], r[4], r[5], r[6], dec(r[7]), dec(r[8]),
                                          dec(r[9]), r[10]))
    return result
