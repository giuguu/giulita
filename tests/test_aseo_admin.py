"""Tarjetas del panel de aseos, con datos en memoria (sin base de datos)."""

import re
import sys
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def page():
    import contextlib
    from datetime import date, timedelta
    from unittest import mock
    import aseo
    import aseo_admin
    day = aseo.today_cl() + timedelta(days=5)
    base = {"condo_name": "Edificio", "department_name": "101", "price": 20000, "slots": 1,
            "approved_count": 0, "pending_count": 0, "active_workers": None,
            "status": "disponible", "prev_check_out": None, "next_check_in_time": "15:00",
            "prev_check_out_time": None, "service_date_manual": False}
    rows = [
        {**base, "id": 1, "service_date": day, "next_check_in": day},
        # Sin reserva próxima y con fecha anterior a la llegada: no hay hora límite.
        {**base, "id": 2, "service_date": day, "next_check_in": None},
        {**base, "id": 3, "service_date": day, "next_check_in": day + timedelta(days=1)},
    ]
    aseo_admin._CTX.update(db=lambda: contextlib.nullcontext(None),
                           metric_grid=lambda *a, **k: None)
    with mock.patch.object(aseo, "list_requests", lambda *a, **k: rows):
        aseo_admin._requests_view()


class RequestCardTests(unittest.TestCase):
    def test_cards_never_show_html_as_code(self):
        at = AppTest.from_function(page, default_timeout=30).run()
        self.assertEqual([e.value for e in at.exception], [])
        cards = [m.value for m in at.markdown if "Llegan turistas" in m.value]
        self.assertEqual(len(cards), 3)
        for card in cards:
            # Una línea vacía corta el HTML y lo que sigue sale como código.
            self.assertIsNone(re.search(r"\n\s*\n", card.strip()))


if __name__ == "__main__":
    unittest.main()
