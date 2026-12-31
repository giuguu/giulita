"""Cálculos de comisión y saldo de la cuenta (sin base de datos)."""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cuenta  # noqa: E402

TODAY = date(2026, 12, 31)
OPENING = {"opening_date": date(2026, 12, 1), "amount": 0, "commission_included": 0}


def mov(source, amount, day, method="Transferencia", id=1):
    return {"id": id, "source": source, "amount": amount,
            "moved_on": date(2026, 12, day), "method": method, "detail": ""}


def liq(paid_day=None, commission=10000, net=70000, status="Emitida", method="Transferencia"):
    return {"status": status, "commission_amount": commission, "owner_net": net,
            "owner_payment_id": 1 if paid_day else None, "method": method if paid_day else None,
            "paid_on": date(2026, 12, paid_day) if paid_day else None}


class BalanceTests(unittest.TestCase):
    def test_paying_owner_leaves_commission_in_balance(self):
        result = cuenta.account_balance(
            OPENING, [mov("dueno", -70000, 11), mov("huesped", 100000, 10)], TODAY)
        self.assertEqual(result["balance"], 30000)
        self.assertEqual([r["balance"] for r in result["rows"]], [100000, 30000])
        self.assertEqual(cuenta.commission_summary([liq(11)], [], OPENING)["available"], 10000)

    def test_only_bank_methods_count(self):
        movements = [
            mov("huesped", 1, 5), mov("huesped", 2, 5, "Depósito"),
            mov("huesped", 4, 5, "Efectivo"), mov("huesped", 8, 5, "Tarjeta"),
            mov("huesped", 16, 5, "Migrado"), mov("dueno", -32, 5, "Efectivo"),
            mov("dueno", -64, 5, cuenta.PRIOR_METHOD), mov("aseo", -128, 5, "Otro"),
            mov("ingreso", 256, 5, ""), mov("gasto", -512, 5, ""),
        ]
        result = cuenta.account_balance(OPENING, movements, TODAY)
        self.assertEqual(result["balance"], 1 + 2 + 256 - 512)
        self.assertEqual(len(result["skipped"]), 6)

    def test_period_starts_after_opening_day_and_ends_today(self):
        opening = dict(OPENING, amount=500)
        movements = [mov("huesped", 1, 1), mov("huesped", 10, 2), mov("huesped", 100, 21)]
        self.assertEqual(
            cuenta.account_balance(opening, movements, date(2026, 12, 20))["balance"], 510)


class CommissionTests(unittest.TestCase):
    def test_summary(self):
        opening = dict(OPENING, amount=50000, commission_included=5000)
        items = [liq(1), liq(10), liq(12, method=cuenta.PRIOR_METHOD), liq(),
                 liq(status="Anulada")]
        withdrawals = [{"amount": 3000, "moved_on": date(2026, 12, 1)},
                       {"amount": 4000, "moved_on": date(2026, 12, 15)}]
        self.assertEqual(cuenta.commission_summary(items, withdrawals, opening), {
            "earned": 30000, "upcoming": 10000, "owed": 70000,
            "withdrawn": 7000, "available": 5000 + 10000 - 4000,
        })

    def test_available_needs_opening(self):
        self.assertIsNone(cuenta.commission_summary([liq(10)], [])["available"])


if __name__ == "__main__":
    unittest.main()
