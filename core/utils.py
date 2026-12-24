import logging
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.mail import send_mail
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import parametres
from .data_tools import cle_personne, niveau_ressemblance
from .eleves_import import SUFFIXE_SANSDRESSE
from .models import (
    AccountStatus, AuditLog, CourseSession, Enrollment, Notification, Payment,
    RoleKey, ScholarshipApplication, TrainerCheckIn, TrainerPayoutRequest, User,
)

logger = logging.getLogger(__name__)

# Tout rôle autre qu'étudiant désigne un membre du staff. La liste est dérivée
# de l'énumération pour qu'un rôle ajouté plus tard soit compté sans retouche.
STAFF_ROLE_KEYS = tuple(
    key for key in RoleKey.values if key != RoleKey.ETUDIANT
)


def students_count(*, only_active: bool = False):
    """Le nombre de comptes portant le rôle étudiant.

    Un compte qui cumule étudiant et encadrement ne compte qu'une fois : la
    jointure sur les rôles multiplierait sinon les lignes. « only_active »
    restreint aux comptes approuvés, ce que les tableaux de bord appellent
    « étudiants actifs ».
    """
    comptes = User.objects.filter(roles__key=RoleKey.ETUDIANT)
    if only_active:
        comptes = comptes.filter(account_status=AccountStatus.ACTIVE)
    return comptes.distinct().count()


def doublon_importe(user):
    """Compte importé du même élève, encore porteur de paiements validés.

    L'import précède souvent l'ouverture du compte par l'élève : deux comptes
    portant le même nom coexistent alors. Tant que l'argent n'a pas été rapproché,
    approuver le second compte créerait une inscription vide dont le tableau de
    bord afficherait « total payé : 0 » alors que les encaissements existent.
    La clé de nom tolère la casse et les accents, mais pas l'approximation : un
    homonyme sans paiement n'est pas un doublon.
    """
    return doublon_pour_nom(user.first_name, user.last_name, exclure=user.pk)


def doublon_pour_nom(prenom, nom, *, exclure=None):
    """Compte importé du même nom, encore porteur de paiements validés."""
    cle = cle_personne(f'{prenom} {nom}')
    if not cle:
        return None
    candidats = User.objects.filter(
        email__endswith=SUFFIXE_SANSDRESSE,
        enrollments__payments__status=Payment.Status.COMPLETED,
    )
    if exclure:
        candidats = candidats.exclude(pk=exclure)
    for candidat in candidats.distinct():
        if cle_personne(f'{candidat.first_name} {candidat.last_name}') == cle:
            return candidat
    return None


def rapprocher_comptes(compte_reel, compte_importe):
    """Transfère les inscriptions et les paiements du compte importé.

    Appelé depuis l'approbation d'une demande, avec le consentement explicite
    de l'approbateur. Aucune écriture n'est supprimée : une inscription déjà
    présente sur le compte réel reçoit les paiements de l'inscription doublon,
    qui est annulée pour conserver l'historique. Le compte importé est désactivé.
    """
    resume = {
        'inscriptions_transferees': 0,
        'inscriptions_annulees': 0,
        'paiements': 0,
        'montant': 0,
    }
    for inscription in list(compte_importe.enrollments.all()):
        paiements = list(inscription.payments.all())
        cible = compte_reel.enrollments.filter(
            session_id=inscription.session_id
        ).exclude(pk=inscription.pk).first()
        if cible:
            for paiement in paiements:
                paiement.enrollment = cible
                paiement.save(update_fields=['enrollment'])
            inscription.status = Enrollment.Status.CANCELLED
            note = _("Paiements transférés vers le compte %(email)s le %(date)s.")
            texte = note % {
                'email': compte_reel.email,
                'date': timezone.localdate().isoformat(),
            }
            inscription.notes = '\n'.join(
                partie for partie in (inscription.notes, texte) if partie
            )
            inscription.save(update_fields=['status', 'notes', 'updated_at'])
            resume['inscriptions_annulees'] += 1
        else:
            inscription.student = compte_reel
            inscription.save(update_fields=['student', 'updated_at'])
            resume['inscriptions_transferees'] += 1
        resume['paiements'] += len(paiements)
        resume['montant'] += sum(
            paiement.amount for paiement in paiements
            if paiement.status == Payment.Status.COMPLETED
        )

    compte_importe.account_status = AccountStatus.DISABLED
    compte_importe.disabled_at = timezone.now()
    compte_importe.save(update_fields=['account_status', 'disabled_at'])
    return resume


