from __future__ import annotations

from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from ..services import SilaeApiError, SilaeClient


@tagged('post_install', '-at_install', 'silae')
class TestSilaeBackend(TransactionCase):

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.backend = cls.env['silae.backend'].create({
            'name': 'Test',
            'client_id': 'id',
            'client_secret': 'secret',
            'subscription_key': 'key',
        })

    def test_connection_ok(self) -> None:
        with patch.object(SilaeClient, 'liste_dossiers', return_value=[{'numero': '1'}]):
            action = self.backend.action_test_connection()
        self.assertTrue(self.backend.last_test_ok)
        self.assertEqual(action['params']['type'], 'success')

    def test_connection_error(self) -> None:
        with patch.object(SilaeClient, 'liste_dossiers', side_effect=SilaeApiError(400, raw='boom')):
            action = self.backend.action_test_connection()
        self.assertFalse(self.backend.last_test_ok)
        self.assertIn('boom', self.backend.last_test_message)
        self.assertEqual(action['params']['type'], 'danger')

    def test_prod_requires_https(self) -> None:
        with self.assertRaises(Exception):
            self.backend.write({'environment': 'prod', 'api_url': 'http://insecure'})
