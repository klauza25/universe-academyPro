"""Portefeuille du formateur : 30 % par étudiant et demande de paiement."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from core.models import (
    CashTransaction, Course, CourseSession, Enrollment, Notification, Payment,
    RoleKey, TrainerPayoutRequest,
)
from core.tests.base import BusinessTestBase
from core.utils import solde_formateur


class PortefeuilleFormateurTests(BusinessTestBase):
    def paiement(self, montant, enrollment=None, cle='portefeuille'):
        return Payment.objects.create(
            enrollment=enrollment or self.enrollment,
            amount=montant,
            currency='XAF',
            method=Payment.Method.CASH,
            status=Payment.Status.COMPLETED,
            submission_key=cle,
            paid_at=timezone.now(),
        )

    def financer(self, montant=1000000):
        CashTransaction.objects.create(
            tx_type=CashTransaction.Type.IN, category=self.income_category,
            label='Financement du test', amount=montant, account=self.cash,
            status=CashTransaction.Status.VALIDATED, created_by=self.assistant,
        )

    def test_30_pourcent_de_plusieurs_groupes_et_paiement_tardif(self):
        # Un second groupe (Excel avancé) confié au même formateur.
        cours = Course.objects.create(
            title='Excel avancé', domain='Informatique',
            description='', duration_months=3, fee_amount=60000,
        )
        session2 = CourseSession.objects.create(
            course=cours, starts_at=self.today - timedelta(days=5),
            ends_at=self.today + timedelta(days=60),
            status=CourseSession.Status.ACTIVE,
        )
        session2.formateurs.add(self.formateur)
        etudiant2 = self.make_user(RoleKey.ETUDIANT, 'deuxieme@test.local')
        dossier2 = Enrollment.objects.create(
            student=etudiant2, session=session2,
            status=Enrollment.Status.ACTIVE, start_date=self.today,
            tariff_amount=60000, net_amount=60000,
        )
        self.paiement(20000, cle='portefeuille-1')
        self.assertEqual(solde_formateur(self.formateur)['disponible'], 6000)

        # Paiement tardif d'un autre étudiant : le revenu monte à l'encaissement.
        self.paiement(20000, enrollment=dossier2, cle='portefeuille-2')
        solde = solde_formateur(self.formateur)
        self.assertEqual(solde['payments_total'], 40000)
        self.assertEqual(solde['disponible'], 12000)

    def test_demande_de_paiement_reserve_le_solde_et_bloque_le_double_retrait(self):
        self.paiement(20000, cle='portefeuille-double')
        client = self.client_for(self.formateur)
        url = reverse('core:dashboard:trainer-wallet')
        self.assertContains(client.get(url), 'Demander le paiement de mon salaire')

        # Montant supérieur au solde refusé.
        reponse = client.post(url, {'amount': '7000', 'note': 'Trop'})
        self.assertEqual(reponse.status_code, 200)
        self.assertFalse(TrainerPayoutRequest.objects.exists())

        reponse = client.post(url, {'amount': '6000', 'note': 'Mensualité'})
        self.assertRedirects(reponse, url)
        demande = TrainerPayoutRequest.objects.get()
        self.assertEqual(demande.status, TrainerPayoutRequest.Status.PENDING)
        self.assertEqual(solde_formateur(self.formateur)['disponible'], 0)

        # Une seconde demande ne peut pas reprendre le même solde.
        client.post(url, {'amount': '6000'})
        self.assertEqual(TrainerPayoutRequest.objects.count(), 1)
        self.assertTrue(Notification.objects.filter(
            user=self.direction,
            notification_type=Notification.Type.GENERAL,
        ).exists())

    def test_traitement_direction_approuve_puis_paie_en_caisse(self):
        self.paiement(20000, cle='portefeuille-paiement')
        self.financer()
        self.client_for(self.formateur).post(
            reverse('core:dashboard:trainer-wallet'), {'amount': '6000'})

        demande = TrainerPayoutRequest.objects.get()
        direction = self.client_for(self.direction)
        liste = reverse('core:dashboard:payout-requests')
        self.assertContains(direction.get(liste), 'Demandes de paiement de salaire')

        action = reverse('core:dashboard:payout-request-action', args=[demande.pk])
        self.assertRedirects(
            direction.post(action, {'action': 'approve'}), liste,
            fetch_redirect_response=False)
        demande.refresh_from_db()
        self.assertEqual(demande.status, TrainerPayoutRequest.Status.APPROVED)

        self.assertRedirects(
            direction.post(action, {'action': 'pay', 'account': str(self.cash.pk)}),
            liste, fetch_redirect_response=False)
        demande.refresh_from_db()
        self.assertEqual(demande.status, TrainerPayoutRequest.Status.PAID)
        self.assertIsNotNone(demande.transaction)
        self.assertEqual(demande.transaction.tx_type, CashTransaction.Type.OUT)
        self.assertEqual(demande.transaction.amount, 6000)
        self.assertEqual(demande.transaction.category.name,
                         'Paiements des formateurs')
        self.assertEqual(solde_formateur(self.formateur)['disponible'], 0)
        self.assertTrue(Notification.objects.filter(
            user=self.formateur, title='Salaire payé').exists())

    def test_refus_libre_le_solde(self):
        self.paiement(20000, cle='portefeuille-refus')
        self.client_for(self.formateur).post(
            reverse('core:dashboard:trainer-wallet'), {'amount': '6000'})
        demande = TrainerPayoutRequest.objects.get()
        self.client_for(self.direction).post(
            reverse('core:dashboard:payout-request-action', args=[demande.pk]),
            {'action': 'reject', 'note': 'Vérification en cours'})
        demande.refresh_from_db()
        self.assertEqual(demande.status, TrainerPayoutRequest.Status.REJECTED)
        self.assertEqual(solde_formateur(self.formateur)['disponible'], 6000)

    def test_acces_reserve_aux_roles_autorises(self):
        self.assertEqual(
            self.client_for(self.etudiant).get(
                reverse('core:dashboard:trainer-wallet')).status_code,
            403,
        )
        self.assertEqual(
            self.client_for(self.formateur).get(
                reverse('core:dashboard:payout-requests')).status_code,
            403,
        )
