"""Dashboard comptabilité : journal, opérations, caisses et clôtures."""
import csv
import mimetypes
import os
from collections import defaultdict
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction as db_transaction
from django.db.models import Count, Q, Sum
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext_lazy as _

from . import programme_import as programme
from . import annee_academique as calendrier
from . import caisse
from . import parametres
from .decorators import (
    cash_write_required, payment_write_required, role_required,
)
from .forms import (
    CashAccountAdminForm, CashAccountForm, CashAdjustForm, CashClosureForm,
    CashCorrectionForm, CashResetForm, CashTransactionForm,
    CounterEnrollmentForm, PAYABLE_ENROLLMENT_STATUSES, PaymentMonthsForm,
    StudentPaymentForm, TransactionCategoryAdminForm, TransactionCategoryForm,
    mensualite_attendue,
)
from .models import (
    AccountStatus, AuditLog, CashAccount, CashClosure, CashTransaction,
    Course, Enrollment, MOIS, Payment, RoleKey, TransactionCategory, User,
)
from .utils import log_audit

FINANCE_ROLES = ('ASSISTANT_ADMIN', 'DIRECTION')


def account_balance(account, until_date=None):
    """Solde d'une caisse : ouverture + entrées validées − sorties validées."""
    return account.balance_at(until_date)


def accounts_with_balance():
    rows = []
    for account in CashAccount.objects.filter(active=True):
        rows.append({'account': account, 'balance': account_balance(account),
                     'disponible': account.disponible()})
    return rows


# ---------------------------------------------------------------------------
# Journal comptable
# ---------------------------------------------------------------------------

def _date_filtre(valeur: str) -> str:
    """Une date mal formée ne doit pas transformer le journal en erreur 500."""
    if not valeur:
        return ''
    try:
        return valeur if parse_date(valeur) else ''
    except ValueError:
        # 2026-09-31 est invalide : parse_date lève au lieu de renvoyer None.
        return ''


def _journal_queryset(request):
    qs = CashTransaction.objects.select_related(
        'account', 'destination_account', 'category', 'created_by'
    )
    query = (request.GET.get('q') or '').strip()
    tx_type = request.GET.get('type') or ''
    account_id = request.GET.get('account') or ''
    category_id = request.GET.get('category') or ''
    status = request.GET.get('status') or ''
    date_from = request.GET.get('from') or ''
    date_to = request.GET.get('to') or ''

    # Une valeur périmée dans un favori ou un lien partagé ne doit pas vider
    # silencieusement le journal : on l'ignore, comme si le filtre était absent.
    if tx_type not in {value for value, ___ in CashTransaction.Type.choices}:
        tx_type = ''
    if status not in {value for value, ___ in CashTransaction.Status.choices}:
        status = ''
    try:
        if category_id and not TransactionCategory.objects.filter(pk=category_id).exists():
            category_id = ''
        if account_id and not CashAccount.objects.filter(pk=account_id).exists():
            account_id = ''
    except (ValidationError, ValueError):
        # Une clé étrangère mal formée est un filtre périmé, pas une erreur.
        category_id, account_id = '', ''
    date_from = _date_filtre(date_from)
    date_to = _date_filtre(date_to)

    if query:
        qs = qs.filter(
            Q(reference__icontains=query) |
            Q(label__icontains=query) |
            Q(counterparty__icontains=query) |
            Q(description__icontains=query)
        )
    if tx_type:
        qs = qs.filter(tx_type=tx_type)
    if account_id:
        qs = qs.filter(
            Q(account_id=account_id) | Q(destination_account_id=account_id)
        )
    if category_id:
        qs = qs.filter(category_id=category_id)
    if status:
        qs = qs.filter(status=status)
    if date_from:
        qs = qs.filter(occurred_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(occurred_at__date__lte=date_to)
    return qs.distinct(), {
        'query': query,
        'type_filter': tx_type,
        'account_filter': account_id,
        'category_filter': category_id,
        'status_filter': status,
        'date_from': date_from,
        'date_to': date_to,
    }


@role_required(*FINANCE_ROLES)
def journal(request):
    qs, filters = _journal_queryset(request)

    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = (
            'attachment; filename="journal-comptable.csv"'  # i18n-exempt: en-tête HTTP, nom de fichier
        )
        response.write('\ufeff')
        writer = csv.writer(response, delimiter=';')
        writer.writerow([
            _('Référence'), _('Date effective'), _('Saisie'), _('Type'), _('Catégorie'),
            _('Libellé'), _('Bénéficiaire/Payeur'), _('Entrée'), _('Sortie'),
            _('Moyen'), _('Caisse'), _('Auteur'), _('Statut'),
        ])
        for tx in qs.order_by('-occurred_at')[:5000]:
            writer.writerow([
                tx.reference,
                timezone.localtime(tx.occurred_at).strftime('%d/%m/%Y %H:%M'),
                timezone.localtime(tx.created_at).strftime('%d/%m/%Y %H:%M'),
                tx.get_tx_type_display(),
                tx.category.name if tx.category else '',
                tx.label,
                tx.counterparty,
                tx.amount if tx.tx_type == CashTransaction.Type.IN else '',
                tx.amount if tx.tx_type == CashTransaction.Type.OUT else '',
                tx.get_method_display(),
                tx.account.name,
                tx.created_by.display_label if tx.created_by else '',
                tx.get_status_display(),
            ])
        log_audit(request, 'JOURNAL_EXPORT', 'CashTransaction', 'csv',
                  after={'rows': qs.count()})
        return response

    totals = qs.filter(status=CashTransaction.Status.VALIDATED).aggregate(
        incoming=Sum('amount', filter=Q(tx_type=CashTransaction.Type.IN)),
        outgoing=Sum('amount', filter=Q(tx_type=CashTransaction.Type.OUT)),
    )
    paginator = Paginator(qs.order_by('-occurred_at', '-created_at'), 30)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/comptabilite/journal.html', {
        'page': page,
        'totals': totals,
        'accounts': CashAccount.objects.filter(active=True),
        'categories': TransactionCategory.objects.filter(active=True),
        'type_choices': CashTransaction.Type.choices,
        'status_choices': CashTransaction.Status.choices,
        **filters,
    })


