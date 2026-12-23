"""Liste des paiements étudiants regroupés par formation."""
from django.urls import reverse

from core.models import Payment
from core.tests.base import BusinessTestBase


class PaiementsParFormationTests(BusinessTestBase):
    def setUp(self):
        super().setUp()
        self.url = reverse('core:dashboard:payments-by-course')
        self.client_assistant = self.client_for(self.assistant)

    def test_liste_les_paiements_par_formation(self):
        Payment.objects.create(
            enrollment=self.enrollment,
            amount=20000,
            method=Payment.Method.CASH,
            status=Payment.Status.COMPLETED,
            motif=Payment.Motif.MONTHLY,
            period_year=2026,
            period_month=11,
            recorded_by=self.assistant,
        )
        response = self.client_assistant.get(self.url)
        self.assertEqual(response.status_code, 200)
        titres = [g['course'].title for g in response.context['groupes']]
        self.assertIn(self.course.title, titres)
        groupe = next(
            g for g in response.context['groupes']
            if g['course'].pk == self.course.pk
        )
        self.assertEqual(groupe['regle'], 20000)
        self.assertEqual(len(groupe['paiements']), 1)
        self.assertContains(response, self.etudiant.display_label)

    def test_filtre_par_formation_et_export_csv(self):
        Payment.objects.create(
            enrollment=self.enrollment,
            amount=20000,
            method=Payment.Method.CASH,
            status=Payment.Status.COMPLETED,
            motif=Payment.Motif.MONTHLY,
            period_year=2026,
            period_month=11,
            recorded_by=self.assistant,
        )
        response = self.client_assistant.get(
            f'{self.url}?course={self.course.pk}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['groupes']), 1)

        csv = self.client_assistant.get(f'{self.url}?export=csv')
        self.assertEqual(csv.status_code, 200)
        self.assertIn('text/csv', csv['Content-Type'])
        self.assertIn(self.course.title, csv.content.decode('utf-8'))

    def test_reserve_aux_roles_finance(self):
        self.assertEqual(self.client_for(self.peda).get(self.url).status_code, 403)
