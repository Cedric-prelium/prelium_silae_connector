from __future__ import annotations

from odoo.tests import tagged
from odoo.tests.common import BaseCase

from ..services import SilaeApiError, SilaeAuthError, SilaeClient, SilaeServerError, mask_sensitive
from .fake_http import TOKEN_OK, FakeResponse, FakeSession

DOSSIERS = {'listeDossiers': [{'numero': '0001', 'raisonSociale': 'BIG'}]}


def make_client(session: FakeSession, **kw) -> tuple[SilaeClient, list[float]]:
    sleeps: list[float] = []
    client = SilaeClient(
        api_url='http://mock/', token_url='http://auth/token',
        client_id='id', client_secret='secret', scope='scope', subscription_key='key',
        session=session, sleep=sleeps.append, **kw,
    )
    return client, sleeps


@tagged('post_install', '-at_install', 'silae')
class TestSilaeClient(BaseCase):

    def test_headers_and_url(self) -> None:
        session = FakeSession([TOKEN_OK], [FakeResponse(200, DOSSIERS)])
        client, _ = make_client(session)
        self.assertEqual(client.liste_dossiers(), DOSSIERS['listeDossiers'])
        call = session.api_calls[0]
        self.assertEqual(call['url'], 'http://mock/v1/InfosTechniquesDossiers/ListeDossiers')
        self.assertEqual(call['headers']['Authorization'], 'Bearer tok')
        self.assertEqual(call['headers']['Ocp-Apim-Subscription-Key'], 'key')
        self.assertEqual(session.token_calls[0]['data']['grant_type'], 'client_credentials')

    def test_token_is_cached(self) -> None:
        session = FakeSession([TOKEN_OK], [FakeResponse(200, DOSSIERS)] * 2)
        client, _ = make_client(session)
        client.liste_dossiers()
        client.liste_dossiers()
        self.assertEqual(len(session.token_calls), 1)

    def test_401_refreshes_token_once(self) -> None:
        session = FakeSession([TOKEN_OK, TOKEN_OK], [FakeResponse(401), FakeResponse(200, DOSSIERS)])
        client, _ = make_client(session)
        client.liste_dossiers()
        self.assertEqual(len(session.token_calls), 2)

    def test_persistent_401_raises_auth_error(self) -> None:
        session = FakeSession([TOKEN_OK, TOKEN_OK], [FakeResponse(401), FakeResponse(401)])
        client, _ = make_client(session)
        with self.assertRaises(SilaeAuthError):
            client.liste_dossiers()

    def test_5xx_retried_with_backoff(self) -> None:
        session = FakeSession([TOKEN_OK], [FakeResponse(503), FakeResponse(500), FakeResponse(200, DOSSIERS)])
        client, sleeps = make_client(session)
        client.liste_dossiers()
        self.assertEqual(sleeps, [2, 10])

    def test_5xx_exhausted_raises_server_error(self) -> None:
        session = FakeSession([TOKEN_OK], [FakeResponse(500)] * 4)
        client, _ = make_client(session)
        with self.assertRaises(SilaeServerError):
            client.liste_dossiers()

    def test_400_parses_api_errors(self) -> None:
        body = {
            'errors': [{'code': 'DOSSIER', 'message': 'Dossier inconnu'}],
            'recoverable': False,
            'source': 'Api',
        }
        session = FakeSession([TOKEN_OK], [FakeResponse(400, body)])
        client, sleeps = make_client(session)
        with self.assertRaises(SilaeApiError) as ctx:
            client.liste_dossiers()
        self.assertEqual(sleeps, [], "Pas de retry sur une erreur métier")
        self.assertTrue(ctx.exception.is_configuration_error)
        self.assertIn('Dossier inconnu', str(ctx.exception))

    def test_mask_sensitive(self) -> None:
        data = {'salaries': [{'matriculeSalarie': '42', 'numeroSecuriteSociale': '1850...', 'iBan': 'FR76'}]}
        masked = mask_sensitive(data)['salaries'][0]
        self.assertEqual(masked['matriculeSalarie'], '42')
        self.assertEqual(masked['numeroSecuriteSociale'], '***')
        self.assertEqual(masked['iBan'], '***')
