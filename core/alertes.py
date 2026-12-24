"""Évaluation des seuils d'alerte et notification des responsables.

Les seuils sont configurables depuis l'écran « Alertes de seuils ». Quand une
valeur dépasse son seuil, une notification est créée pour chaque responsable
activé : la cloche s'allume et le signal ``post_save`` pousse l'alerte (avec
sonnerie) sur les appareils abonnés. L'état persistant évite de répéter la
même alerte à chaque page.
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import (
    AccountStatus, AccessRequest, AlertState, AlertThreshold, CashAccount,
    CashTransaction, Enrollment, Notification, PasswordResetRequest, Payment,
    RoleKey, ScholarshipApplication, TrainerCheckIn, User,
)
from .utils import salaires_formateurs

# Rôles auxquels les alertes de pilotage sont adressées.
ALERT_ROLES = (
    RoleKey.SUPER_ADMIN, RoleKey.ADMIN, RoleKey.DIRECTION,
    RoleKey.ASSISTANT_ADMIN, RoleKey.COMPTABLE,
)

# Catégories de dépenses considérées comme des salaires versés.
CATEGORIES_SALAIRES = (
    'Salaires', 'Paiements des formateurs', 'Avances sur salaire',  # i18n-exempt: noms en base
)

# Délai minimal entre deux rappels d'une alerte qui demeure active.
RAPPEL = timedelta(hours=24)


def _destinataires():
    return User.objects.filter(
        roles__key__in=ALERT_ROLES,
        account_status=AccountStatus.ACTIVE,
    ).distinct()


def _impayes_mois_courant():
    """(nombre d'étudiants actifs en retard, montant restant) pour le mois."""
    today = timezone.localdate()
    year, month = today.year, today.month
    reste_par_etudiant = {}
    for dossier in Enrollment.objects.filter(
        status=Enrollment.Status.ACTIVE
    ).select_related('session__course').prefetch_related('payments'):
        attendu = dossier.monthly_amount_due(year, month)
        if attendu <= 0:
            continue
        regle = sum(
            p.amount for p in dossier.payments.all()
            if p.status == Payment.Status.COMPLETED
            and p.period_year == year and p.period_month == month
        )
        reste = max(attendu - regle, 0)
        if reste > 0:
            reste_par_etudiant[dossier.student_id] = (
                reste_par_etudiant.get(dossier.student_id, 0) + reste
            )
    return len(reste_par_etudiant), sum(reste_par_etudiant.values())


def _salaires_impayes():
    """(montant estimé non réglé, nombre de formateurs concernés)."""
    total_estime = sum(ligne['salary'] for ligne in salaires_formateurs())
    lignes = salaires_formateurs()
    total_estime = sum(ligne['salary'] for ligne in lignes)
    total_paye = CashTransaction.objects.filter(
        tx_type=CashTransaction.Type.OUT,
        status=CashTransaction.Status.VALIDATED,
        category__name__in=CATEGORIES_SALAIRES,
    ).aggregate(total=Sum('amount'))['total'] or 0
    return max(total_estime - total_paye, 0), sum(
        1 for ligne in lignes if ligne['salary'] > 0
    )


def _comptes_negatifs():
    return sum(
        1 for compte in CashAccount.objects.filter(active=True)
        if compte.balance_at() < 0
    )


def mesures():
    """Valeur et libellé explicite de chaque seuil, pour l'écran de suivi."""
    today = timezone.localdate()
    nb_impayes, montant_impayes = _impayes_mois_courant()
    montant_salaires, nb_formateurs = _salaires_impayes()
    return {
        'impayes_mois_courant': (
            nb_impayes,
            _("%(n)s étudiant(s), %(montant)s FCFA restants") % {
                'n': nb_impayes, 'montant': montant_impayes,
            },
        ),
        'salaires_impayes': (
            montant_salaires,
            _("%(montant)s FCFA non réglés (%(n)s formateur(s))") % {
                'montant': montant_salaires, 'n': nb_formateurs,
            },
        ),
        'inscriptions_attente': (
            Enrollment.objects.filter(status=Enrollment.Status.PENDING).count(),
            _("Inscriptions en attente"),
        ),
        'demandes_acces': (
            AccessRequest.objects.filter(
                status=AccessRequest.Status.PENDING).count(),
            _("Demandes d'accès en attente"),
        ),
        'bourses_attente': (
            ScholarshipApplication.objects.filter(
                status=ScholarshipApplication.Status.SUBMITTED).count(),
            _("Candidatures à instruire"),
        ),
        'reinitialisations_attente': (
            PasswordResetRequest.objects.filter(
                status=PasswordResetRequest.Status.PENDING).count(),
            _("Réinitialisations à vérifier"),
        ),
        'ecritures_brouillon': (
            CashTransaction.objects.filter(
                status=CashTransaction.Status.DRAFT).count(),
            _("Écritures en brouillon"),
        ),
        'retards_formateurs': (
            TrainerCheckIn.objects.filter(
                date__year=today.year, date__month=today.month,
                retard_minutes__gt=0,
            ).count(),
            _("Retards de formateurs ce mois"),
        ),
        'comptes_negatifs': (
            _comptes_negatifs(),
            _("Caisses à solde négatif"),
        ),
    }


def _lien(link_name):
    if not link_name:
        return ''
    try:
        return reverse('core:dashboard:' + link_name)
    except Exception:
        return ''


def _message_alerte(threshold, valeur, detail):
    unite = '' if threshold.unite == AlertThreshold.Unite.NOMBRE else ' FCFA'
    return _(
        "Seuil dépassé : %(label)s — %(valeur)s%(unite)s (seuil : %(seuil)s%(unite)s). %(detail)s."
    ) % {
        'label': threshold.label,
        'valeur': valeur,
        'unite': unite,
        'seuil': threshold.seuil,
        'detail': detail,
    }


def evaluer_alertes():
    """Compare les mesures aux seuils et émet les notifications nécessaires.

    Renvoie la liste des alertes actives sous forme de dictionnaires.
    """
    mesures_courantes = mesures()
    maintenant = timezone.now()
    destinataires = list(_destinataires())
    actives = []

    for threshold in AlertThreshold.objects.filter(active=True):
        etat, _cree = AlertState.objects.get_or_create(threshold=threshold)
        valeur, detail = mesures_courantes.get(threshold.key, (0, ''))
        depasse = valeur > threshold.seuil

        with transaction.atomic():
            etat = AlertState.objects.select_for_update().get(pk=etat.pk)
            etat.valeur = valeur
            notifier = False
            if depasse:
                if not etat.en_alerte:
                    etat.en_alerte = True
                    etat.depuis = maintenant
                    notifier = True
                elif (
                    etat.derniere_notification is None
                    or maintenant - etat.derniere_notification >= RAPPEL
                ):
                    notifier = True
                if notifier:
                    etat.derniere_notification = maintenant
            else:
                if etat.en_alerte:
                    etat.en_alerte = False
                    etat.resolue_le = maintenant
                    etat.depuis = None
                etat.derniere_notification = None
            etat.save()
        if notifier and destinataires:
            titre = _("Alerte : %(label)s") % {'label': threshold.label}
            message = _message_alerte(threshold, valeur, detail)
            lien = _lien(threshold.link_name)
            for destinataire in destinataires:
                Notification.objects.create(
                    user=destinataire,
                    title=str(titre),
                    message=str(message),
                    link=lien,
                    notification_type=Notification.Type.ALERT_SEUIL,
                )
        if depasse:
            actives.append({
                'threshold': threshold,
                'valeur': valeur,
                'detail': detail,
                'depuis': etat.depuis,
                'derniere_notification': etat.derniere_notification,
            })
    return actives
