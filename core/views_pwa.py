"""Manifeste et service worker de l'application installable.

Le navigateur ne propose « Installer » que si le site expose un manifeste
complet et un service worker. Les deux sont servis par Django, à la racine :
un service worker déposé sous ``/static/`` ne pourrait pas couvrir tout le
site, et son en-tête de portée ne serait pas posé par le serveur de fichiers.

Le service worker ne met rien en cache. Les écrans portent des soldes, des
notes et des listes nominatives qui ne doivent pas survivre à une déconnexion :
il sert uniquement à rendre l'application installable, pas à la faire
fonctionner hors ligne.
"""

import json

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.templatetags.static import static
from django.utils.translation import get_language, gettext as _
from django.views.decorators.http import require_GET, require_POST

from .decorators import active_account_required

from . import parametres

_SERVICE_WORKER = """\
const UA_PWA_VERSION = '2';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
// Aucune requête n'est interceptée : les données restent celles du serveur.
self.addEventListener('fetch', () => {});

// Notification système et sonnerie même hors de l'application.
self.addEventListener('push', (event) => {
    let donnees = {};
    try { donnees = event.data ? event.data.json() : {}; } catch (erreur) {}
    const muet = donnees.sound === false;
    const options = {
        body: donnees.body || '',
        icon: '/static/img/pwa/icon-192.png',
        badge: '/static/img/pwa/icon-192.png',
        tag: donnees.tag || 'ua-notification',
        data: { url: donnees.url || '/dashboard/' },
        silent: muet,
        vibrate: muet ? [] : [200, 120, 200],
        requireInteraction: false,
    };
    event.waitUntil(
        self.registration.showNotification(
            donnees.title || 'Univers Academy', options)
    );
});

self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    const url = (event.notification.data && event.notification.data.url)
        || '/dashboard/';
    event.waitUntil(
        self.clients.matchAll({ type: 'window', includeUncontrolled: true })
            .then((fenetres) => {
                for (const fenetre of fenetres) {
                    if ('focus' in fenetre) {
                        return fenetre.focus().then(() => fenetre.navigate(url));
                    }
                }
                return self.clients.openWindow(url);
            })
    );
});
"""


def _nom_court(nom):
    """Le libellé sous l'icône, borné à la largeur admise par le manifeste."""
    nom = (nom or '').strip()
    return nom if len(nom) <= 15 else nom[:14].rstrip() + '…'


@require_GET
def manifeste(request):
    nom = parametres.nom()
    icones = [
        {
            'src': static('img/pwa/icon-192.png'),
            'sizes': '192x192',
            'type': 'image/png',
            'purpose': 'any',
        },
        {
            'src': static('img/pwa/icon-512.png'),
            'sizes': '512x512',
            'type': 'image/png',
            'purpose': 'any',
        },
        {
            'src': static('img/pwa/icon-maskable-512.png'),
            'sizes': '512x512',
            'type': 'image/png',
            'purpose': 'maskable',
        },
    ]
    contenu = {
        'name': nom,
        'short_name': _nom_court(nom),
        'description': _('plateforme de gestion académique'),
        'lang': (get_language() or 'fr').split('-')[0],
        'dir': 'ltr',
        'start_url': '/',
        'scope': '/',
        'display': 'standalone',
        'orientation': 'any',
        'background_color': settings.PWA_BACKGROUND_COLOR,
        'theme_color': settings.PWA_THEME_COLOR,
        'icons': icones,
    }
    reponse = JsonResponse(
        contenu,
        content_type='application/manifest+json',
        json_dumps_params={'ensure_ascii': False},
    )
    # Le nom vient des réglages : le navigateur doit le relire, pas le figer
    # pour trente jours comme un fichier statique.
    reponse['Cache-Control'] = 'no-cache'
    return reponse


@require_GET
def service_worker(request):
    reponse = HttpResponse(
        _SERVICE_WORKER, content_type='application/javascript')
    # Le fichier est déjà à la racine ; l'en-tête rend la portée explicite si
    # un proxy réécrit un jour le chemin.
    reponse['Service-Worker-Allowed'] = '/'
    reponse['Cache-Control'] = 'no-cache'
    return reponse


# ---------------------------------------------------------------------------
# Abonnements Web Push (notifications et sonnerie hors de l'application)
# ---------------------------------------------------------------------------

def _corps_json(request):
    try:
        return json.loads(request.body.decode('utf-8') or '{}')
    except (UnicodeDecodeError, ValueError):
        return None


@require_GET
@active_account_required
def push_public_key(request):
    """Clé publique VAPID utilisée par le navigateur pour s'abonner."""
    return JsonResponse({'public_key': settings.VAPID_PUBLIC_KEY})


@require_POST
@active_account_required
def push_subscribe(request):
    """Enregistre l'abonnement Push de l'appareil courant pour l'utilisateur."""
    from .models import PushSubscription

    donnees = _corps_json(request)
    if not isinstance(donnees, dict):
        return JsonResponse({'error': _('Requête invalide.')}, status=400)
    abonnement = donnees.get('subscription') or {}
    clefs = abonnement.get('keys') or {}
    endpoint = str(abonnement.get('endpoint') or '').strip()
    p256dh = str(clefs.get('p256dh') or '').strip()
    auth = str(clefs.get('auth') or '').strip()
    if not endpoint.startswith('https://') or not p256dh or not auth:
        return JsonResponse({'error': _('Abonnement invalide.')}, status=400)

    objet, _ = PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            'user': request.user,
            'p256dh': p256dh,
            'auth': auth,
            'sound_enabled': bool(donnees.get('sound', True)),
            'device_label': (
                str(donnees.get('device_label')
                    or request.META.get('HTTP_USER_AGENT', ''))[:150]
            ),
        },
    )
    return JsonResponse({'ok': True, 'id': str(objet.pk)})


@require_POST
@active_account_required
def push_unsubscribe(request):
    """Retire l'abonnement Push de cet appareil."""
    from .models import PushSubscription

    donnees = _corps_json(request) or {}
    endpoint = str(donnees.get('endpoint') or '').strip()
    if endpoint:
        PushSubscription.objects.filter(
            user=request.user, endpoint=endpoint).delete()
    return JsonResponse({'ok': True})


@require_POST
@active_account_required
def push_preference(request):
    """Synchronise le réglage « sons » du navigateur avec les abonnements."""
    from .models import PushSubscription

    donnees = _corps_json(request) or {}
    son = bool(donnees.get('sound', True))
    PushSubscription.objects.filter(user=request.user).update(sound_enabled=son)
    return JsonResponse({'ok': True, 'sound': son})


@require_POST
@active_account_required
def push_test(request):
    """Crée une notification de test pour vérifier la réception push."""
    from .models import Notification

    Notification.objects.create(
        user=request.user,
        title=str(_('Notification de test')),
        message=str(_('Les notifications et la sonnerie sont actives, même hors de l’application.')),
        notification_type=Notification.Type.GENERAL,
    )
    return JsonResponse({'ok': True})
