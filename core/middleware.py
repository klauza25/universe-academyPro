from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect
from .models import AccountStatus, SubscriptionGate

PUBLIC_PATHS = [
    '/',
    '/confidentialite/',
    '/conditions-generales/',
    '/robots.txt',
    '/sitemap.xml',
    '/login/',
    '/logout/',
    '/register/',
    '/demande-acces/',
    '/bourses/',
    '/bourses/candidature/',
    '/bourses/suivi/',
    '/pending-approval/',
    '/access-denied/',
]


class AccountStatusMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.user.is_superuser:
            path = request.path

            is_public = False
            for p in PUBLIC_PATHS:
                if p == '/':
                    if path == '/':
                        is_public = True
                        break
                elif path.startswith(p):
                    is_public = True
                    break

            is_static = path.startswith('/static/') or path.startswith('/media/')
            is_admin = path.startswith('/' + settings.ADMIN_URL_PREFIX)
            is_documents = path.startswith('/documents/')

            if not is_public and not is_static and not is_admin and not is_documents:
                if request.user.account_status == AccountStatus.PENDING_APPROVAL:
                    return redirect('core:pending-approval')
                elif request.user.account_status in (
                    AccountStatus.SUSPENDED,
                    AccountStatus.DISABLED,
                    AccountStatus.REJECTED
                ):
                    return redirect('core:access-denied')

        return self.get_response(request)


class SubscriptionGateMiddleware:
    """Bloque l'accès à l'application quand l'abonnement n'est pas renouvelé.

    Le propriétaire (ABONNEMENT_OWNER_EMAIL) conserve toujours l'accès pour
    pouvoir débloquer l'application. Les pages publiques et les assets restent
    accessibles.
    """

    EXEMPT_PREFIXES = (
        '/abonnement-suspendu/', '/login/', '/logout/', '/static/', '/media/',
        '/i18n/', '/manifest.webmanifest', '/sw.js', '/robots.txt',
        '/sitemap.xml', '/confidentialite/', '/conditions-generales/',
        '/bourses/', '/mot-de-passe-oublie/', '/reinitialiser/',
        '/register/', '/demande-acces/', '/pending-approval/',
        '/access-denied/', '/favicon.ico',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        chemin = request.path
        if chemin.startswith(self.EXEMPT_PREFIXES):
            return self.get_response(request)

        gate = SubscriptionGate.objects.filter(pk=1).first()
        if gate is None or gate.active:
            return self.get_response(request)

        if request.user.is_authenticated and (
            request.user.email or ''
        ).lower() == settings.ABONNEMENT_OWNER_EMAIL:
            return self.get_response(request)

        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or (
            chemin.startswith('/dashboard/notifications/push/')
        ):
            return JsonResponse(
                {'blocked': True, 'detail': gate.reason or 'Abonnement expiré'},
                status=403,
            )
        if not request.user.is_authenticated:
            return redirect('core:login')
        return redirect('core:abonnement-suspendu')