def groupes_doublons():
    """Comptes homonymes à examiner, avec leur situation financière.

    Les homonymes exacts et les ressemblances probables sont regroupés. Chaque
    compte porte ``nb_inscriptions``, ``nb_paiements`` et ``total_paye`` pour
    que l'administrateur voie immédiatement où se trouve l'argent avant de
    choisir le compte à conserver.
    """
    comptes = list(
        User.objects.annotate(
            nb_inscriptions=Count(
                'enrollments',
                filter=~Q(enrollments__status=Enrollment.Status.CANCELLED),
                distinct=True,
            ),
            nb_paiements=Count(
                'enrollments__payments',
                filter=Q(
                    enrollments__payments__status=Payment.Status.COMPLETED
                ),
                distinct=True,
            ),
            total_paye=Coalesce(
                Sum(
                    'enrollments__payments__amount',
                    filter=Q(
                        enrollments__payments__status=Payment.Status.COMPLETED
                    ),
                ),
                0,
            ),
        ).prefetch_related('roles').order_by('last_name', 'first_name')
    )

    par_cle = defaultdict(list)
    for compte in comptes:
        cle = cle_personne(f'{compte.first_name} {compte.last_name}')
        if cle:
            par_cle[cle].append(compte)

    cles = list(par_cle)
    parent = {cle: cle for cle in cles}

    def racine(cle):
        while parent[cle] != cle:
            parent[cle] = parent[parent[cle]]
            cle = parent[cle]
        return cle

    for index, cle in enumerate(cles):
        for autre in cles[index + 1:]:
            if any(
                niveau_ressemblance(
                    f'{membre.first_name} {membre.last_name}',
                    f'{candidat.first_name} {candidat.last_name}',
                ) == 'probable'
                for membre in par_cle[cle]
                for candidat in par_cle[autre]
            ):
                parent[racine(autre)] = racine(cle)

    groupes = defaultdict(list)
    for cle in cles:
        groupes[racine(cle)].extend(par_cle[cle])

    resultats = []
    for membres in groupes.values():
        if len(membres) < 2:
            continue
        exact = len({
            cle_personne(f'{m.first_name} {m.last_name}') for m in membres
        }) == 1
        resultats.append({
            'type': 'exact' if exact else 'probable',
            'membres': membres,
            'total': sum(m.total_paye or 0 for m in membres),
        })
    return sorted(resultats, key=lambda groupe: (-groupe['total'], groupe['type']))


def compte_reel_a_paiements(prenom, nom):
    """Compte ouvert par l'élève lui-même, déjà porteur d'encaissements.

    Symétrique de ``doublon_pour_nom`` : sert à l'import, qui ne doit pas ouvrir
    un second compte au même nom alors que l'élève a déjà payé sur le sien.
    """
    cle = cle_personne(f'{prenom} {nom}')
    if not cle:
        return None
    candidats = User.objects.exclude(
        email__endswith=SUFFIXE_SANSDRESSE
    ).filter(
        enrollments__payments__status=Payment.Status.COMPLETED,
    ).distinct()
    for candidat in candidats:
        if cle_personne(f'{candidat.first_name} {candidat.last_name}') == cle:
            return candidat
    return None