@cash_write_required(*FINANCE_ROLES)
def transaction_create(request):
    tx_type = request.GET.get('type') or CashTransaction.Type.IN
    initial = {
        'tx_type': tx_type,
        'occurred_at': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
    }
    form = CashTransactionForm(initial=initial)
    if request.method == 'POST':
        form = CashTransactionForm(request.POST, request.FILES)
        if form.is_valid():
            donnees = form.cleaned_data
            try:
                tx = caisse.poster(
                    caisse=donnees['account'], montant=donnees['amount'],
                    sens=donnees['tx_type'], libelle=donnees['label'],
                    categorie=donnees['category'],
                    description=donnees['description'],
                    methode=donnees['method'],
                    contrepartie=donnees['counterparty'],
                    piece=donnees['receipt'], note=donnees['note'],
                    statut=donnees['status'], survenu=donnees['occurred_at'],
                    destination=donnees['destination_account'],
                    requete=request,
                )
            except ValidationError as refus:
                # Le service juge avant d'écrire : le refus dit pourquoi, et
                # rien n'a touché la base.
                messages.error(request, refus.messages[0])
            else:
                messages.success(
                    request, _("Opération %(reference)s enregistrée.") % {'reference': tx.reference}
                )
                return redirect('core:dashboard:transaction-detail', tx_id=tx.id)
    return render(request, 'dashboard/comptabilite/transaction_form.html', {
        'form': form,
        'tx_type': tx_type,
        'caisses': [
            {
                'nom': compte.name,
                'disponible': f'{compte.disponible():,}'.replace(',', ' '),
                'devise': compte.currency,
                'epuise': compte.disponible() <= 0,
            }
            for compte in CashAccount.objects.filter(active=True)
        ],
    })


@cash_write_required(*FINANCE_ROLES)
def transaction_detail(request, tx_id):
    tx = get_object_or_404(
        CashTransaction.objects.select_related(
            'account', 'destination_account', 'category', 'created_by'
        ),
        id=tx_id,
    )
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'cancel':
            reason = (request.POST.get('reason') or '').strip()
            annulee = None
            try:
                annulee = caisse.annuler(tx, motif=reason, requete=request)
            except ValidationError as refus:
                # Annuler une recette déjà dépendue creuserait le trou : la
                # régularisation passe par une écriture contraire, pas par
                # l'effacement de l'entrée d'origine. Le service le dit, et
                # rien n'est écrit.
                messages.error(request, refus.messages[0])
            else:
                if annulee is None:
                    messages.info(request, _("Cette opération est déjà annulée."))
                else:
                    messages.success(request, _("Opération annulée et historisée."))
            return redirect('core:dashboard:transaction-detail', tx_id=tx.id)

    return render(request, 'dashboard/comptabilite/transaction_detail.html', {
        'tx': tx,
        'student_payment': getattr(tx, 'student_payment', None),
        'expense': getattr(tx, 'expense_record', None),
        'audit_entries': AuditLog.objects.filter(
            entity_type='CashTransaction', entity_id=str(tx.id),
        ).select_related('actor').order_by('-created_at')[:20],
    })


@role_required(*FINANCE_ROLES)
def transaction_receipt_download(request, tx_id):
    """Télécharge le justificatif rattaché à une écriture ou à une dépense."""
    tx = get_object_or_404(
        CashTransaction.objects.select_related('expense_record'),
        id=tx_id,
    )
    file_field = None
    if tx.receipt:
        file_field = tx.receipt
    elif getattr(tx, 'expense_record', None) and tx.expense_record.receipt:
        file_field = tx.expense_record.receipt

    if not file_field:
        raise Http404(_("Aucun justificatif disponible pour cette écriture."))

    original_name = os.path.basename(file_field.name)
    mime_type = mimetypes.guess_type(original_name)[0] or 'application/octet-stream'
    log_audit(request, 'FILE_ACCESS', 'CashTransaction', str(tx.id))
    try:
        return FileResponse(
            file_field.open('rb'),
            content_type=mime_type,
            as_attachment=True,
            filename=original_name,
        )
    except Exception:
        raise Http404(_("Fichier introuvable sur le serveur."))


@cash_write_required(*FINANCE_ROLES)
def transaction_edit(request, tx_id):
    """Corriger une écriture déjà enregistrée, sans la faire disparaître.

    Le montant, la catégorie, le libellé et la date se rectifient ici ; le
    compte et le sens ne se changent pas, ils s'annulent et se ressaisissent.
    La garde de solde rejoue avant l'écriture : une sortie corrigée à la hausse
    ne doit pas passer sous le plancher.
    """
    tx = get_object_or_404(CashTransaction, id=tx_id)
    if Payment.objects.filter(transaction=tx).exists():
        messages.error(
            request,
            _("Le montant d'un paiement étudiant ne peut pas être modifié sans réconcilier son reçu. Annulez-le avec un motif puis saisissez le montant corrigé."),
        )
        return redirect('core:dashboard:transaction-detail', tx_id=tx.pk)
    if tx.status == CashTransaction.Status.CANCELLED:
        messages.info(
            request, _("Une écriture annulée ne se corrige pas : son historique est clos."))
        return redirect('core:dashboard:transaction-detail', tx_id=tx.pk)
    form = CashCorrectionForm(ecriture=tx)
    if request.method == 'POST':
        form = CashCorrectionForm(request.POST, ecriture=tx)
        if form.is_valid():
            donnees = form.cleaned_data
            try:
                caisse.corriger(
                    tx, montant=donnees['montant'], categorie=donnees['categorie'],
                    libelle=donnees['libelle'], survenu=donnees['survenu'],
                    motif=donnees['motif'], requete=request,
                )
            except ValidationError as refus:
                messages.error(request, refus.messages[0])
            else:
                messages.success(
                    request, _("Écriture %(reference)s corrigée.") % {'reference': tx.reference})
                return redirect('core:dashboard:transaction-detail', tx_id=tx.pk)
    return render(request, 'dashboard/comptabilite/transaction_edit.html', {
        'tx': tx,
        'form': form,
        'solde': account_balance(tx.account),
    })


