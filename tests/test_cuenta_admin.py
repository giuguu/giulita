"""Anulación de pagos en pantalla, con datos en memoria (sin base de datos)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import aseo  # noqa: E402
import cuenta  # noqa: E402


def page():
    import contextlib
    import cuenta_admin
    item = {"id": 1, "status": "Emitida", "owner_payment_id": 9, "method": "Transferencia",
            "paid_on": "2027-01-01", "payment_items": 1, "payment_amount": 1000}
    for section in ("pend", "hist"):  # la misma liquidación puede salir dos veces
        cuenta_admin.liquidation_payment(lambda: contextlib.nullcontext(None), item, section)


class VoidPaymentTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def void(conn, payment_id, reason):
            if not reason.strip():
                raise cuenta.AseoError("Indica el motivo de la anulación.")
            self.calls.append((payment_id, reason))

        patcher = mock.patch.object(cuenta, "void_owner_payment", void)
        patcher.start()
        self.addCleanup(patcher.stop)

    def submit(self, reason=""):
        at = AppTest.from_function(page, default_timeout=30).run()
        if reason:
            at.text_input(key="liq_void_reason_hist_1").set_value(reason)
        at.button(key="liq_void_hist_1").click().run()
        self.assertEqual([e.value for e in at.exception], [])
        return [e.value for e in at.error]

    def test_missing_reason_shows_a_message(self):
        self.assertEqual(self.submit(), ["Indica el motivo de la anulación."])
        self.assertEqual(self.calls, [])

    def test_reason_voids_once(self):
        self.assertEqual(self.submit("Me equivoqué"), [])
        self.assertEqual(self.calls, [(9, "Me equivoqué")])

    def test_message_survives_a_partial_reload(self):
        # Streamlit puede recargar aseo.py y dejar cuenta.py con la clase anterior.
        with mock.patch.object(aseo, "AseoError", type("AseoError", (ValueError,), {})):
            self.assertIsNot(aseo.AseoError, cuenta.AseoError)
            self.assertEqual(self.submit(), ["Indica el motivo de la anulación."])


if __name__ == "__main__":
    unittest.main()
