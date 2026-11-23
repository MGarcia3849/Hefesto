"""Regresión 2026-11-21: una respuesta rechazada por Telegram no debe reprocesar los mismos updates."""

from __future__ import annotations

import urllib.error
from unittest import mock

from hefesto import telegram
from tests.helpers import HefestoTestCase
from tests.test_telegram import FakeTransport, OWNER, message


class RejectingTransport(FakeTransport):
    def __call__(self, method: str, params: dict) -> dict:
        if method == "sendMessage":
            self.calls.append((method, dict(params)))
            raise telegram.TelegramRejected("Telegram rechazó sendMessage (HTTP 400).")
        return super().__call__(method, params)


class ReviewVerbTests(HefestoTestCase):
    def test_review_and_investigate_requests_are_work(self) -> None:
        from hefesto import telegram_intent
        for text in ("Quiero un revíselo visual de toda la app",
                     "mira a ver por qué el modo tablero tarda tanto en actualizar",
                     "analiza el rendimiento", "investiga por qué se queda pillado", "optimiza la carga"):
            with self.subTest(text=text):
                self.assertTrue(telegram_intent.has_work_verb(text))
        for text in ("Hola", "¿qué tal?", "gracias", "qué es esto", "¿cómo va la revisión?",
                     "el análisis está listo", "¿qué tal la investigación?", "la optimización", "mirador"):
            with self.subTest(text=text):
                self.assertFalse(telegram_intent.has_work_verb(text))


class RejectedReplyTests(HefestoTestCase):
    def test_rejected_reply_still_advances_offset_and_never_loops(self) -> None:
        transport = RejectingTransport([message("hola", update_id=7), message("hola", update_id=8)])
        gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), rate_per_minute=100), transport)
        with mock.patch.object(gateway, "handle", side_effect=lambda u: transport("sendMessage", {"text": "x"})):
            offset = gateway.poll_once(None)
            self.assertEqual(offset, 9)
            self.assertEqual(gateway.poll_once(offset), offset)
        self.assertEqual(len([c for c in transport.calls if c[0] == "sendMessage"]), 2)

    def test_backlog_older_than_ten_minutes_is_skipped_but_offset_advances(self) -> None:
        old = message("dale", update_id=20)
        old["message"]["date"] = 1_000
        fresh = message("hola", update_id=21)
        transport = FakeTransport([old, fresh])
        gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), rate_per_minute=100), transport)
        gateway._started_wall = 1_000 + telegram.STALE_SECONDS + 5
        handled = []
        with mock.patch.object(gateway, "handle", side_effect=handled.append):
            self.assertEqual(gateway.poll_once(None), 22)
        self.assertEqual([u["update_id"] for u in handled], [21])
        # Un clic en un botón de una propuesta antigua (sin caducidad) se atiende siempre.
        click = {"update_id": 30, "callback_query": {"id": "c", "from": {"id": OWNER}, "data": "ok:abc",
                                                      "message": {"message_id": 1, "date": 1_000,
                                                                  "chat": {"id": OWNER, "type": "private"}}}}
        transport.updates = [click]
        handled.clear()
        with mock.patch.object(gateway, "handle", side_effect=handled.append):
            self.assertEqual(gateway.poll_once(22), 31)
        self.assertEqual([u["update_id"] for u in handled], [30])

    def test_http_error_is_a_rejection_not_a_network_failure(self) -> None:
        token = "123456:" + "A" * 35
        call = telegram.https_transport(token)
        error = urllib.error.HTTPError("https://x", 400, "Bad Request", {}, None)
        with mock.patch.object(telegram.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(telegram.TelegramRejected) as ctx:
                call("sendMessage", {"chat_id": 1, "text": "x"})
        self.assertNotIn(token, str(ctx.exception))
        self.assertIn("HTTP 400", str(ctx.exception))