@cash_write_required(*FINANCE_ROLES)
def account_list(request):
    form = CashAccountForm()
    if request.method == 'POST':
        form = CashAccountForm(request.POST)
        if form.is_valid():
            account = form.save()
            log_audit(request, 'CASH_ACCOUNT_CREATE', 'CashAccount',
                      str(account.id),
                      after={'name': account.name,
                             'kind': account.kind})
            messages.success(request, _("Caisse / compte créé."))
            return redirect('core:dashboard:accounts')
    return render(request, 'dashboard/comptabilite/accounts.html', {
        'rows': accounts_with_balance(),
        'form': form,
        'closed_accounts': CashAccount.objects.filter(active=False),
    })


def _etat_compte(compte):
    """Ce que l'audit retient d'un compte : ce qui se règle, pas ce qui se calcule."""
    return {
        'type': compte.kind,
        'devise': compte.currency,
        'description': compte.description,
        'decouvert_autorise': compte.overdraft_limit,
        'etat': compte.status,
        'remplacement': compte.replaced_by.name if compte.replaced_by else None,
    }


@cash_write_required(*FINANCE_ROLES)
def account_update(request, account_id):
    """Administration d'un compte : état, découvert, compte de remplacement, historique.

    Le nom et le solde d'ouverture restent hors d'atteinte une fois la caisse
    engagée : les reprises du journal désignent les comptes par leur nom, et une
    ouverture réécrite après coup ne laisse plus aucun journal fidèle. Ce qui
    doit changer se règle ici, et chaque réglage laisse sa ligne d'audit.
    """
    compte = get_object_or_404(CashAccount, id=account_id)
    form = CashAccountAdminForm(instance=compte, utilisateur=request.user)
    if request.method == 'POST':
        form = CashAccountAdminForm(
            request.POST, instance=compte, utilisateur=request.user)
        if form.is_valid():
            # Le formulaire écrit sur `compte` dès la validation : l'état d'avant
            # s'observe en base, pas sur l'objet en cours de modification.
            avant = _etat_compte(CashAccount.objects.get(pk=compte.pk))
            compte = form.save()
            log_audit(request, 'CASH_ACCOUNT_EDIT', 'CashAccount', str(compte.id),
                      before=avant, after=_etat_compte(compte))
            messages.success(
                request, _("Compte « %(nom)s » mis à jour.") % {'nom': compte.name}
            )
            return redirect('core:dashboard:accounts')
    return render(request, 'dashboard/comptabilite/account_form.html', {
        'compte': compte,
        'form': form,
        'solde': account_balance(compte),
        'disponible': compte.disponible(),
        'brouillons': CashTransaction.objects.filter(
            account=compte, status=CashTransaction.Status.DRAFT).count(),
        'operations': CashTransaction.objects.filter(
            account=compte).order_by('-occurred_at')[:10],
        'historique': AuditLog.objects.filter(
            entity_type='CashAccount', entity_id=str(compte.id),
        ).select_related('actor').order_by('-created_at')[:20],
    })


@cash_write_required(*FINANCE_ROLES)
def account_adjust(request, account_id):
    """Ajustement de solde : une écriture traçée, jamais un chiffre réécrit.

    Le solde d'une caisse se corrige par ce qu'il manque ou ce qu'elle a de
    trop, avec un motif ; l'écriture obtenue porte la nature « Ajustement » et
    passe par la même garde que n'importe quelle sortie.
    """
    compte = get_object_or_404(CashAccount, id=account_id)
    form = CashAdjustForm(compte=compte)
    if request.method == 'POST':
        form = CashAdjustForm(request.POST, compte=compte)
        if form.is_valid():
            avant = account_balance(compte)
            try:
                tx = caisse.ajuster(
                    compte, montant=form.cleaned_data['montant'],
                    sens=form.cleaned_data['sens'],
                    motif=form.cleaned_data['motif'],
                    auteur=request.user, requete=request,
                )
            except ValidationError as refus:
                messages.error(request, refus.messages[0])
            else:
                messages.success(
                    request, _("Ajustement %(reference)s enregistré : solde de %(avant)s à %(apres)s %(devise)s.") % {
                        'reference': tx.reference,
                        'avant': f'{avant:,}'.replace(',', ' '),
                        'apres': f'{tx.account.balance:,}'.replace(',', ' '),
                        'devise': compte.currency,
                    },
                )
                return redirect('core:dashboard:account-update', account_id=compte.pk)
    return render(request, 'dashboard/comptabilite/account_adjust.html', {
        'compte': compte,
        'form': form,
        'solde': account_balance(compte),
        'disponible': compte.disponible(),
        'brouillons': CashTransaction.objects.filter(
            account=compte, status=CashTransaction.Status.DRAFT).count(),
    })


