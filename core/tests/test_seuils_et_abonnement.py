"""Tests des catégories éditables, du verrou d'abonnement et des alertes de seuils."""
from datetime import timedelta

from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.alertes import evaluer_alertes
from core.feuille_import import CATEGORIES_DEPENSES
from core.models import (
    AlertState, AlertThreshold, Notification, SubscriptionGate,
    TransactionCategory,
)
from core.tests.base import BusinessTestBase, TEST_PASSWORD


class CategorieLoyerTests(BusinessTestBase):
    def test_loyer_cree_et_declare_dans_l_import(self):
        categorie = TransactionCategory.objects.get(name='Loyer')
        self.assertEqual(categorie.direction, TransactionCategory.Direction.OUT)
        self.assertTrue(categorie.active)
        mapping = dict(CATEGORIES_DEPENSES)
        self.assertEqual(mapping[('loyer',)], 'Loyer')

    def test_categories_sont_renommables(self):
        self.client.force_login(self.admin)
        categorie = TransactionCategory.objects.get(name='Loyer')
        url = reverse('core:dashboard:category-update', args=[categorie.pk])
        reponse = self.client.post(url, {'name': 'Loyer et charges locatives'})
        self.assertEqual(reponse.status_code, 302)
        categorie.refresh_from_db()
        self.assertEqual(categorie.name, 'Loyer et charges locatives')


@override_settings(ABONNEMENT_OWNER_EMAIL='proprietaire@test.local')
class VerrouAbonnementTests(BusinessTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.proprietaire = cls.make_user(
            'SUPER_ADMIN', 'proprietaire@test.local')
        SubscriptionGate.objects.update_or_create(pk=1, defaults={'active': True})

    def test_proprietaire_seul_accede_au_controle(self):
        url = reverse('core:dashboard:controle-abonnement')
        self.client.force_login(self.proprietaire)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_blocage_et_deblocage(self):
        self.client.force_login(self.proprietaire)
        url = reverse('core:dashboard:controle-abonnement')
        reponse = self.client.post(
            url, {'action': 'block', 'reason': 'Abonnement expiré'})
        self.assertEqual(reponse.status_code, 302)
        gate = SubscriptionGate.courant()
        self.assertFalse(gate.active)
        self.assertEqual(gate.reason, 'Abonnement expiré')

        # Le propriétaire garde l'accès, les autres sont redirigés.
        self.assertEqual(self.client.get(
            reverse('core:dashboard:admin-dashboard')).status_code, 200)
        self.client.force_login(self.admin)
        reponse = self.client.get(reverse('core:dashboard:admin-dashboard'))
        self.assertRedirects(reponse, reverse('core:abonnement-suspendu'))
        reponse_ajax = self.client.get(
            reverse('core:dashboard:admin-dashboard'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(reponse_ajax.status_code, 403)
        self.assertTrue(reponse_ajax.json()['blocked'])

        self.client.force_login(self.proprietaire)
        self.client.post(url, {'action': 'unblock'})
        self.assertTrue(SubscriptionGate.courant().active)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(
            reverse('core:dashboard:admin-dashboard')).status_code, 200)


class ConfigurationProprietaireTests(BusinessTestBase):
    def test_adresse_proprietaire_par_defaut(self):
        self.assertEqual(settings.ABONNEMENT_OWNER_EMAIL,
                         'japhetsamba52@gmail.com')


class AlertesSeuilsTests(BusinessTestBase):
    def test_alerte_impayes_mois_courant_et_non_repetition(self):
        today = timezone.localdate()
        seuil = AlertThreshold.objects.get(key='impayes_mois_courant')
        seuil.seuil = 0
        seuil.save(update_fields=['seuil'])

        actives = evaluer_alertes()
        self.assertIn('impayes_mois_courant', [a['threshold'].key for a in actives])
        notifs = Notification.objects.filter(
            notification_type=Notification.Type.ALERT_SEUIL)
        self.assertTrue(notifs.exists())
        self.assertTrue(notifs.filter(user=self.admin).exists())
        self.assertTrue(notifs.filter(user=self.direction).exists())
        self.assertFalse(notifs.filter(user=self.etudiant).exists())
        nb_crees = notifs.count()

        # Un second passage ne doit pas recréer la même alerte.
        evaluer_alertes()
        self.assertEqual(
            Notification.objects.filter(
                notification_type=Notification.Type.ALERT_SEUIL).count(),
            nb_crees,
        )

        # Régler le seuil au-dessus de la valeur éteint l'alerte.
        seuil.seuil = 1000
        seuil.save(update_fields=['seuil'])
        evaluer_alertes()
        etat = AlertState.objects.get(threshold=seuil)
        self.assertFalse(etat.en_alerte)

    def test_ecran_alertes_reserve_aux_responsables(self):
        url = reverse('core:dashboard:alertes-seuils')
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(url), 'Alertes de seuils')
        self.client.force_login(self.etudiant)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_modification_du_seuil(self):
        seuil = AlertThreshold.objects.get(key='retards_formateurs')
        self.client.force_login(self.admin)
        url = reverse('core:dashboard:seuil-modifier', args=[seuil.pk])
        reponse = self.client.post(url, {'seuil': '5', 'active': 'on'})
        self.assertEqual(reponse.status_code, 302)
        seuil.refresh_from_db()
        self.assertEqual(seuil.seuil, 5)
        self.assertTrue(seuil.active)
