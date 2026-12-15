# Synthetic data only. Run: python -I -m unittest discover -s mybasis/tests
import csv
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))

from coinbase_to_manual import convert as cb_convert  # noqa: E402
from manual_csv import InRow, IntraRow, ManualSet, OutRow  # noqa: E402
from perwallet import run  # noqa: E402

D = Decimal


def buy(uid, ts, qty, usd, wallet="Coinbase", asset="BTC"):
    return InRow(uid, ts, asset, wallet, "me", "BUY", usd / qty, qty, None, usd, usd, D(0))


def sell(uid, ts, qty, usd, wallet="Coinbase", asset="BTC"):
    return OutRow(uid, ts, asset, wallet, "me", "SELL", usd / qty, qty, D(0), qty, usd, D(0))


def go(manual, method="hifo", **kw):
    out = Path(tempfile.mkdtemp())
    engine = run(manual, out, method, 2026, kw.get("fee", "dispose"), None, None,
                 {"file": None, "inline": kw.get("prices", []), "fetch": False}, kw.get("since"))
    return engine, out


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.m = ManualSet()
        self.m.ins += [buy("b1", "2024-01-01T00:00:00Z", D(1), D(40000)),
                       buy("b2", "2025-06-01T00:00:00Z", D(1), D(100000)),
                       buy("b3", "2026-02-01T00:00:00Z", D(1), D(70000))]
        self.m.outs += [sell("s1", "2026-03-01T00:00:00Z", D(1), D(80000))]

    def gain(self, engine):
        return sum((r["gain"] for r in engine.realized), D(0))

    def test_fifo_sells_oldest(self):
        e, _ = go(self.m, "fifo")
        self.assertEqual(self.gain(e), D(40000))
        self.assertEqual(e.realized[0]["term"], "LT")

    def test_hifo_sells_highest_cost(self):
        e, _ = go(self.m, "hifo")
        self.assertEqual(self.gain(e), D(-20000))
        self.assertEqual(e.realized[0]["term"], "ST")

    def test_fifo_before_standing_order(self):
        from perwallet import parse_ts
        e, _ = go(self.m, "hifo", since=parse_ts("2026-12-14T22:50:00-06:00"))
        self.assertEqual(self.gain(e), D(40000))  # March sale predates the order, so FIFO
        e, _ = go(self.m, "hifo", since=parse_ts("2026-01-01T00:00:00Z"))
        self.assertEqual(self.gain(e), D(-20000))

    def test_lifo_sells_newest(self):
        e, _ = go(self.m, "lifo")
        self.assertEqual(self.gain(e), D(10000))

    def test_wallets_are_separate(self):
        # The $100k lot sits on Ledger, so a Coinbase sale cannot use it (per-wallet rule).
        self.m.ins[1] = buy("b2", "2025-06-01T00:00:00Z", D(1), D(100000), wallet="Ledger:BTC")
        e, _ = go(self.m, "hifo")
        self.assertEqual(self.gain(e), D(10000))

    def test_transfer_moves_lots_and_fee(self):
        m = ManualSet()
        m.ins.append(buy("b1", "2026-01-01T00:00:00Z", D(1), D(50000)))
        m.intras.append(IntraRow("t1", "2026-01-05T00:00:00Z", "BTC", "Coinbase", "me", "", "", D(60000), D("1"), None))
        m.intras.append(IntraRow("t1r", "2026-01-05T00:30:00Z", "BTC", "", "", "Ledger:BTC", "me", D(60000), None,
                                 D("0.999")))
        m.outs.append(sell("s1", "2026-04-01T00:00:00Z", D("0.999"), D(59940), wallet="Ledger:BTC"))
        e, _ = go(m, "fifo")
        fee = [r for r in e.realized if r["type"] == "TRANSFER FEE"]
        self.assertEqual(len(fee), 1)
        self.assertEqual(fee[0]["proceeds"], D(60))   # 0.001 BTC at $60k
        self.assertEqual(fee[0]["basis"], D(50))      # 0.001 of a $50k coin
        sale = [r for r in e.realized if r["type"] == "SELL"][0]
        self.assertEqual(sale["basis"], D("49950"))
        self.assertFalse(e.review)

    def test_carry_fee_keeps_basis(self):
        m = ManualSet()
        m.ins.append(buy("b1", "2026-01-01T00:00:00Z", D(1), D(50000)))
        m.intras.append(IntraRow("t1", "2026-01-05T00:00:00Z", "BTC", "Coinbase", "me", "Ledger:BTC", "me", D(60000),
                                 D("1"), D("0.999")))
        e, _ = go(m, "fifo", fee="carry")
        self.assertEqual(e.realized, [])
        self.assertEqual(e.lots[("Ledger:BTC", "BTC")][0].cost, D(50000))

    def test_unmatched_receive_flagged(self):
        m = ManualSet()
        m.intras.append(IntraRow("r1", "2026-01-05T00:00:00Z", "ETH", "", "", "Ledger:ETH", "me", D(3000), None, D(2)))
        e, _ = go(m)
        self.assertTrue(any("ZERO basis" in line for line in e.review))

    def test_oversell_flagged(self):
        m = ManualSet()
        m.outs.append(sell("s1", "2026-03-01T00:00:00Z", D(1), D(80000)))
        e, _ = go(m)
        self.assertTrue(e.realized[0]["missing_basis"])
        self.assertTrue(e.review)

    def test_harvest_file(self):
        m = ManualSet()
        m.ins += [buy("b1", "2026-01-01T00:00:00Z", D(1), D(100000)),
                  buy("b2", "2026-02-01T00:00:00Z", D(1), D(50000))]
        _, out = go(m, "hifo", prices=["BTC=60000"])
        with open(out / "harvest.csv", newline="") as h:
            rows = list(csv.DictReader(h))
        self.assertEqual(rows[0]["unit_cost"], "100000.00")
        self.assertEqual(rows[0]["best_qty_to_sell"], "1")
        self.assertEqual(rows[0]["best_loss"], "-40000.00")


class CoinbaseConverterTests(unittest.TestCase):
    def test_convert_and_buy(self):
        tmp = Path(tempfile.mkdtemp())
        src = tmp / "cb.csv"
        src.write_text(
            "Transactions\nUser,x\n\n"
            "ID,Timestamp,Transaction Type,Asset,Quantity Transacted,Price Currency,Price at Transaction,"
            "Subtotal,Total (inclusive of fees and/or spread),Fees and/or Spread,Notes\n"
            "a1,2026-01-02 10:00:00 UTC,Buy,BTC,0.5,USD,$40000.00,$20000.00,$20100.00,$100.00,Bought\n"
            "a2,2026-02-02 10:00:00 UTC,Convert,BTC,0.1,USD,$50000.00,$5000.00,$5050.00,$50.00,"
            "Converted 0.1 BTC to 2 ETH\n", encoding="utf-8")
        manual = cb_convert(src, "me")
        types = sorted((r.transaction_type, r.asset) for r in manual.ins)
        self.assertIn(("BUY", "BTC"), types)
        self.assertIn(("BUY", "ETH"), types)
        self.assertEqual([o.asset for o in manual.outs], ["BTC"])


if __name__ == "__main__":
    unittest.main()