@cash_write_required(*FINANCE_ROLES)
def account_reset(request, account_id):
    """Réinitialisation contrôlée : le solde repart à zéro, l'histoire reste.

    L'aperçu avant coup montre ce qui disparaît — le solde emporté et les
    brouillons qui n'ont pas été rapprochés. Rien n'efface une écriture : la
    remise à zéro est une écriture contraire, datée du jour.
    """
    compte = get_object_or_404(CashAccount, id=account_id)
    form = CashResetForm()
    if request.method == 'POST':
        form = CashResetForm(request.POST)
        if form.is_valid():
            try:
                tx, brouillons = caisse.reinitialiser(
                    compte, motif=form.cleaned_data['motif'],
                    confirme=True, auteur=request.user, requete=request,
                )
            except ValidationError as refus:
                messages.error(request, refus.messages[0])
            else:
                if tx is None:
                    messages.info(
                        request, _("Cette caisse est déjà à zéro : rien à réinitialiser."))
                else:
                    messages.success(
                        request, _("Réinitialisation %(reference)s enregistrée : %(solde)s %(devise)s emportés, %(brouillons)s brouillon(s) non rapproché(s).") % {
                            'reference': tx.reference,
                            'solde': f'{abs(tx.amount):,}'.replace(',', ' '),
                            'devise': compte.currency,
                            'brouillons': brouillons,
                        },
                    )
                return redirect('core:dashboard:account-update', account_id=compte.pk)
    return render(request, 'dashboard/comptabilite/account_reset.html', {
        'compte': compte,
        'form': form,
        'solde': account_balance(compte),
        'brouillons': CashTransaction.objects.filter(
            account=compte, status=CashTransaction.Status.DRAFT).count(),
        'attente': CashTransaction.objects.filter(
            account=compte, status=CashTransaction.Status.VALIDATED).count(),
        'derniere_cloture': CashClosure.objects.filter(
            account=compte).order_by('-date').first(),
    })


# ---------------------------------------------------------------------------
# Catégories d'écriture
# ---------------------------------------------------------------------------

def _etat_categorie(categorie):
    """Ce que l'audit retient d'une catégorie : nom, sens, état."""
    return {
        'nom': categorie.name,
        'sens': categorie.direction,
        'active': categorie.active,
    }


@cash_write_required(*FINANCE_ROLES)
def category_list(request):
    """Catégories du journal : les créer et les régler, jamais les effacer.

    Une catégorie porte le sens des montants qu'elle range. Supprimer la
    sienne effacerait le classement des écritures déjà comptabilisées : on la
    désactive, elle sort des listes de saisie et son passé reste en place.
    """
    form = TransactionCategoryForm()
    if request.method == 'POST':
        form = TransactionCategoryForm(request.POST)
        if form.is_valid():
            categorie = form.save()
            log_audit(request, 'TRANSACTION_CATEGORY_CREATE',
                      'TransactionCategory', str(categorie.id),
                      after=_etat_categorie(categorie))
            messages.success(
                request, _("Catégorie « %(nom)s » créée.") % {'nom': categorie.name})
            return redirect('core:dashboard:categories')
    return render(request, 'dashboard/comptabilite/categories.html', {
        'form': form,
        'lignes': TransactionCategory.objects.annotate(
            ecritures=Count('transactions')),
    })


@cash_write_required(*FINANCE_ROLES)
def category_update(request, category_id):
    """Régler une catégorie : le nom se corrige, le sens et le passé restent."""
    categorie = get_object_or_404(TransactionCategory, id=category_id)
    form = TransactionCategoryAdminForm(instance=categorie)
    if request.method == 'POST':
        form = TransactionCategoryAdminForm(request.POST, instance=categorie)
        if form.is_valid():
            # `instance` est touché dès la validation : l'état d'avant se relit en base.
            avant = _etat_categorie(TransactionCategory.objects.get(pk=categorie.pk))
            categorie = form.save()
            log_audit(request, 'TRANSACTION_CATEGORY_EDIT', 'TransactionCategory',
                      str(categorie.id), before=avant,
                      after=_etat_categorie(categorie))
            messages.success(
                request, _("Catégorie « %(nom)s » mise à jour.") % {'nom': categorie.name})
            return redirect('core:dashboard:categories')
    return render(request, 'dashboard/comptabilite/category_form.html', {
        'categorie': categorie,
        'form': form,
        'ecritures': categorie.transactions.count(),
        'historique': AuditLog.objects.filter(
            entity_type='TransactionCategory', entity_id=str(categorie.id),
        ).select_related('actor').order_by('-created_at')[:20],
    })


# ---------------------------------------------------------------------------
# Clôtures
# ---------------------------------------------------------------------------

@role_required(*FINANCE_ROLES)
def closure_list(request):
    closures = CashClosure.objects.select_related(
        'account', 'closed_by'
    )
    account_id = request.GET.get('account') or ''
    if account_id:
        closures = closures.filter(account_id=account_id)
    paginator = Paginator(closures, 30)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/comptabilite/closures.html', {
        'page': page,
        'account_filter': account_id,
        'accounts': CashAccount.objects.filter(active=True),
    })


@cash_write_required(*FINANCE_ROLES)
def closure_create(request):
    form = CashClosureForm(initial={'date': timezone.localdate()})
    if request.method == 'POST':
        form = CashClosureForm(request.POST)
        if form.is_valid():
            account = form.cleaned_data['account']
            day = form.cleaned_data['date']
            if CashClosure.objects.filter(account=account, date=day).exists():
                form.add_error(None, _("Cette caisse est déjà clôturée pour cette date."))
            else:
                # Solde d'ouverture = solde avant la date clôturée.
                previous = CashClosure.objects.filter(
                    account=account, date__lt=day
                ).order_by('-date').first()
                if previous:
                    opening = previous.counted_amount
                else:
                    opening = account.balance_at(day - timedelta(days=1))

                incoming, outgoing = account.movement_totals(
                    start=day, end=day
                )
                theoretical = opening + incoming - outgoing

                closure = form.save(commit=False)
                closure.opening_balance = opening
                closure.theoretical_balance = theoretical
                closure.difference = (
                    closure.counted_amount - theoretical
                )
                closure.closed_by = request.user
                closure.save()
                log_audit(
                    request, 'CASH_CLOSURE', 'CashClosure', str(closure.id),
                    after={'account': account.name, 'date': str(day),
                           'theoretical': theoretical,
                           'counted': closure.counted_amount,
                           'difference': closure.difference},
                )
                messages.success(
                    request, _("Clôture enregistrée. Écart : %(ecart)s %(dv)s.") % {
                        'ecart': closure.difference, 'dv': parametres.devise()},
                )
                return redirect('core:dashboard:closures')
    return render(request, 'dashboard/comptabilite/closure_form.html', {
        'form': form,
    })


# ---------------------------------------------------------------------------
# Paiements étudiants
# ---------------------------------------------------------------------------

