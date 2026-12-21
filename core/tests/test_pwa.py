"""Manifeste, service worker et suggestion d'installation de l'application."""

from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from core.models import PlatformSetting

from .base import BusinessTestBase

NOM_ATTENDU = 'Universe Academy'


class ManifestePwaTests(BusinessTestBase):
    def test_le_manifeste_decrit_une_application_installable(self):
        reponse = self.client.get(reverse('core:manifest'))

        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse['Content-Type'], 'application/manifest+json')
        manifeste = reponse.json()
        self.assertEqual(manifeste['name'], NOM_ATTENDU)
        self.assertEqual(manifeste['display'], 'standalone')
        self.assertEqual(manifeste['start_url'], '/')
        self.assertEqual(manifeste['scope'], '/')
        self.assertEqual(manifeste['theme_color'], settings.PWA_THEME_COLOR)
        self.assertEqual(manifeste['background_color'],
                         settings.PWA_BACKGROUND_COLOR)
        tailles = {icone['sizes'] for icone in manifeste['icons']}
        self.assertIn('192x192', tailles)
        self.assertIn('512x512', tailles)
        self.assertTrue(any(icone['purpose'] == 'maskable'
                            for icone in manifeste['icons']))

    def test_le_manifeste_reprend_le_nom_des_reglages(self):
        PlatformSetting.objects.filter(pk=1).update(nom='École Test')

        manifeste = self.client.get(reverse('core:manifest')).json()

        self.assertEqual(manifeste['name'], 'École Test')
        self.assertEqual(manifeste['short_name'], 'École Test')


class ServiceWorkerPwaTests(SimpleTestCase):
    def test_le_service_worker_est_servi_a_la_racine(self):
        reponse = self.client.get(reverse('core:service-worker'))

        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse['Content-Type'], 'application/javascript')
        self.assertEqual(reponse['Service-Worker-Allowed'], '/')
        self.assertEqual(reponse['Cache-Control'], 'no-cache')
        script = reponse.content.decode()
        self.assertIn("addEventListener('install'", script)
        self.assertIn("addEventListener('fetch'", script)
        # Le service worker ne doit pas retenir de données métier hors ligne.
        self.assertNotIn('caches.open', script)


class SuggestionInstallationTests(BusinessTestBase):
    def test_la_page_publique_propose_l_installation(self):
        reponse = self.client.get(reverse('core:home'))

        self.assertContains(reponse, 'id="pwa-install"')
        self.assertContains(reponse, 'js/pwa-install.js')
        self.assertContains(reponse, 'rel="manifest"')
        self.assertContains(reponse, reverse('core:manifest'))
        self.assertContains(reponse, reverse('core:service-worker'))
        self.assertContains(reponse, 'data-pwa-manual')

    def test_la_suggestion_suit_la_langue(self):
        self.client.post(
            reverse('set_language'),
            {'language': 'en', 'next': reverse('core:home')},
        )

        reponse = self.client.get(reverse('core:home'))

        self.assertContains(reponse, 'Install the app')
        self.assertContains(reponse, 'Add to Home Screen')


class IconesPwaTests(SimpleTestCase):
    def test_les_icones_du_manifeste_sont_livrees(self):
        dossier = Path(settings.STATICFILES_DIRS[0]) / 'img' / 'pwa'
        for nom in ('icon-192.png', 'icon-512.png',
                    'icon-maskable-512.png', 'apple-touch-icon.png'):
            with self.subTest(nom=nom):
                self.assertTrue((dossier / nom).is_file())


class ScriptInstallationTests(SimpleTestCase):
    def test_le_script_ecoute_le_navigateur_et_se_souvient(self):
        source = (Path(settings.STATICFILES_DIRS[0]) / 'js'
                  / 'pwa-install.js').read_text(encoding='utf-8')

        self.assertIn('beforeinstallprompt', source)
        self.assertIn('appinstalled', source)
        self.assertIn('serviceWorker', source)
        # Le rappel reste jusqu'à l'installation : plus de report temporaire.
        self.assertIn('ua-pwa-installed-v1', source)
        self.assertNotIn('ua-pwa-install-v1', source)
        self.assertIn('getInstalledRelatedApps', source)
        self.assertIn('pwa-floating', source)
        self.assertIn('aideManuelle', source)
