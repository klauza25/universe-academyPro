"""Portefeuille du formateur et demandes de paiement de salaire.

Le revenu du formateur est de 30 % des paiements validés des étudiants de
ses groupes (tous groupes confondus), pénalités de retard déduites. Les
paiements tardifs font donc monter le solde au moment de leur encaissement.
Le formateur ne peut retirer que le solde encore libre : les demandes en
attente, approuvées ou déjà payées sont réservées.
"""
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from . import caisse, parametres
from .decorators import role_required
from .forms import TrainerPayoutRequestForm
from .models import (
    CashAccount, CashTransaction, Notification, Payment, TransactionCategory,
    TrainerCheckIn, TrainerPayoutRequest, User,
)
from .utils import log_audit, part_salaire_formateur, solde_formateur

PAYOUT_REVIEW_ROLES = ('DIRECTION', 'ASSISTANT_ADMIN', 'COMPTABLE')
CATEGORIE_SALAIRE = 'Paiements des formateurs'  # i18n-exempt: nom de catégorie en base
RESERVES = (
    TrainerPayoutRequest.Status.PENDING,
    TrainerPayoutRequest.Status.APPROVED,
    TrainerPayoutRequest.Status.PAID,
)


def _notifier(user, titre, message, lien=''):
    if user is None:
        return
    Notification.objects.create(
        user=user, title=str(titre), message=str(message), link=lien,
        notification_type=Notification.Type.GENERAL,
    )


def _destinataires_direction():
    return User.objects.filter(
        roles__key__in=('SUPER_ADMIN', 'ADMIN', 'DIRECTION', 'ASSISTANT_ADMIN',
                        'COMPTABLE'),
        account_status='ACTIVE',
    ).distinct()


@role_required('FORMATEUR')
def trainer_wallet(request):
    """Solde disponible, détail des 30 % encaissés et demande de paiement."""
    solde = solde_formateur(request.user)
    form = TrainerPayoutRequestForm(disponible=solde['disponible'])
    if request.method == 'POST':
        form = TrainerPayoutRequestForm(request.POST,
                                        disponible=solde['disponible'])
        if form.is_valid():
            demande = TrainerPayoutRequest.objects.create(
                trainer=request.user,
                amount=form.cleaned_data['amount'],
                note=form.cleaned_data['note'],
                estimate_at_request=solde['salary'],
            )
            log_audit(
                request, 'TRAINER_PAYOUT_REQUEST', 'TrainerPayoutRequest',
                str(demande.pk),
                after={'trainer': str(demande.trainer_id),
                       'amount': demande.amount, 'status': demande.status},
            )
            lien = reverse('core:dashboard:payout-requests')
            for destinataire in _destinataires_direction():
                _notifier(
                    destinataire,
                    _("Demande de paiement de salaire"),
                    _("%(nom)s demande %(montant)s %(dv)s sur son solde de formateur.") % {
                        'nom': demande.trainer.display_label,
                        'montant': demande.amount,
                        'dv': parametres.devise(),
                    },
                    lien,
                )
            messages.success(
                request,
                _("Demande de %(montant)s %(dv)s enregistrée. La direction va la traiter.") % {
                    'montant': demande.amount, 'dv': parametres.devise(),
                },
            )
            return redirect('core:dashboard:trainer-wallet')

    paiements = Payment.objects.filter(
        status=Payment.Status.COMPLETED,
        enrollment__session__formateurs=request.user,
    ).select_related(
        'enrollment__student', 'enrollment__session__course',
        'enrollment__session',
    ).order_by('-paid_at')
    lignes = []
    for paiement in paiements:
        lignes.append({
            'payment': paiement,
            'part': part_salaire_formateur(paiement.amount),
        })
    retards = TrainerCheckIn.objects.filter(
        trainer=request.user, penalite__gt=0,
    ).select_related('trainer').order_by('-date')
    demandes = TrainerPayoutRequest.objects.filter(
        trainer=request.user,
    ).select_related('reviewed_by', 'transaction').order_by('-created_at')

    return render(request, 'dashboard/formateur/salaire.html', {
        'solde': solde,
        'form': form,
        'lignes': lignes,
        'retards': retards,
        'demandes': demandes,
        'devise': parametres.devise(),
    })


@role_required(*PAYOUT_REVIEW_ROLES)
def payout_requests_list(request):
    """Traitement des demandes de paiement : approuver, refuser ou payer."""
    statut = (request.GET.get('status') or '').strip()
    demandes = TrainerPayoutRequest.objects.select_related(
        'trainer', 'reviewed_by', 'transaction', 'transaction__account'
    ).order_by('-created_at')
    if statut in TrainerPayoutRequest.Status.values:
        demandes = demandes.filter(status=statut)
    return render(request, 'dashboard/comptabilite/payout_requests.html', {
        'demandes': demandes,
        'statut': statut,
        'status_choices': TrainerPayoutRequest.Status.choices,
        'caisses': CashAccount.objects.filter(active=True).order_by('name'),
    })


