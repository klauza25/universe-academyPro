"""Écran de configuration et de suivi des alertes de seuils."""
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from .alertes import evaluer_alertes, mesures
from .decorators import role_required
from .models import AlertState, AlertThreshold
from .utils import log_audit

ALERT_EDIT_ROLES = ('SUPER_ADMIN', 'ADMIN', 'DIRECTION')


@role_required('SUPER_ADMIN', 'ADMIN', 'DIRECTION', 'ASSISTANT_ADMIN', 'COMPTABLE')
def alertes_seuils(request):
    actives = evaluer_alertes()
    en_alerte = {item['threshold'].key: item for item in actives}
    mesures_courantes = mesures()
    lignes = []
    for threshold in AlertThreshold.objects.all():
        etat = AlertState.objects.filter(threshold=threshold).first()
        mesure, detail = mesures_courantes.get(threshold.key, (0, ''))
        lignes.append({
            'threshold': threshold,
            'etat': etat,
            'mesure': mesure,
            'detail': detail,
            'en_alerte': threshold.key in en_alerte,
        })
    return render(request, 'dashboard/admin/alertes_seuils.html', {
        'lignes': lignes,
        'peut_regler': request.user.is_elevated or request.user.has_any_role(
            *ALERT_EDIT_ROLES),
        'nb_actives': len(actives),
    })


@require_POST
@role_required(*ALERT_EDIT_ROLES)
def seuil_modifier(request, seuil_id):
    threshold = AlertThreshold.objects.filter(pk=seuil_id).first()
    if threshold is None:
        messages.error(request, _("Seuil introuvable."))
        return redirect('core:dashboard:alertes-seuils')
    avant = {'seuil': threshold.seuil, 'active': threshold.active}
    seuil = (request.POST.get('seuil') or '').strip()
    if seuil.isdigit():
        threshold.seuil = int(seuil)
    threshold.active = request.POST.get('active') == 'on'
    threshold.save(update_fields=['seuil', 'active', 'updated_at'])
    log_audit(
        request, 'ALERT_THRESHOLD_UPDATE', 'AlertThreshold', str(threshold.pk),
        before=avant,
        after={'seuil': threshold.seuil, 'active': threshold.active},
    )
    messages.success(request, _("Seuil « %(label)s » mis à jour.") % {
        'label': threshold.label,
    })
    return redirect('core:dashboard:alertes-seuils')
