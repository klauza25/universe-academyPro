"""Le parcours « mot de passe oublié » passe par une vérification admin.

Ce que ces tests protègent :
- la page publique reste accessible depuis la connexion et ne révèle jamais
  si une adresse possède un compte ;
- une demande connue crée une demande en attente et notifie les administrateurs,
  sans envoyer de lien au demandeur ;
- un administrateur voit la fiche du demandeur et autorise ou refuse ;
- le lien signé ne fonctionne qu'après autorisation, une seule fois ;
- un refus, une expiration ou une demande déjà utilisée ferment la porte.
"""
from datetime import timedelta

from django.contrib.auth import authenticate
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Notification, PasswordResetRequest
from core.taches import tableau_des_files
from core.views_auth import lien_de_reinitialisation

from .base import BusinessTestBase, TEST_PASSWORD

NOUVEAU_MOT_DE_PASSE = 'NouveauPass2026!'


class DemandeMotDePasseMixin:
    def demander(self, email=None, note='', suivi=False):
        return self.client.post(
            reverse('core:password-reset'),
            {'email': email or self.etudiant.email, 'note': note},
            follow=suivi,
        )

    def derniere_demande(self):
        return PasswordResetRequest.objects.order_by('-requested_at').first()


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class MotDePasseOublieTests(DemandeMotDePasseMixin, BusinessTestBase):

    # -- Formulaire public ------------------------------------------------

    def test_la_connexion_propose_le_lien(self):
        response = self.client.get(reverse('core:login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('core:password-reset'))
        self.assertContains(response, 'Mot de passe oublié')

    def test_la_page_de_demande_est_publique(self):
        response = self.client.get(reverse('core:password-reset'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="email"')
        self.assertContains(response, 'name="note"')
        self.assertContains(response, 'Envoyer la demande')

    # -- Création de la demande ------------------------------------------

    def test_une_adresse_connue_cree_une_demande_et_notifie_les_admins(self):
        response = self.demander(note='Je suis l’étudiant du groupe A.')

        self.assertRedirects(response, reverse('core:password-reset-done'))
        demande = self.derniere_demande()
        self.assertIsNotNone(demande)
        self.assertEqual(demande.user, self.etudiant)
        self.assertEqual(demande.status, PasswordResetRequest.Status.PENDING)
        self.assertEqual(demande.note, 'Je suis l’étudiant du groupe A.')
        self.assertTrue(demande.ip_address)

        # Aucun e-mail n'est envoyé au demandeur : le lien n'existe pas encore.
        self.assertEqual(len(mail.outbox), 0)

        for admin in (self.super_admin, self.admin):
            notification = Notification.objects.get(
                user=admin,
                notification_type=Notification.Type.PASSWORD_RESET,
            )
            self.assertIn(self.etudiant.display_label, notification.message)
            self.assertIn(self.etudiant.internal_code, notification.message)
            self.assertEqual(
                notification.link,
                reverse(
                    'core:dashboard:password-reset-detail',
                    args=[demande.id],
                ),
            )
        self.assertFalse(Notification.objects.filter(
            user=self.etudiant,
            notification_type=Notification.Type.PASSWORD_RESET,
        ).exists())

    def test_la_cloche_liste_la_demande_pour_les_admins(self):
        """Le travail attendu remonte aussi dans la cloche de la barre."""
        self.demander()

        taches, notifications, total = tableau_des_files(self.super_admin)
        files = {tache['nom']: tache['nombre'] for tache in taches}
        self.assertEqual(
            files["Réinitialisations de mot de passe à vérifier"], 1)
        self.assertIn(
            Notification.objects.get(
                user=self.super_admin,
                notification_type=Notification.Type.PASSWORD_RESET,
            ),
            list(notifications),
        )
        self.assertGreaterEqual(total, 2)  # la tâche + la notification non lue

    def test_une_adresse_inconnue_ne_revele_rien(self):
        connue = self.demander()
        inconnue = self.demander(email='inconnu@test.local')

        self.assertRedirects(connue, reverse('core:password-reset-done'))
        self.assertRedirects(inconnue, reverse('core:password-reset-done'))
        self.assertEqual(PasswordResetRequest.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_une_demande_deja_en_attente_n_est_pas_dupliquee(self):
        self.demander(note='Première précision.')
        self.demander(note='Deuxième précision.')

        self.assertEqual(PasswordResetRequest.objects.count(), 1)
        demande = self.derniere_demande()
        self.assertEqual(demande.note, 'Deuxième précision.')

    # -- Aide au développement -------------------------------------------

    @override_settings(DEBUG=True)
    def test_le_lien_de_developpement_ouvre_la_verification_admin(self):
        response = self.demander(suivi=True)

        self.assertContains(response, 'Mode développement')
        demande = self.derniere_demande()
        self.assertContains(response, reverse(
            'core:dashboard:password-reset-detail', args=[demande.id]))

    @override_settings(DEBUG=True)
    def test_adresse_inconnue_n_affiche_aucune_demande(self):
        response = self.demander(
            email='inconnu@test.local', suivi=True)

        self.assertNotContains(response, 'Mode développement')
        self.assertContains(response, 'Aucun compte actif')

    @override_settings(DEBUG=False)
    def test_aucun_lien_de_developpement_en_production(self):
        response = self.demander(suivi=True)

        self.assertNotContains(response, 'Mode développement')
        self.assertNotContains(response, '/dashboard/super-admin/reinitialisations')


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class VerificationAdministrateurTests(
        DemandeMotDePasseMixin, BusinessTestBase):
    def setUp(self):
        super().setUp()
        self.demander(note='Identité à vérifier.')
        self.demande = self.derniere_demande()
        self.admin_client = self.client_for(self.super_admin)

    # -- Accès ------------------------------------------------------------

    def test_les_roles_non_administrateurs_sont_refuses(self):
        for utilisateur in (
            self.etudiant, self.direction, self.peda, self.formateur,
        ):
            with self.subTest(role=utilisateur.primary_role):
                client = self.client_for(utilisateur)
                self.assertEqual(
                    client.get(reverse(
                        'core:dashboard:password-reset-requests',
                    )).status_code,
                    403,
                )
                self.assertEqual(
                    client.get(reverse(
                        'core:dashboard:password-reset-detail',
                        args=[self.demande.id],
                    )).status_code,
                    403,
                )

    def test_les_admins_ouvrent_la_liste_et_la_fiche(self):
        for utilisateur in (self.super_admin, self.admin, self.assistant):
            with self.subTest(role=utilisateur.primary_role):
                client = self.client_for(utilisateur)
                liste = client.get(reverse(
                    'core:dashboard:password-reset-requests'))
                self.assertEqual(liste.status_code, 200)
                self.assertContains(liste, self.etudiant.email)
                fiche = client.get(reverse(
                    'core:dashboard:password-reset-detail',
                    args=[self.demande.id],
                ))
                self.assertEqual(fiche.status_code, 200)
                self.assertContains(fiche, 'Identité à vérifier.')
                self.assertContains(fiche, self.etudiant.internal_code)

    # -- Décision ---------------------------------------------------------

    def test_approbation_genere_un_lien_et_trace_l_audit(self):
        response = self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'approve', 'note': 'Pièce d’identité vérifiée.'},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.demande.refresh_from_db()
        self.assertEqual(
            self.demande.status, PasswordResetRequest.Status.APPROVED)
        self.assertEqual(self.demande.reviewed_by, self.super_admin)
        self.assertIsNotNone(self.demande.reviewed_at)
        self.assertIsNotNone(self.demande.expires_at)
        self.assertEqual(self.demande.decision_note, 'Pièce d’identité vérifiée.')
        self.assertContains(response, 'Lien à remettre au demandeur')
        self.assertContains(response, '/reinitialiser/')
        self.assert_audited('PASSWORD_RESET_APPROVE', self.demande.pk)

    def test_un_admin_peut_aussi_autoriser(self):
        client = self.client_for(self.admin)
        client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'approve'},
        )
        self.demande.refresh_from_db()
        self.assertEqual(
            self.demande.status, PasswordResetRequest.Status.APPROVED)
        self.assertEqual(self.demande.reviewed_by, self.admin)

    def test_refus_ferme_la_porte(self):
        response = self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'reject', 'note': 'Identité non confirmée.'},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.demande.refresh_from_db()
        self.assertEqual(
            self.demande.status, PasswordResetRequest.Status.REJECTED)
        self.assertEqual(self.demande.reviewed_by, self.super_admin)
        self.assertContains(response, 'Identité non confirmée.')
        self.assert_audited('PASSWORD_RESET_REJECT', self.demande.pk)

    def test_un_admin_ne_peut_pas_verifier_sa_propre_demande(self):
        demande = PasswordResetRequest.objects.create(
            user=self.super_admin, email=self.super_admin.email)
        self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail', args=[demande.id]),
            {'decision': 'approve'},
        )
        demande.refresh_from_db()
        self.assertEqual(
            demande.status, PasswordResetRequest.Status.PENDING)

    def test_une_autorisation_remplace_les_autres_demandes(self):
        autre = PasswordResetRequest.objects.create(
            user=self.etudiant, email=self.etudiant.email)
        self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'approve'},
        )
        self.demande.refresh_from_db()
        autre.refresh_from_db()
        self.assertEqual(
            self.demande.status, PasswordResetRequest.Status.APPROVED)
        self.assertEqual(
            autre.status, PasswordResetRequest.Status.REJECTED)

    # -- Le lien signé ----------------------------------------------------

    def test_le_lien_est_refuse_avant_l_autorisation(self):
        lien = lien_de_reinitialisation(self.etudiant)
        page = self.client.get(lien)

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Réinitialisation non autorisée')
        self.assertNotContains(page, 'name="new_password1"')

    def test_un_lien_autorise_change_le_mot_de_passe_une_seule_fois(self):
        self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'approve'},
        )
        lien = lien_de_reinitialisation(self.etudiant)

        page = self.client.get(lien, follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Choisissez un nouveau mot de passe')
        url_formulaire = page.redirect_chain[-1][0]

        response = self.client.post(url_formulaire, {
            'new_password1': NOUVEAU_MOT_DE_PASSE,
            'new_password2': NOUVEAU_MOT_DE_PASSE,
        })
        self.assertRedirects(
            response, reverse('core:password-reset-complete'))

        self.etudiant.refresh_from_db()
        self.assertTrue(self.etudiant.check_password(NOUVEAU_MOT_DE_PASSE))
        self.assertFalse(self.etudiant.check_password(TEST_PASSWORD))
        self.assertIsNotNone(authenticate(
            username=self.etudiant.email, password=NOUVEAU_MOT_DE_PASSE))

        self.demande.refresh_from_db()
        self.assertEqual(
            self.demande.status, PasswordResetRequest.Status.USED)
        self.assertIsNotNone(self.demande.used_at)
        self.assert_audited('PASSWORD_RESET_COMPLETE', self.etudiant.pk)

        reuse = self.client.get(lien, follow=True)
        self.assertContains(reuse, 'Lien invalide')
        self.assertNotContains(reuse, 'name="new_password1"')

    def test_un_lien_refuse_ne_change_rien(self):
        self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'reject'},
        )
        page = self.client.get(lien_de_reinitialisation(self.etudiant))

        self.assertContains(page, 'Réinitialisation non autorisée')
        self.assertNotContains(page, 'name="new_password1"')
        self.etudiant.refresh_from_db()
        self.assertTrue(self.etudiant.check_password(TEST_PASSWORD))

    def test_un_lien_expire_est_refuse(self):
        self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'approve'},
        )
        self.demande.refresh_from_db()
        self.demande.expires_at = timezone.now() - timedelta(minutes=1)
        self.demande.save(update_fields=['expires_at'])

        page = self.client.get(lien_de_reinitialisation(self.etudiant))
        self.assertContains(page, 'Réinitialisation non autorisée')
        self.assertNotContains(page, 'name="new_password1"')

    def test_un_jeton_invalide_affiche_le_message_dedie(self):
        lien = reverse('core:password-reset-confirm', kwargs={
            'uidb64': 'ab', 'token': 'jeton-invalide',
        })
        response = self.client.get(lien)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Lien invalide')
        self.assertNotContains(response, 'name="new_password1"')

    def test_un_mot_de_passe_trop_faible_est_refuse(self):
        self.admin_client.post(
            reverse(
                'core:dashboard:password-reset-detail',
                args=[self.demande.id],
            ),
            {'decision': 'approve'},
        )
        page = self.client.get(
            lien_de_reinitialisation(self.etudiant), follow=True)
        url_formulaire = page.redirect_chain[-1][0]

        response = self.client.post(url_formulaire, {
            'new_password1': 'court',
            'new_password2': 'court',
        })

        self.assertEqual(response.status_code, 200)
        self.etudiant.refresh_from_db()
        self.assertTrue(self.etudiant.check_password(TEST_PASSWORD))
        self.assertFalse(self.etudiant.check_password('court'))
        self.demande.refresh_from_db()
        self.assertEqual(
            self.demande.status, PasswordResetRequest.Status.APPROVED)