COUNTER_ENROLL_ROLES = ('ASSISTANT_ADMIN', 'DIRECTION')


def _student_from_id(value):
    """Étudiant désigné par l'URL, ``None`` si l'identifiant est invalide."""
    if not value:
        return None
    try:
        return User.objects.filter(id=value).first()
    except (ValueError, ValidationError):
        return None


def _filtre_de_url(request, **valeurs):
    """L'queryString de l'écran, avec quelques valeurs changées.

    Un écran de caisse garde ses filtres d'une action à l'autre : après une
    inscription créée ou une grille encaissée, l'année académique choisie et
    l'année des mois doivent rester là où le poste de caisse les a mises.
    Une valeur à ``None`` retire le paramètre.
    """
    query = request.GET.copy()
    for cle, valeur in valeurs.items():
        if valeur is None:
            query.pop(cle, None)
        else:
            query[cle] = str(valeur)
    return f"?{query.urlencode()}" if query else ""  # i18n-exempt: paramètres d'URL


def _encaisser(request, *, enrollment, amount, method, account, paid_at, note,
               motif, period_year=None, period_month=None,
               submission_key=None):
    """Encaisse un paiement étudiant et pose l'écriture de caisse en vis-à-vis.

    Les deux écrans — un paiement, la grille des douze mois — passent par ici :
    une écriture, une caisse, une trace d'audit par règlement, jamais deux chemins
    qui pourraient diverger sur le même argent.
    """
    try:
        with db_transaction.atomic():
            enrollment = Enrollment.objects.select_for_update().select_related(
                'student', 'session__course'
            ).get(pk=enrollment.pk)
            if amount > enrollment.balance_due:
                raise ValidationError(
                    _("Le montant dépasse le reste à payer actualisé du dossier (%(montant)s %(dv)s).") % {
                        'montant': enrollment.balance_due,
                        'dv': parametres.devise()},
                )
            if motif == Payment.Motif.MONTHLY:
                expected = enrollment.monthly_amount_due(
                    period_year, period_month,
                )
                paid = Payment.objects.filter(
                    enrollment=enrollment,
                    period_year=period_year,
                    period_month=period_month,
                    status=Payment.Status.COMPLETED,
                ).aggregate(total=Sum('amount'))['total'] or 0
                if not expected or amount > max(expected - paid, 0):
                    raise ValidationError(
                        _("Le montant dépasse le reste actualisé de cette mensualité."),
                    )
            if submission_key and Payment.objects.filter(
                    submission_key=submission_key).exists():
                raise ValidationError(
                    _("Cette soumission a déjà été enregistrée."),
                )
            payment = Payment.objects.create(
                enrollment=enrollment, amount=amount, method=method,
                paid_at=paid_at, recorded_by=request.user, note=note,
                status=Payment.Status.COMPLETED, motif=motif,
                period_year=period_year, period_month=period_month,
                submission_key=submission_key,
            )
            category, _unused = TransactionCategory.objects.get_or_create(
                name='Paiements des étudiants',  # i18n-exempt: nom stocké en base, clé de get_or_create
                direction=TransactionCategory.Direction.IN,
            )
            cash = caisse.poster(
                caisse=account, montant=amount, sens=CashTransaction.Type.IN,
                libelle=_("Paiement étudiant %(reference)s") % {'reference': payment.reference},
                categorie=category,
                description=(
                    f"{enrollment.student.display_label} — "
                    f"{enrollment.session.course.title}"
                ),
                methode=method, survenu=paid_at,
                contrepartie=enrollment.student.display_label,
                statut=CashTransaction.Status.VALIDATED, note=note,
                agent=request.user, requete=request,
            )
            payment.transaction = cash
            payment.save(update_fields=['transaction'])
    except IntegrityError as error:
        if submission_key and Payment.objects.filter(
                submission_key=submission_key).exists():
            raise ValidationError(
                _("Cette soumission a déjà été enregistrée."),
            ) from error
        raise

    log_audit(
        request, 'PAYMENT_CREATE', 'Payment', str(payment.id),  # i18n-exempt: 'Payment' = nom de classe technique (audit)
        after={'amount': amount, 'reference': payment.reference,
               'enrollment': str(enrollment.id), 'transaction': cash.reference,
               'motif': motif, 'mois': period_month, 'annee': period_year,
               'balance_due': enrollment.balance_due},
    )
    return payment


