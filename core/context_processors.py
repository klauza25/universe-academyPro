from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


def _greeting():
    hour = timezone.localtime().hour
    if hour < 12:
        return _("Bonjour")
    if hour < 18:
        return _("Bon après-midi")
    return _("Bonsoir")


def _initials(user):
    first = (user.first_name or "").strip()
    last = (user.last_name or "").strip()
    if first or last:
        return f"{first[:1]}{last[:1]}".upper() or "?"
    email = (user.email or "").strip()
    return email[:2].upper() or "?"


def user_profile_context(request):
    ctx = {}
    if request.user.is_authenticated:
        from .models import CourseSession, Message, RoleKey

        primary = request.user.primary_role
        try:
            primary_label = RoleKey(primary).label if primary else ""
        except ValueError:
            primary_label = primary or ""

        ctx['user_roles'] = list(
            request.user.roles.values_list('key', flat=True)
        )
        # Les alertes de seuils sont évaluées au plus une fois toutes les
        # dix minutes par processus, puis l'état en base empêche les doublons.
        from .alertes import ALERT_ROLES, evaluer_alertes

        if set(ctx['user_roles']) & set(ALERT_ROLES):
            if cache.get('ua:alertes:evaluation') is None:
                try:
                    evaluer_alertes()
                    cache.set('ua:alertes:evaluation', True, 600)
                except Exception:
                    # Un problème d'alerte ne doit jamais bloquer le rendu.
                    cache.set('ua:alertes:evaluation', True, 60)
        ctx['user_primary_role'] = primary
        ctx['user_primary_role_label'] = primary_label
        ctx['user_internal_code'] = request.user.internal_code
        ctx['user_initials'] = _initials(request.user)
        ctx['user_display_name'] = request.user.display_label
        ctx['user_avatar_url'] = (
            request.user.avatar.url if request.user.avatar else ''
        )
        ctx['greeting'] = _greeting()
        ctx['is_elevated'] = request.user.is_elevated
        ctx['can_manage_users'] = request.user.has_any_role(
            'SUPER_ADMIN', 'ADMIN'
        )
        from .decorators import ENROLLMENT_VALIDATION_ROLES

        ctx['can_validate_enrollment'] = request.user.has_any_role(
            *ENROLLMENT_VALIDATION_ROLES
        )
        # Le bouton « Encaisser » suit la matrice des permissions, pas une liste
        # de rôles : c'est elle qui décide qui tient la caisse. Les rôles élevés
        # l'ont aussi — la direction a demandé que le super administrateur
        # puisse encaisser lui-même.
        ctx['can_record_payment'] = (
            request.user.is_elevated
            or request.user.has_perm_key('finance.write')
        )
        # Le pointage reste une écriture métier : les rôles transversaux le
        # consultent mais ne le saisissent pas. Un formateur sans groupe n'a
        # rien à pointer, donc on ne lui affiche pas le raccourci.
        can_take_attendance = False
        if not request.user.is_elevated:
            if request.user.has_any_role('RESP_PEDA', 'DIRECTION'):
                can_take_attendance = True
            elif request.user.has_role('FORMATEUR'):
                can_take_attendance = CourseSession.objects.filter(
                    formateurs=request.user
                ).exists()
        ctx['can_take_attendance'] = can_take_attendance
        try:
            ctx['unread_notifications'] = (
                request.user.notifications.filter(is_read=False).count()
            )
        except Exception:
            ctx['unread_notifications'] = 0
        try:
            ctx['unread_messages'] = Message.objects.filter(
                conversation__participants=request.user,
                read_at__isnull=True,
            ).exclude(sender=request.user).count()
        except Exception:
            # Le compteur ne doit jamais faire échouer le rendu d'une page.
            ctx['unread_messages'] = 0
    return ctx


def plateforme_context(request):
    """Le nom, les coordonnées et la devise signés par la direction.

    Les gabarits écrivent `{{ plateforme.nom }}` au lieu de recopier le nom de
    l'établissement : la ligne de réglages est la seule source, sinon deux
    documents officiels peuvent se contredire.
    """
    from . import parametres

    return {
        'plateforme': parametres.ligne(),
        'owner_email': settings.ABONNEMENT_OWNER_EMAIL,
    }


def analytics_context(request):
    from django.conf import settings

    return {'analytics_measurement_id': settings.GA4_MEASUREMENT_ID}
