"""Abonnements Web Push et envoi des notifications système."""
import json
from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse

from core.models import Notification, PushSubscription
from core.tests.base import BusinessTestBase


class ServiceWorkerPushTests(SimpleTestCase):
    def test_le_service_worker_ecoute_push_et_affiche_notification(self):
        contenu = self.client.get(reverse('core:service-worker')).content.decode()
        self.assertIn("addEventListener('push'", contenu)
        self.assertIn('showNotification', contenu)
        self.assertIn("addEventListener('notificationclick'", contenu)


class PushAbonnementTests(BusinessTestBase):
    def setUp(self):
        super().setUp()
        self.client_assistant = self.client_for(self.assistant)

    def test_cle_abonnement_preference_et_desabonnement(self):
        cle = self.client_assistant.get(reverse('core:push-public-key'))
        self.assertEqual(cle.status_code, 200)
        self.assertTrue(cle.json()['public_key'])

        abonnement = {
            'endpoint': 'https://push.example.test/abonnement-1',
            'keys': {
                'p256dh': 'BCtestclepublique',
                'auth': 'authtest',
            },
        }
        rep = self.client_assistant.post(
            reverse('core:push-subscribe'),
            data=json.dumps({'subscription': abonnement, 'sound': True}),
            content_type='application/json',
        )
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(PushSubscription.objects.filter(
            user=self.assistant, endpoint=abonnement['endpoint']).count(), 1)

        pref = self.client_assistant.post(
            reverse('core:push-preference'),
            data=json.dumps({'sound': False}),
            content_type='application/json',
        )
        self.assertEqual(pref.status_code, 200)
        self.assertFalse(PushSubscription.objects.get(
            endpoint=abonnement['endpoint']).sound_enabled)

        desab = self.client_assistant.post(
            reverse('core:push-unsubscribe'),
            data=json.dumps({'endpoint': abonnement['endpoint']}),
            content_type='application/json',
        )
        self.assertEqual(desab.status_code, 200)
        self.assertEqual(PushSubscription.objects.count(), 0)

    def test_creation_notification_declenche_envoi_push(self):
        PushSubscription.objects.create(
            user=self.assistant,
            endpoint='https://push.example.test/abonnement-2',
            p256dh='BCtestclepublique', auth='authtest',
        )
        with patch('pywebpush.webpush') as envoi:
            Notification.objects.create(
                user=self.assistant,
                title='Test', message='Alerte',
                notification_type=Notification.Type.GENERAL,
            )
        self.assertEqual(envoi.call_count, 1)
        charge = json.loads(envoi.call_args.kwargs['data'])
        self.assertEqual(charge['title'], 'Test')
        self.assertTrue(charge['sound'])