@payment_write_required
def student_payment_create(request):
    student_param = (
        request.POST.get('student') if request.method == 'POST'
        else request.GET.get('student')
    ) or ''
    enrollment_param = request.GET.get('enrollment') or ''
    # Le guichet encaisse l'année en cours ; le filtre suit l'écran, y compris
    # après un refus de saisie, pour ne pas faire revenir toute la liste.
    annee = calendrier.depuis_la_requete(request)

    initial = {'paid_at': timezone.localtime().strftime('%Y-%m-%dT%H:%M')}
    if enrollment_param:
        linked = (
            Enrollment.objects.select_related('student')
            .filter(id=enrollment_param).first()
        )
        if linked:
            initial['enrollment'] = linked.id
            initial['student'] = linked.student_id
            student_param = student_param or str(linked.student_id)
    if student_param:
        initial['student'] = student_param

    mode = request.GET.get('mode') or request.POST.get('mode') or 'enrollment'
    if mode not in ('enrollment', 'monthly'):
        mode = 'enrollment'
    initial['motif'] = (
        Payment.Motif.MONTHLY if mode == 'monthly' else Payment.Motif.ENROLLMENT
    )
    # Simplification du parcours mensuel : avec un seul dossier encaissable, le
    # paiement le cible directement — plus d'étape de sélection.
    if mode == 'monthly' and initial.get('student'):
        dossiers = list(Enrollment.objects.select_related(
            'student', 'session__course',
        ).filter(
            student_id=initial['student'],
            status__in=PAYABLE_ENROLLMENT_STATUSES,
        ))
        if len(dossiers) == 1:
            initial['enrollment'] = dossiers[0].pk

    form = StudentPaymentForm(initial=initial, annee_academique=annee)
    counter_initial = {'student': student_param} if student_param else {}
    course_param = request.GET.get('course') or ''
    if course_param:
        counter_initial['course'] = course_param
    counter_form = CounterEnrollmentForm(
        prefix='inscription', initial=counter_initial,
        can_override_tariff=request.user.has_role('DIRECTION'),
    )

    if request.method == 'POST' and request.POST.get('form_kind') == 'enroll':
        counter_form = CounterEnrollmentForm(
            request.POST, prefix='inscription',
            can_override_tariff=request.user.has_role('DIRECTION'),
        )
        if counter_form.is_valid():
            try:
                with db_transaction.atomic():
                    creates_student = (
                        counter_form.cleaned_data.get('student') is None
                    )
                    enrollment = counter_form.save(request.user)
                    amount = counter_form.cleaned_data.get(
                        'first_payment_amount')
                    payment = None
                    if amount:
                        motif = counter_form.cleaned_data[
                            'first_payment_motif']
                        period_year = (
                            counter_form.cleaned_data.get(
                                'first_payment_year')
                            if motif == Payment.Motif.MONTHLY else None
                        )
                        period_month = (
                            counter_form.cleaned_data.get(
                                'first_payment_month')
                            if motif == Payment.Motif.MONTHLY else None
                        )
                        payment = _encaisser(
                            request,
                            enrollment=enrollment,
                            amount=amount,
                            method=counter_form.cleaned_data[
                                'first_payment_method'],
                            account=counter_form.cleaned_data[
                                'first_payment_account'],
                            paid_at=counter_form.cleaned_data[
                                'first_payment_paid_at'],
                            note='',
                            motif=motif,
                            period_year=period_year,
                            period_month=period_month,
                            submission_key=(
                                counter_form.cleaned_data['submission_key']
                                + ':first'
                            ),
                        )
            except IntegrityError:
                counter_form.add_error(
                    'session',
                    _("Ce dossier existe déjà pour ce groupe."),
                )
            except ValidationError as error:
                counter_form.add_error(None, error)
            else:
                if creates_student:
                    log_audit(
                        request, 'STUDENT_CREATE', 'User',
                        str(enrollment.student_id),
                        after={
                            'email': enrollment.student.email,
                            'code': enrollment.student.internal_code,
                            'enrollment': str(enrollment.id),
                            'source': 'guichet',
                        },
                    )
                log_audit(
                    request, 'ENROLLMENT_CREATE', 'Enrollment',
                    str(enrollment.id),
                    after={'student': str(enrollment.student_id),
                           'session': str(enrollment.session_id),
                           'net': enrollment.net_amount,
                           'status': enrollment.status,
                           'monthly_tariff': enrollment.monthly_tariff_amount,
                           'source': 'guichet'},
                )
                messages.success(
                    request,
                    _("Inscription créée.")
                    if payment is None else
                    _("Inscription et paiement enregistrés."),
                )
                if payment is not None:
                    return redirect(
                        'core:dashboard:payment-receipt',
                        payment_id=payment.id,
                    )
                return redirect(
                    'core:dashboard:enrollment-detail',
                    enrollment_id=enrollment.id,
                )
    elif request.method == 'POST':
        post_data = request.POST.copy()
        if (
            (post_data.get('mode') or 'enrollment') == 'monthly'
            and post_data.get('student')
            and not post_data.get('enrollment')
        ):
            dossiers = list(Enrollment.objects.select_related(
                'student', 'session__course',
            ).filter(
                student_id=post_data.get('student'),
                status__in=PAYABLE_ENROLLMENT_STATUSES,
            ))
            if len(dossiers) == 1:
                post_data['enrollment'] = str(dossiers[0].pk)
        form = StudentPaymentForm(post_data, annee_academique=annee)
        if form.is_valid():
            enrollment = form.cleaned_data['enrollment']
            amount = form.cleaned_data['amount']
            paid_at = form.cleaned_data['paid_at']

            try:
                payment = _encaisser(
                    request, enrollment=enrollment, amount=amount,
                    method=form.cleaned_data['method'],
                    account=form.cleaned_data['account'], paid_at=paid_at,
                    note=form.cleaned_data['note'],
                    motif=form.cleaned_data['motif'],
                    period_year=form.cleaned_data['period_year'],
                    period_month=form.cleaned_data['period_month'],
                    submission_key=form.cleaned_data['submission_key'],
                )
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(
                    request, _("Paiement %(reference)s enregistré. Reste à payer : %(reste)s %(dv)s.") % {
                        'reference': payment.reference,
                        'reste': enrollment.balance_due,
                        'dv': parametres.devise()},
                )
                return redirect('core:dashboard:payment-receipt',
                                payment_id=payment.id)

    enrolled_ids = Enrollment.objects.exclude(
        status=Enrollment.Status.CANCELLED,
    ).values_list('student_id', flat=True)
    selected_student = _student_from_id(student_param)
    enrollment_unique = bool(
        selected_student
        and selected_student.enrollments.filter(
            status__in=PAYABLE_ENROLLMENT_STATUSES,
        ).count() == 1
    )
    pending_enrollments = Enrollment.objects.none()
    if selected_student:
        pending_enrollments = (
            selected_student.enrollments
            .filter(status=Enrollment.Status.PENDING)
            .select_related('session__course')
            .order_by('-enrolled_at')
        )
    sans_inscription = User.objects.filter(
        roles__key=RoleKey.ETUDIANT,
        account_status=AccountStatus.ACTIVE,
    ).exclude(id__in=enrolled_ids).order_by('last_name', 'first_name')
    if annee is not None:
        # Un compte sans inscription n'est d'aucune année : le filtre le laisse
        # dehors, il rejoindra la liste sous « Toutes les années ».
        sans_inscription = sans_inscription.none()
    annees = calendrier.toutes_les_annees()
    return render(request, 'dashboard/comptabilite/payment_form.html', {
        'form': form,
        'counter_form': counter_form,
        'selected_student': selected_student,
        'pending_enrollments': pending_enrollments,
        'students_without_enrollment': sans_inscription,
        'annee_academique': annee,
        'annees': annees,
        'toutes': calendrier.TOUTES,
        'drapeau': (calendrier.drapeau(annee) if annee or not annees else ''),
        'can_enroll': (
            not request.user.is_elevated
            and request.user.has_any_role(*COUNTER_ENROLL_ROLES)
        ),
        'can_override_tariff': request.user.has_role('DIRECTION'),
        'mode': mode,
        'enrollment_unique': enrollment_unique,
    })


