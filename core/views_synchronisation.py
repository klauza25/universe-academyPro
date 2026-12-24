"""Gestion des sources de synchronisation et lancement des imports.

Seuls l'administrateur et l'assistant administratif (plus le super
administrateur) peuvent déposer des classeurs ou renseigner des URLs de
Google Sheets et déclencher la mise à jour de la base.
"""
from __future__ import annotations

import io
import os
import time
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.management import call_command
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from .decorators import role_required
from .models import SourceClasseur
from .utils import log_audit

VERROU_NOM = '.synchronisation-classeurs.lock'  # i18n-exempt : nom de fichier technique
DELAI_VERROU = 15 * 60


def _chemin_verrou() -> Path:
    return Path(settings.BASE_DIR) / VERROU_NOM


def _resumer(sortie: str) -> str:
    """Rassemble tous les bilans d'écriture, pas seulement le dernier bloc."""
    lignes = [ligne.strip() for ligne in sortie.splitlines() if ligne.strip()]
    ecrits = []
    for ligne in lignes:
        if ligne.startswith('Écrit :') and ligne not in ecrits:
            ecrits.append(ligne)
    lues = [ligne for ligne in lignes if 'ligne(s) lue(s) dans' in ligne]

    parties = ([lues[-1]] if lues else []) + ecrits
    texte = ' | '.join(parties) if parties else ' '.join(lignes[-3:])
    if ecrits and all(
        ligne.startswith('Écrit : 0') or (
            '0 paiement(s)' in ligne
            and '0 entrée(s)' in ligne
            and '0 sortie(s)' in ligne
        )
        for ligne in ecrits
    ):
        texte += ' — Aucune modification : les classeurs sont déjà à jour.'
    return texte[:900]


def _options_sources():
    """Construit les options de la commande depuis les sources actives en base."""
    actives = list(SourceClasseur.objects.filter(actif=True))
    feuilles = [
        source.identifiant_google for source in actives
        if source.genre == SourceClasseur.Genre.URL and source.identifiant_google
    ]
    fichiers = [
        source.fichier.path for source in actives
        if source.genre == SourceClasseur.Genre.FICHIER and source.fichier
    ]
    options = {'ecrire': True}
    if feuilles:
        options['feuille'] = feuilles
    else:
        options['sans_feuilles'] = True
    if fichiers:
        options['fichier'] = fichiers
    return options, actives


@role_required('ASSISTANT_ADMIN')
def page_synchronisation(request):
    """Affiche la page de chargement qui précède le lancement de la commande."""
    return render(request, 'dashboard/super_admin/synchronisation.html')


@role_required('ASSISTANT_ADMIN')
def sources_classeurs(request):
    """Écran de gestion des fichiers et URLs de classeurs."""
    sources = SourceClasseur.objects.select_related('created_by').all()
    return render(request, 'dashboard/super_admin/sources_classeurs.html', {
        'sources': sources,
        'genres': SourceClasseur.Genre.choices,
    })


@role_required('ASSISTANT_ADMIN')
@require_POST
def source_ajouter_url(request):
    label = (request.POST.get('label') or '').strip()[:150]
    url = (request.POST.get('url') or '').strip()
    source = SourceClasseur(
        label=label, url=url, genre=SourceClasseur.Genre.URL,
        created_by=request.user,
    )
    if not source.identifiant_google:
        messages.error(
            request,
            _("Indiquez une URL de Google Sheets valide (ou l'identifiant du classeur)."))
        return redirect('core:dashboard:sources-classeurs')
    source.save()
    log_audit(request, 'SOURCE_CLASSEUR_ADD', 'SourceClasseur', str(source.pk),
              after={'genre': 'URL', 'url': source.url})
    messages.success(request, _("Source ajoutée : %(nom)s") % {'nom': source})
    return redirect('core:dashboard:sources-classeurs')


@role_required('ASSISTANT_ADMIN')
@require_POST
def source_ajouter_fichier(request):
    label = (request.POST.get('label') or '').strip()[:150]
    fichier = request.FILES.get('fichier')
    if not fichier or not fichier.name.lower().endswith('.xlsx'):
        messages.error(request, _("Sélectionnez un fichier .xlsx."))
        return redirect('core:dashboard:sources-classeurs')
    source = SourceClasseur.objects.create(
        label=label or fichier.name, fichier=fichier,
        genre=SourceClasseur.Genre.FICHIER, created_by=request.user,
    )
    log_audit(request, 'SOURCE_CLASSEUR_ADD', 'SourceClasseur', str(source.pk),
              after={'genre': 'FICHIER', 'nom': fichier.name})
    messages.success(request, _("Fichier déposé : %(nom)s") % {'nom': source})
    return redirect('core:dashboard:sources-classeurs')


@role_required('ASSISTANT_ADMIN')
@require_POST
def source_action(request, source_id):
    source = get_object_or_404(SourceClasseur, id=source_id)
    action = request.POST.get('action')
    if action == 'toggle':
        source.actif = not source.actif
        source.save(update_fields=['actif'])
        log_audit(request, 'SOURCE_CLASSEUR_TOGGLE', 'SourceClasseur',
                  str(source.pk), after={'actif': source.actif})
        messages.success(request, _("Source %(nom)s : %(etat)s") % {
            'nom': source, 'etat': _('active') if source.actif else _('désactivée')})
    elif action == 'delete':
        cle = str(source.pk)
        fichier = source.fichier
        source.delete()
        if fichier:
            fichier.delete(save=False)
        log_audit(request, 'SOURCE_CLASSEUR_DELETE', 'SourceClasseur', cle)
        messages.success(request, _("Source supprimée."))
    else:
        messages.error(request, _("Action inconnue."))
    return redirect('core:dashboard:sources-classeurs')


@role_required('ASSISTANT_ADMIN')
@require_POST
def synchroniser_classeurs(request):
    """Lance la synchronisation en écriture puis revient au tableau de bord."""
    verrou = _chemin_verrou()
    try:
        if verrou.exists() and time.time() - verrou.stat().st_mtime > DELAI_VERROU:
            verrou.unlink()
        fd = os.open(verrou, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        messages.warning(request, _("Une synchronisation est déjà en cours."))
        return redirect('core:dashboard:sources-classeurs')

    options, sources = _options_sources()
    sortie = io.StringIO()
    try:
        with os.fdopen(fd, 'w', encoding='utf-8'):
            pass
        call_command('synchroniser_classeurs', stdout=sortie, stderr=sortie,
                     **options)
    except Exception as erreur:
        detail = str(erreur)
        log_audit(request, 'SYNCHRONISATION_CLASSEURS', 'System', 'google-sheets',
                  after=f'Échec : {detail[:2000]}')
        messages.error(
            request,
            _("Synchronisation impossible : %(detail)s") % {'detail': detail[:600]})
    else:
        resume = _resumer(sortie.getvalue())
        horodatage = timezone.localtime().strftime('%d/%m/%Y à %H:%M')
        log_audit(request, 'SYNCHRONISATION_CLASSEURS', 'System', 'google-sheets',
                  after=resume)
        for source in sources:
            source.last_sync_at = timezone.now()
            source.last_sync_note = resume[:300]
            source.save(update_fields=['last_sync_at', 'last_sync_note'])
        messages.success(
            request,
            _("Synchronisation terminée le %(quand)s : %(resume)s")
            % {'quand': horodatage, 'resume': resume})
    finally:
        try:
            verrou.unlink()
        except FileNotFoundError:
            pass

    return redirect('core:dashboard:sources-classeurs')
