"""Envoi des notifications Web Push aux appareils abonnés.

Un abonnement correspond à un navigateur/PWA connecté pour un compte. Le
service worker affiche la notification système (son/vibration selon le réglage
de l'utilisateur), même quand l'application n'est pas ouverte.
"""
import json
import logging

from django.conf import settings

logger = logging.getLogger(__name__)


def vapid_configure():
    return bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY)


def envoyer_notification(notification):
    """Diffuse une notification créée en base à tous les appareils du destinataire."""
    if not vapid_configure() or not notification.user_id:
        return 0

    from pywebpush import WebPushException, webpush

    from .models import PushSubscription

    abonnements = list(
        PushSubscription.objects.filter(user_id=notification.user_id)
    )
    if not abonnements:
        return 0

    titre = str(notification.title)
    corps = str(notification.message)[:240]
    url = notification.link or '/dashboard/'
    envoyes = 0

    for abonnement in abonnements:
        charge = {
            'title': titre,
            'body': corps,
            'url': url,
            'tag': f'ua-{notification.notification_type}-{notification.pk}',
            'sound': abonnement.sound_enabled,
        }
        try:
            webpush(
                subscription_info={
                    'endpoint': abonnement.endpoint,
                    'keys': {
                        'p256dh': abonnement.p256dh,
                        'auth': abonnement.auth,
                    },
                },
                data=json.dumps(charge),
                vapid_private_key=settings.VAPID_PRIVATE_KEY,
                vapid_claims={'sub': settings.VAPID_SUBJECT},
                timeout=10,
            )
            envoyes += 1
        except WebPushException as erreur:
            reponse = getattr(erreur, 'response', None)
            if reponse is not None and getattr(reponse, 'status_code', None) in (404, 410):
                abonnement.delete()
            else:
                logger.warning('Push impossible (%s) : %s', abonnement.user_id, erreur)
        except Exception as erreur:
            logger.warning('Push impossible (%s) : %s', abonnement.user_id, erreur)
    return envoyes