def platform_counts():
    """Les trois nombres affichés en tête des tableaux de bord.

    « Utilisateurs » compte tous les comptes, y compris ceux en attente
    d'approbation. « Étudiants » ne retient que les comptes portant le rôle
    étudiant. « Staff » retient tout compte portant au moins un autre rôle :
    un compte sans rôle n'est donc ni étudiant ni staff.
    """
    return {
        'total_users': User.objects.count(),
        'total_students': students_count(),
        'total_staff': User.objects.filter(
            roles__key__in=STAFF_ROLE_KEYS
        ).distinct().count(),
    }


# Part conventionnelle du formateur : 30 % des paiements validés des étudiants
# de ses groupes. Ce sont des indicateurs de pilotage : aucun montant n'est
# versé, engagé ou écrit en caisse par ce calcul.
TAUX_SALAIRE_FORMATEUR = Decimal('0.30')


def part_salaire_formateur(montant_paye):
    """La part de 30 %, arrondie à l'unité monétaire la plus proche."""
    part = Decimal(montant_paye or 0) * TAUX_SALAIRE_FORMATEUR
    return int(part.quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def salaire_formateur(user):
    """Total encaissé, part estimée et pénalités de retard du formateur."""
    total = Payment.objects.filter(
        status=Payment.Status.COMPLETED,
        enrollment__session__formateurs=user,
    ).aggregate(total=Sum('amount'))['total'] or 0
    penalites = TrainerCheckIn.objects.filter(
        trainer=user,
    ).aggregate(total=Sum('penalite'))['total'] or 0
    return {
        'payments_total': total,
        'salary': max(0, part_salaire_formateur(total) - penalites),
        'penalites': penalites,
    }


def solde_formateur(user):
    """Solde réellement disponible pour une demande de paiement de salaire.

    Le revenu estimé (30 % des paiements validés des groupes du formateur,
    pénalités de retard déduites) diminue des demandes déjà engagées ou
    payées : un même montant ne peut donc pas être retiré deux fois.
    """
    calcul = salaire_formateur(user)
    engage = TrainerPayoutRequest.objects.filter(
        trainer=user,
        status__in=[
            TrainerPayoutRequest.Status.PENDING,
            TrainerPayoutRequest.Status.APPROVED,
            TrainerPayoutRequest.Status.PAID,
        ],
    ).aggregate(total=Sum('amount'))['total'] or 0
    return {
        **calcul,
        'engage': engage,
        'disponible': max(0, calcul['salary'] - engage),
    }


def salaires_formateurs():
    """Une ligne par formateur avec son périmètre et sa part de 30 %.

    Un groupe confié à plusieurs formateurs compte pour chacun : la part n'est
    pas divisée entre collègues. Comme dans les autres indicateurs financiers,
    seuls les paiements validés sont retenus.
    """
    par_formateur = {}
    for ligne in (
        Payment.objects.filter(
            status=Payment.Status.COMPLETED,
            enrollment__session__formateurs__isnull=False,
        )
        .values('enrollment__session__formateurs')
        .annotate(
            total=Sum('amount'),
            students=Count('enrollment__student', distinct=True),
        )
    ):
        par_formateur[ligne['enrollment__session__formateurs']] = ligne

    groupes_par_formateur = dict(
        CourseSession.objects.filter(formateurs__isnull=False)
        .values('formateurs')
        .annotate(total=Count('id', distinct=True))
        .values_list('formateurs', 'total')
    )

    formateurs = User.objects.filter(
        roles__key=RoleKey.FORMATEUR
    ).distinct().order_by('first_name', 'last_name', 'email')

    lignes = []
    for formateur in formateurs:
        stats = par_formateur.get(formateur.id, {})
        total = stats.get('total') or 0
        calc = salaire_formateur(formateur)
        lignes.append({
            'formateur': formateur,
            'sessions': groupes_par_formateur.get(formateur.id, 0),
            'students': stats.get('students') or 0,
            'payments_total': total,
            'salary': calc['salary'],
            'penalites': calc['penalites'],
        })
    return lignes


def outstanding_receivables():
    """Somme des restes à payer, dossier par dossier.

    Un trop-perçu sur un dossier ne doit pas réduire la dette d'un autre :
    on additionne donc ``max(total dû - payé, 0)`` pour chaque inscription active.
    """
    paid = Payment.objects.filter(
        enrollment=OuterRef('pk'),
        status=Payment.Status.COMPLETED,
    ).values('enrollment').annotate(total=Sum('amount')).values('total')

    dossiers = Enrollment.objects.filter(
        status=Enrollment.Status.ACTIVE
    ).select_related(
        'session__course'
    ).annotate(
        paid_total=Coalesce(
            Subquery(paid, output_field=IntegerField()), Value(0)
        )
    )
    return sum(
        max(dossier.total_due - dossier.paid_total, 0)
        for dossier in dossiers
    )


def enrollments_waiting_validation(limit=10):
    """Inscriptions ouvertes au guichet, en attente d'une validation.

    La file est la même sur chaque tableau de bord habilité à valider :
    direction, caisse, supervision pédagogique, super administrateur.
    """
    return (
        Enrollment.objects.filter(status=Enrollment.Status.PENDING)
        .select_related('student', 'session__course')
        .order_by('enrolled_at')[:limit]
    )


def get_client_ip(request):
    x_forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded:
        return x_forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def log_audit(request, action, entity_type, entity_id,
              before=None, after=None):
    actor = request.user if request and hasattr(request, 'user') and request.user.is_authenticated else None
    ip = get_client_ip(request) if request else None
    AuditLog.objects.create(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        before_summary=before,
        after_summary=after,
        ip_address=ip,
    )


def notifier_changement_statut_bourse(application, statut_precedent,
                                      request=None):
    """Notifie le candidat d'un changement de statut, dans l'application et par e-mail.

    La notification interne est écrite même si le courrier échoue : le candidat
    la retrouvera dans son espace. ``sent_at`` n'est renseigné que si l'e-mail
    est effectivement parti, pour ne pas laisser croire à un envoi réussi.
    """
    destinataire = (
        application.applicant_user.email
        if application.applicant_user else application.email
    )
    if not destinataire:
        return False

    libelles = dict(ScholarshipApplication.Status.choices)
    contexte = {
        'reference': application.reference,
        'avant': libelles.get(statut_precedent, statut_precedent),
        'apres': application.get_status_display(),
        'nom': parametres.nom(),
    }
    titre = _("Décision sur votre candidature de bourse")
    message = _(
        "Le statut de votre candidature %(reference)s est passé de %(avant)s à %(apres)s."
    ) % contexte

    suivi = reverse('core:bourses:scholarship-tracking')
    if request is not None:
        suivi = request.build_absolute_uri(suivi)
    corps = "\n\n".join(str(partie) for partie in [
        _("Bonjour,"),
        message,
        _("Vous pouvez suivre votre dossier à l’adresse %(url)s avec la référence %(reference)s et le jeton %(jeton)s.") % {
            'url': suivi,
            'reference': application.reference,
            'jeton': application.tracking_token,
        },
        _("Cordialement,"),
        contexte['nom'],
    ])

    notification = Notification.objects.create(
        user=application.applicant_user,
        email=destinataire,
        title=str(titre),
        message=message,
        notification_type=Notification.Type.SCHOLARSHIP_STATUS,
    )
    try:
        envoye = send_mail(
            _("%(reference)s — %(statut)s — %(nom)s") % {
                'reference': application.reference,
                'statut': contexte['apres'],
                'nom': contexte['nom'],
            },
            corps,
            None,
            [destinataire],
            fail_silently=False,
        )
    except Exception:
        logger.exception("Envoi du mail de décision de bourse impossible")  # i18n-exempt: ligne de log interne, jamais affichée
        envoye = 0
    if envoye:
        notification.sent_at = timezone.now()
        notification.save(update_fields=['sent_at'])
    return bool(envoye)
