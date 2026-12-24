"""Lien de création de compte envoyé aux étudiants inscrits."""
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.models import AuditLog, User
from core.tests.base import BusinessTestBase, TEST_PASSWORD
from core.views_auth import lien_activation_compte


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class ActivationCompteTests(BusinessTestBase):
    def setUp(self):
        self.client = self.client_for(self.secretaire)

    def _creer_etudiant(self, email='invite@test.local'):
        reponse = self.client.post(reverse('core:dashboard:student-create'), {
            'first_name': 'Aline', 'last_name': 'Invitée',
            'email': email, 'phone': '+242060000999',
            'session': self.session.pk,
        })
        self.assertEqual(reponse.status_code, 302)
        return User.objects.get(email=email)

    def test_envoi_du_lien_par_email_et_activation_unique(self):
        etudiant = self._creer_etudiant()
        self.assertFalse(etudiant.has_usable_password())

        url_envoi = reverse(
            'core:dashboard:envoyer-lien-compte', args=[etudiant.pk])
        reponse = self.client.post(url_envoi)
        self.assertRedirects(
            reponse,
            reverse('core:dashboard:student-detail', args=[etudiant.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(len(mail.outbox), 1)
        lien = lien_activation_compte(etudiant)
        self.assertIn(lien, mail.outbox[0].body)
        self.assertTrue(AuditLog.objects.filter(
            action='STUDENT_ACTIVATION_LINK_SENT', entity_id=str(etudiant.pk)
        ).exists())

        # L'étudiant ouvre le lien et choisit son mot de passe.
        public = self.client_class()
        get = public.get(lien)
        self.assertEqual(get.status_code, 200)
        self.assertContains(get, 'Créez votre mot de passe')
        post = public.post(lien, {
            'new_password1': TEST_PASSWORD,
            'new_password2': TEST_PASSWORD,
        })
        self.assertRedirects(post, reverse('core:login'))
        etudiant.refresh_from_db()
        self.assertTrue(etudiant.has_usable_password())
        self.assertTrue(etudiant.check_password(TEST_PASSWORD))

        # Le lien à usage unique ne fonctionne plus une fois le mot de passe posé.
        self.assertEqual(public.get(lien).status_code, 400)

    def test_lien_invalide_est_refuse(self):
        etudiant = self._creer_etudiant(email='autre@test.local')
        mauvais = reverse('core:activation-compte', kwargs={
            'uidb64': urlsafe_base64_encode(force_bytes(etudiant.pk)),
            'token': 'jeton-invalide',
        })
        self.assertEqual(self.client_class().get(mauvais).status_code, 400)