@role_required(*PAYOUT_REVIEW_ROLES)
@require_POST
def payout_request_action(request, demande_id):
    demande = get_object_or_404(
        TrainerPayoutRequest.objects.select_related('trainer'), id=demande_id
    )
    action = request.POST.get('action')
    note = (request.POST.get('note') or '').strip()[:500]
    lien = reverse('core:dashboard:trainer-wallet')
    avant = {'status': demande.status, 'amount': demande.amount}

    if action in ('approve', 'pay') and demande.status == TrainerPayoutRequest.Status.PENDING:
        # Le solde peut avoir varié depuis la demande : on recalcule au moment
        # du traitement pour ne jamais payer plus que le 30 % réellement dû.
        solde_actuel = solde_formateur(demande.trainer)
        autres_engages = solde_actuel['engage'] - demande.amount
        plafond = max(0, solde_actuel['salary'] - autres_engages)
        if demande.amount > plafond:
            messages.error(
                request,
                _("Le solde du formateur ne couvre plus cette demande."),
            )
            return redirect('core:dashboard:payout-requests')

    if action == 'approve' and demande.status == TrainerPayoutRequest.Status.PENDING:
        demande.status = TrainerPayoutRequest.Status.APPROVED
        demande.review_note = note
        demande.reviewed_by = request.user
        demande.reviewed_at = timezone.now()
        demande.save(update_fields=[
            'status', 'review_note', 'reviewed_by', 'reviewed_at'])
        log_audit(request, 'TRAINER_PAYOUT_APPROVE', 'TrainerPayoutRequest',
                  str(demande.pk), before=avant,
                  after={'status': demande.status})
        _notifier(
            demande.trainer, _("Demande de salaire approuvée"),
            _("Votre demande de %(montant)s %(dv)s a été approuvée.") % {
                'montant': demande.amount, 'dv': parametres.devise()},
            lien,
        )
        messages.success(request, _("Demande approuvée."))

    elif action == 'reject' and demande.status in (
        TrainerPayoutRequest.Status.PENDING, TrainerPayoutRequest.Status.APPROVED
    ):
        demande.status = TrainerPayoutRequest.Status.REJECTED
        demande.review_note = note
        demande.reviewed_by = request.user
        demande.reviewed_at = timezone.now()
        demande.save(update_fields=[
            'status', 'review_note', 'reviewed_by', 'reviewed_at'])
        log_audit(request, 'TRAINER_PAYOUT_REJECT', 'TrainerPayoutRequest',
                  str(demande.pk), before=avant,
                  after={'status': demande.status, 'review_note': note})
        _notifier(
            demande.trainer, _("Demande de salaire refusée"),
            _("Votre demande de %(montant)s %(dv)s a été refusée.%(note)s") % {
                'montant': demande.amount, 'dv': parametres.devise(),
                'note': (' ' + note) if note else ''},
            lien,
        )
        messages.success(request, _("Demande refusée."))

    elif action == 'pay' and demande.status in (
        TrainerPayoutRequest.Status.PENDING, TrainerPayoutRequest.Status.APPROVED
    ):
        caisse_obj = CashAccount.objects.filter(
            active=True, id=request.POST.get('account')
        ).first() or CashAccount.objects.filter(active=True).order_by('name').first()
        if caisse_obj is None:
            messages.error(request, _("Aucune caisse active pour le paiement."))
            return redirect('core:dashboard:payout-requests')
        categorie, _cree = TransactionCategory.objects.get_or_create(
            name=CATEGORIE_SALAIRE,
            direction=TransactionCategory.Direction.OUT,
            defaults={'active': True},
        )
        try:
            transaction = caisse.poster(
                caisse=caisse_obj, montant=demande.amount,
                sens=CashTransaction.Type.OUT,
                libelle=_("Salaire — %(nom)s") % {
                    'nom': demande.trainer.display_label},
                categorie=categorie,
                description=_("Demande de paiement de salaire %(id)s") % {
                    'id': demande.pk},
                contrepartie=demande.trainer.display_label,
                statut=CashTransaction.Status.VALIDATED,
                requete=request, agent=request.user,
            )
        except ValidationError as erreur:
            messages.error(request, ' '.join(erreur.messages))
            return redirect('core:dashboard:payout-requests')
        demande.status = TrainerPayoutRequest.Status.PAID
        demande.transaction = transaction
        demande.paid_at = timezone.now()
        demande.reviewed_by = request.user
        demande.reviewed_at = timezone.now()
        demande.review_note = note
        demande.save(update_fields=[
            'status', 'transaction', 'paid_at', 'reviewed_by', 'reviewed_at',
            'review_note'])
        log_audit(request, 'TRAINER_PAYOUT_PAID', 'TrainerPayoutRequest',
                  str(demande.pk), before=avant,
                  after={'status': demande.status,
                         'transaction': str(transaction.pk),
                         'amount': demande.amount})
        _notifier(
            demande.trainer, _("Salaire payé"),
            _("Votre demande de %(montant)s %(dv)s a été réglée.") % {
                'montant': demande.amount, 'dv': parametres.devise()},
            lien,
        )
        messages.success(
            request,
            _("Paiement de %(montant)s %(dv)s enregistré en caisse.") % {
                'montant': demande.amount, 'dv': parametres.devise()},
        )
    else:
        messages.warning(request, _("Cette demande ne peut plus être traitée."))
    return redirect('core:dashboard:payout-requests')
