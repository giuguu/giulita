"""Separación de reservas pendientes y archivadas en app.py."""

import ast
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_split():
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    body = [
        node for node in tree.body
        if getattr(node, "name", None) == "split_reservations"
    ]
    ns = {"date": date}
    exec(compile(ast.Module(body, []), "app.py", "exec"), ns)
    return ns["split_reservations"]


class ReservationArchiveTests(unittest.TestCase):
    def test_splits_by_check_out(self):
        rows = [
            {"id": 1, "check_out": "2026-10-11"},
            {"id": 2, "check_out": "2026-12-15"},  # salió ayer
            {"id": 3, "check_out": "2026-12-16"},  # sale hoy
            {"id": 4, "check_out": "2027-01-03"},
        ]
        pending, archived = load_split()(rows, date(2026, 12, 16))
        self.assertEqual([r["id"] for r in pending], [3, 4])
        self.assertEqual([r["id"] for r in archived], [2, 1])


if __name__ == "__main__":
    unittest.main()
