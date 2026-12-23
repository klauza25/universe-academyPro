"""Écran « Paiement » : étudiants actifs et statut du mois en cours."""
from django.utils import timezone
from django.urls import reverse

from core.models import AccountStatus, Enrollment, Payment
from core.tests.base import BusinessTestBase


class PaymentStudentsTests(BusinessTestBase):
    def setUp(self):
        super().setUp()
        self.url = reverse('core:dashboard:payment-students')
        self.client_assistant = self.client_for(self.assistant)
        self.today = timezone.localdate()

    def _payer(self, montant):
        return Payment.objects.create(
            enrollment=self.enrollment, amount=montant,
            method=Payment.Method.CASH, status=Payment.Status.COMPLETED,
            motif=Payment.Motif.MONTHLY,
            period_year=self.today.year, period_month=self.today.month,
            recorded_by=self.assistant,
        )

    def test_liste_les_etudiants_actifs_et_le_statut_du_mois(self):
        ligne = next(
            l for l in self.client_assistant.get(self.url).context['page']
            if l['student'].pk == self.etudiant.pk
        )
        self.assertEqual(ligne['statut'], 'impaye')
        self.assertGreater(ligne['attendu'], 0)
        self.assertEqual(ligne['paye'], 0)

    def test_badges_paye_et_partiel(self):
        attendu = self.enrollment.monthly_amount_due(
            self.today.year, self.today.month)
        self.assertGreater(attendu, 1)
        self._payer(attendu // 2)
        partiel = self.client_assistant.get(self.url)
        ligne = next(l for l in partiel.context['page']
                     if l['student'].pk == self.etudiant.pk)
        self.assertEqual(ligne['statut'], 'partiel')
        self.assertContains(partiel, 'ua-badge-amber')

        self._payer(attendu)
        paye = self.client_assistant.get(self.url)
        ligne = next(l for l in paye.context['page']
                     if l['student'].pk == self.etudiant.pk)
        self.assertEqual(ligne['statut'], 'paye')
        self.assertContains(paye, 'ua-badge-green')

    def test_filtre_par_formation_et_statut(self):
        response = self.client_assistant.get(
            f'{self.url}?course={self.course.pk}&etat=impaye')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(any(
            l['student'].pk == self.etudiant.pk
            for l in response.context['page']
        ))
        self.assertFalse(any(
            l['statut'] != 'impaye' for l in response.context['page']
        ))

    def test_etudiants_inactifs_exclus(self):
        self.etudiant.account_status = AccountStatus.SUSPENDED
        self.etudiant.save(update_fields=['account_status'])
        self.assertFalse(any(
            l['student'].pk == self.etudiant.pk
            for l in self.client_assistant.get(self.url).context['page']
        ))

    def test_reserve_aux_roles_finance(self):
        self.assertEqual(
            self.client_for(self.peda).get(self.url).status_code, 403)
