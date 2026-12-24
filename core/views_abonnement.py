"""Verrou d'abonnement : interface réservée au propriétaire de l'application."""
from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from .decorators import active_account_required
from .models import SubscriptionGate
from .utils import log_audit


def est_proprietaire(user):
    return (
        user.is_authenticated
        and (user.email or '').lower() == settings.ABONNEMENT_OWNER_EMAIL
    )


@active_account_required
def controle_abonnement(request):
    """Bloquer ou débloquer l'accès global (propriétaire uniquement)."""
    if not est_proprietaire(request.user):
        return HttpResponseForbidden(
            _("Cet écran est réservé au propriétaire de l'application.")
        )
    gate = SubscriptionGate.courant()
    if request.method == 'POST':
        action = request.POST.get('action')
        if action in ('block', 'unblock'):
            avant = gate.active
            gate.active = (action == 'unblock')
            gate.reason = (request.POST.get('reason') or '').strip()[:300]
            gate.updated_by = request.user
            gate.closed_at = None if gate.active else timezone.now()
            gate.save()
            log_audit(
                request,
                'SUBSCRIPTION_UNBLOCK' if gate.active else 'SUBSCRIPTION_BLOCK',
                'SubscriptionGate', str(gate.pk),
                before={'active': avant},
                after={'active': gate.active, 'reason': gate.reason},
            )
            messages.success(
                request,
                _("Accès %(etat)s.") % {
                    'etat': _('réouvert') if gate.active else _('bloqué')
                },
            )
        return redirect('core:dashboard:controle-abonnement')
    return render(request, 'dashboard/admin/controle_abonnement.html', {
        'gate': gate,
        'owner_email': settings.ABONNEMENT_OWNER_EMAIL,
    })


def abonnement_suspendu(request):
    """Page affichée aux utilisateurs lorsque l'abonnement est expiré."""
    gate = SubscriptionGate.courant()
    return render(request, 'public/abonnement_suspendu.html', {'gate': gate})