def _grille_des_mois(enrollment, annee):
    """Les douze mois de l'année, avec ce que la caisse a déjà encaissé.

    La mensualité proposée vient du dossier : net dû réparti sur la durée de la
    formation, donc la remise consentie est respectée. Un mois réglé en 2026 ne
    masque pas celui de 2027 — la grille est par année.
    """
    paiements = {}
    for paiement in enrollment.payments.filter(
        motif=Payment.Motif.MONTHLY,
        period_month__isnull=False,
        period_year=annee,
        status=Payment.Status.COMPLETED,
    ).order_by('-paid_at'):
        ligne = paiements.setdefault(paiement.period_month, {
            'montant': 0, 'dernier': paiement,
        })
        ligne['montant'] += paiement.amount
    lignes = []
    for numero, libelle in MOIS:
        attendu = enrollment.monthly_amount_due(annee, numero)
        paiements_mois = paiements.get(numero, {})
        verse = paiements_mois.get('montant', 0)
        reste = max(attendu - verse, 0)
        lignes.append({
            'numero': numero,
            'libelle': libelle,
            'montant': reste,
            'attendu': attendu,
            'verse': verse,
            'eligible': attendu > 0,
            'paye': attendu > 0 and reste == 0,
            'partiel': verse > 0 and reste > 0,
            'dernier': paiements_mois.get('dernier'),
        })
    frais = (
        enrollment.payments.filter(motif=Payment.Motif.ENROLLMENT)
        .exclude(status__in=[Payment.Status.CANCELLED,
                             Payment.Status.REFUNDED])
        .first()
    )
    return lignes, frais


def _frais_inscription_pratiqués(enrollment):
    """Le montant d'entrée le plus souvent encaissé sur cette formation."""
    cours = enrollment.session.course
    pratique = (
        Payment.objects.filter(enrollment__session__course=cours,
                               motif=Payment.Motif.ENROLLMENT)
        .values('amount').annotate(n=Count('id')).order_by('-n', 'amount')
        .first()
    )
    return pratique['amount'] if pratique else programme.FRAIS_INSCRIPTION


@role_required(*FINANCE_ROLES)
def payments_by_course(request):
    """Liste les paiements étudiants regroupés par formation.

    Un tableau récapitulatif par formation (effectif, payés, attendu, réglé,
    reste) puis le détail des paiements, filtrable par formation et par statut
    de paiement de l'étudiant dans cette formation.
    """
    cours = list(Course.objects.all().order_by('title'))
    course_id = (request.GET.get('course') or '').strip()
    etat = (request.GET.get('etat') or '').strip()
    if etat not in ('', 'paye', 'non_paye'):
        etat = ''

    inscriptions = Enrollment.objects.filter(
        session__course__isnull=False
    ).select_related('session__course', 'student')
    paiements = Payment.objects.filter(
        status=Payment.Status.COMPLETED,
        enrollment__session__course__isnull=False,
    ).select_related(
        'enrollment__student', 'enrollment__session__course'
    ).order_by('-paid_at', 'enrollment__student__last_name')

    par_cours_inscriptions = defaultdict(list)
    for dossier in inscriptions:
        par_cours_inscriptions[dossier.session.course_id].append(dossier)
    par_cours_paiements = defaultdict(list)
    for paiement in paiements:
        par_cours_paiements[
            paiement.enrollment.session.course_id].append(paiement)

    groupes = []
    for course in cours:
        dossiers = par_cours_inscriptions.get(course.pk, [])
        reglements = par_cours_paiements.get(course.pk, [])
        if not dossiers and not reglements:
            continue
        etudiants = {d.student_id: d.student for d in dossiers}
        for p in reglements:
            etudiants.setdefault(p.enrollment.student_id, p.enrollment.student)
        payants = {p.enrollment.student_id for p in reglements}
        attendu = sum(d.total_due for d in dossiers)
        regle = sum(p.amount for p in reglements)
        reste = max(attendu - regle, 0)
        lignes_paiements = reglements
        if etat == 'paye':
            lignes_paiements = [
                p for p in reglements if p.enrollment.student_id in payants]
        elif etat == 'non_paye':
            lignes_paiements = [
                p for p in reglements if p.enrollment.student_id not in payants]
        groupes.append({
            'course': course,
            'effectif': len(etudiants),
            'payants': len(payants),
            'non_payants': len(etudiants) - len(payants),
            'attendu': attendu,
            'regle': regle,
            'reste': reste,
            'paiements': lignes_paiements,
        })

    if course_id:
        groupes = [g for g in groupes if str(g['course'].pk) == course_id]

    if request.GET.get('export') == 'csv':
        reponse = HttpResponse(content_type='text/csv; charset=utf-8')
        reponse['Content-Disposition'] = (
            'attachment; filename="paiements_par_formation.csv"')
        ecrivain = csv.writer(reponse, delimiter=';')
        ecrivain.writerow([
            'Formation', 'Date', 'Étudiant', 'Code interne', 'Référence',
            'Motif', 'Année', 'Mois', 'Montant (FCFA)',
        ])
        for groupe in groupes:
            for p in groupe['paiements']:
                ecrivain.writerow([
                    groupe['course'].title,
                    timezone.localdate(p.paid_at).isoformat(),
                    p.enrollment.student.display_label,
                    p.enrollment.student.internal_code or '',
                    p.reference,
                    p.get_motif_display(),
                    p.period_year or '',
                    p.period_month or '',
                    p.amount,
                ])
        return reponse

    return render(request, 'dashboard/comptabilite/payments_by_course.html', {
        'groupes': groupes,
        'courses': [g['course'] for g in groupes],
        'course_filter': course_id,
        'etat_filter': etat,
        'total_regle': sum(g['regle'] for g in groupes),
        'total_attendu': sum(g['attendu'] for g in groupes),
        'total_reste': sum(g['reste'] for g in groupes),
        'total_paiements': sum(len(g['paiements']) for g in groupes),
    })


