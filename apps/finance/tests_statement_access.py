"""
Who may make the investor statement (14 Dec 2026): the owner, for any
branch; an account with can_make_statement (Khofi's Branch Manager account
in the desktop app), for its own branch only; nobody else.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser
from apps.organization.models import Branch

URL = '/api/v1/finance/branch-statement/?date_from=2026-01-01&date_to=2026-12-13'


class StatementAccessTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.home = Branch.objects.create(name='Stmt Westland', code='STWL', address='x')
        cls.other = Branch.objects.create(name='Stmt Madina', code='STMD', address='y')

        def person(code, **extra):
            return CustomUser.objects.create(employee_id=f'ST-{code}', first_name=code, last_name='Test',
                                             email=f'st-{code.lower()}@test.local', employment_status='ACTIVE',
                                             is_active=True, branch=cls.home, **extra)
        cls.owner = person('OWN', is_business_owner=True)
        cls.allowed = person('BM1', can_make_statement=True)
        cls.plain = person('BM2')

    def get(self, user, extra=''):
        client = APIClient()
        client.force_authenticate(user)
        return client.get(URL + extra)

    def test_the_owner_makes_it_for_any_branch(self):
        own = self.get(self.owner)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(own['Content-Type'], 'application/pdf')
        self.assertIn('STWL-statement', own['Content-Disposition'])
        other = self.get(self.owner, f'&branch={self.other.pk}')
        self.assertEqual(other.status_code, 200)
        self.assertIn('STMD-statement', other['Content-Disposition'])
        self.assertEqual(self.get(self.owner, '&branch=999999').status_code, 404)

    def test_an_account_let_make_it_gets_its_own_branch_only(self):
        res = self.get(self.allowed, f'&branch={self.other.pk}')
        self.assertEqual(res.status_code, 200)
        self.assertIn('STWL-statement', res['Content-Disposition'])

    def test_anyone_else_is_refused(self):
        self.assertEqual(self.get(self.plain).status_code, 403)

    def test_the_switch_shows_the_tab_but_does_not_make_them_the_owner(self):
        client = APIClient()
        client.force_authenticate(self.allowed)
        me = client.get('/api/v1/accounts/me/').data
        self.assertTrue(me['can_make_statement'])
        self.assertFalse(me['can_generate_branch_statement'])     # the web's owner mark: not sent to the Eye
        client.force_authenticate(self.plain)
        self.assertFalse(client.get('/api/v1/accounts/me/').data['can_make_statement'])