@payment_write_required
def student_payment_months(request):
    """La grille : l'assistant coche les mois réglés et encaisse d'un coup."""
    etudiant_param = (
        request.POST.get('student') if request.method == 'POST'
        else request.GET.get('student')) or ''
    dossier_param = request.GET.get('enrollment') or ''
    brut_annee = request.GET.get('annee') or ''
    annee = int(brut_annee) if brut_annee.isdigit() else timezone.localdate().year
    # Deux calendriers se côtoient sur cet écran : l'année des douze mois réglés
    # et l'année académique posée par la direction, qui décide quels dossiers et
    # quels étudiants sont proposés.
    annee_academique = calendrier.depuis_la_requete(request)

    initial = {'student': etudiant_param} if etudiant_param else {}
    dossier = None
    lignes = None
    frais = None

    if request.method == 'POST':
        form = PaymentMonthsForm(request.POST, annee_academique=annee_academique)
        if form.is_valid():
            dossier = form.cleaned_data['enrollment']
            annee = form.cleaned_data['annee']
            now = timezone.localtime()
            regles = []
            try:
                with db_transaction.atomic():
                    for ligne in form.lignes:
                        # The receipt is dated now; the selected month is the period covered.
                        regles.append(_encaisser(
                            request, enrollment=dossier, amount=ligne['montant'],
                            method=form.cleaned_data['method'],
                            account=form.cleaned_data['account'], paid_at=now,
                            note=form.cleaned_data['note'], motif=ligne['motif'],
                            period_year=ligne['annee'], period_month=ligne['mois'],
                            submission_key=(
                                f"{form.cleaned_data['submission_key']}:"
                                f"{ligne['annee'] or 'frais'}:"
                                f"{ligne['mois'] or 'unique'}"
                            ),
                        ))
            except ValidationError as error:
                form.add_error(None, error)
            else:
                total = sum(regle.amount for regle in regles)
                messages.success(
                    request,
                    _("%(nb)s paiement(s) enregistré(s) · %(total)s %(dv)s encaissés · reste %(reste)s %(dv)s.") % {
                        'nb': len(regles), 'total': total,
                        'reste': dossier.balance_due, 'dv': parametres.devise()},
                )
                return redirect(
                    reverse('core:dashboard:payment-months')
                    + _filtre_de_url(request, student=dossier.student_id,
                                     enrollment=dossier.id, annee=annee)
                )
        dossier = form.cleaned_data.get('enrollment')
        annee = form.cleaned_data.get('annee') or annee
    else:
        if dossier_param:
            dossier = (Enrollment.objects.select_related('student', 'session__course')
                       .filter(id=dossier_param).first())
            if dossier:
                etudiant_param = str(dossier.student_id)
                initial = {
                    'student': etudiant_param, 'enrollment': str(dossier.id),
                    'annee': annee,
                    'account': CashAccount.objects.filter(active=True).first(),
                }
        form = PaymentMonthsForm(initial=initial,
                                 annee_academique=annee_academique)

    if dossier:
        lignes, frais = _grille_des_mois(dossier, annee)
        frais_montant = (frais.amount if frais
                         else _frais_inscription_pratiqués(dossier))
    else:
        frais_montant = programme.FRAIS_INSCRIPTION

    enrolled_ids = Enrollment.objects.exclude(
        status=Enrollment.Status.CANCELLED,
    ).values_list('student_id', flat=True)
    selected_student = _student_from_id(etudiant_param)
    sans_inscription = User.objects.filter(
        roles__key=RoleKey.ETUDIANT,
        account_status=AccountStatus.ACTIVE,
    ).exclude(id__in=enrolled_ids).order_by('last_name', 'first_name')
    if annee_academique is not None:
        # Un compte sans inscription n'est d'aucune année : le filtre le laisse
        # dehors, il rejoindra la liste sous « Toutes les années ».
        sans_inscription = sans_inscription.none()
    annees = calendrier.toutes_les_annees()
    return render(request, 'dashboard/comptabilite/payment_months.html', {
        'form': form,
        'lignes': lignes,
        'frais': frais,
        'frais_montant': frais_montant,
        'dossier': dossier,
        'annee': annee,
        'annee_academique': annee_academique,
        'annees': annees,
        'toutes': calendrier.TOUTES,
        'drapeau': (calendrier.drapeau(annee_academique)
                    if annee_academique or not annees else ''),
        'selected_student': selected_student,
        'mensualite': mensualite_attendue(dossier) if dossier else 0,
        'students_without_enrollment': sans_inscription,
    })


@role_required(*FINANCE_ROLES, 'ETUDIANT')
def payment_receipt(request, payment_id):
    payment = get_object_or_404(
        Payment.objects.select_related(
            'enrollment__student', 'enrollment__session__course',
            'recorded_by', 'transaction__account',
        ),
        id=payment_id,
    )
    user = request.user
    if not (
        user.has_any_role('ASSISTANT_ADMIN', 'DIRECTION', 'SUPER_ADMIN', 'ADMIN') or
        payment.enrollment.student_id == user.id
    ):
        return HttpResponseForbidden(_("Accès au reçu non autorisé."))
    log_audit(request, 'PAYMENT_RECEIPT', 'Payment', str(payment.id))  # i18n-exempt: 'Payment' = nom de classe technique (audit)
    return render(request, 'dashboard/comptabilite/receipt.html', {
        'payment': payment,
        'enrollment': payment.enrollment,
        'student': payment.enrollment.student,
        'printed_at': timezone.now(),
    })
