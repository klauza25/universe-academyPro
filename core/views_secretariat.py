"""Dashboard Secrétariat : étudiants, inscriptions, dossiers et documents."""
import logging
import mimetypes

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, Sum
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from . import annee_academique, parametres
from .decorators import business_write_required, enrollment_validation_required, role_required
from .forms import (
    AvatarForm, EnrollmentForm, EnrollmentMonthlyPaymentForm,
    FRAIS_INSCRIPTION, NewEnrollmentForm, QuickEnrollmentForm,
    StudentDocumentForm, StudentEditForm, StudentGroupForm, StudentForm,
)
from .models import (
    Course, CourseSession, Enrollment, Payment, PaymentPause, Role,
    StudentDocument, User, UserRole, AccountStatus, Prospect, RoleKey, AuditLog,
    MOIS,
)
from .utils import log_audit
from .views_auth import lien_activation_compte
from .views_profile import changer_avatar

logger = logging.getLogger(__name__)
SECRETARIAT_ROLES = ('ASSISTANT_ADMIN', 'DIRECTION')


def _students_queryset():
    return User.objects.filter(roles__key=RoleKey.ETUDIANT).distinct()


@role_required(*SECRETARIAT_ROLES)
def student_list(request):
    """Les dossiers, posés sur l'année académique en cours par défaut.

    Sans année écrite par la direction, la liste garde toutes les années : le
    filtre ne peut pas inventer de calendrier ni vider l'écran.
    """
    total_etudiants = _students_queryset().count()
    students = _students_queryset().prefetch_related('roles')
    query = (request.GET.get('q') or '').strip()
    status = (request.GET.get('status') or AccountStatus.ACTIVE).strip()
    if status == 'all':
        status = ''
    course_id = request.GET.get('course') or ''
    paiement = request.GET.get('paiement') or ''
    paiement_vue = request.GET.get('paiement_vue') == '1'
    annee = annee_academique.depuis_la_requete(request)
    if paiement_vue:
        # Le bouton « Paiement » liste uniquement les étudiants actifs.
        status = AccountStatus.ACTIVE
        students = students.filter(
            account_status=AccountStatus.ACTIVE,
            enrollments__status=Enrollment.Status.ACTIVE,
        ).distinct()
    if query:
        students = students.filter(
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(email__icontains=query) |
            Q(internal_code__icontains=query)
        )
    if status:
        students = students.filter(account_status=status)
    students = annee_academique.fil_etudiants(
        students, annee,
        extra=(Q(enrollments__session__course_id=course_id) if course_id else None),
    )

    if paiement in ('paye', 'non_paye', 'solde', 'reste'):
        retenus = []
        for etudiant in students.prefetch_related(
                'enrollments__payments').order_by('last_name', 'first_name'):
            dossiers = list(etudiant.enrollments.all())
            a_paye = any(
                p.status == Payment.Status.COMPLETED
                for dossier in dossiers
                for p in dossier.payments.all()
            )
            avec_reste = any(dossier.balance_due > 0 for dossier in dossiers)
            if (
                (paiement == 'paye' and a_paye)
                or (paiement == 'non_paye' and not a_paye)
                or (paiement == 'solde' and dossiers and not avec_reste)
                or (paiement == 'reste' and avec_reste)
            ):
                retenus.append(etudiant.pk)
        students = students.filter(pk__in=retenus)

    paginator = Paginator(students.order_by('last_name', 'first_name'), 20)
    page = paginator.get_page(request.GET.get('page', 1))

    # Statut du mois en cours, aligné en regard de chaque nom quand la vue
    # « Paiement » est activée (ou qu'un filtre de paiement est posé).
    paiement_mois = {}
    if paiement_vue or paiement:
        aujourd_hui = timezone.localdate()
        annee_courante, mois_courant = aujourd_hui.year, aujourd_hui.month
        for etudiant in page.object_list.prefetch_related(
                'enrollments__session__course', 'enrollments__payments'):
            dossiers = [
                d for d in etudiant.enrollments.all()
                if d.status == Enrollment.Status.ACTIVE
                and (not course_id or str(d.session.course_id) == course_id)
            ]
            attendu = sum(
                d.monthly_amount_due(annee_courante, mois_courant)
                for d in dossiers
            )
            regle = sum(
                p.amount for d in dossiers
                for p in d.payments.all()
                if p.status == Payment.Status.COMPLETED
                and p.period_year == annee_courante
                and p.period_month == mois_courant
            )
            reste = max(attendu - regle, 0)
            pause = next(
                (d.pause_active() for d in dossiers if d.pause_active()),
                None,
            )
            if pause:
                statut = 'pause'
            elif attendu <= 0:
                statut = 'not_due'
            elif reste <= 0:
                statut = 'paye'
            elif regle > 0:
                statut = 'partiel'
            else:
                statut = 'impaye'
            paiement_mois[etudiant.pk] = {
                'attendu': attendu, 'paye': regle, 'reste': reste,
                'statut': statut, 'pause': pause,
            }

    annees = annee_academique.toutes_les_annees()
    return render(request, 'dashboard/secretaire/students.html', {
        'page': page,
        'total_etudiants': total_etudiants,
        'nb_filtres': paginator.count,
        'query': query,
        'paiement_vue': paiement_vue,
        'paiement_mois': paiement_mois,
        'mois_label': dict(MOIS)[timezone.localdate().month],
        'annee_courante': timezone.localdate().year,
        'status_filter': status,
        'course_filter': course_id,
        'paiement_filter': paiement,
        'paiement_choices': (
            ('paye', _('Ayant payé (au moins un paiement)')),
            ('non_paye', _('Sans aucun paiement')),
            ('solde', _('Dossier soldé')),
            ('reste', _('Reste à payer')),
        ),
        'status_choices': AccountStatus.choices,
        'courses': Course.objects.filter(active=True),
        'annee_academique': annee,
        'annees': annees,
        'toutes': annee_academique.TOUTES,
        'drapeau': (annee_academique.drapeau(annee) if annee or not annees else ''),
    })


@business_write_required(*SECRETARIAT_ROLES)
def student_create(request):
    prospect = None
    prospect_id = request.GET.get('prospect')
    if prospect_id:
        prospect = get_object_or_404(
            Prospect.objects.select_related('contact'), id=prospect_id
        )

    initial = {}
    if prospect:
        contact = prospect.contact
        initial = {
            'first_name': contact.first_name,
            'last_name': contact.last_name,
            'email': contact.email,
            'phone': contact.phone,
        }

    form = StudentForm(initial=initial)
    enroll_form = NewEnrollmentForm()

    if request.method == 'POST':
        form = StudentForm(request.POST)
        enroll_form = NewEnrollmentForm(request.POST)
        if form.is_valid() and enroll_form.is_valid():
            with transaction.atomic():
                student = form.save(commit=False)
                student.username = student.email
                # L'inscription rapide ouvre le dossier et le compte d'emblée ;
                # le mot de passe sera choisi via le lien envoyé à l'étudiant.
                student.account_status = AccountStatus.ACTIVE
                student.generate_internal_code(RoleKey.ETUDIANT)
                student.set_unusable_password()
                student.save()

                role = Role.objects.get(key=RoleKey.ETUDIANT)
                UserRole.objects.get_or_create(
                    user=student, role=role,
                    defaults={'assigned_by': request.user},
                )

                enrollment = Enrollment.objects.create(
                    student=student,
                    session=enroll_form.cleaned_data['session'],
                    status=Enrollment.Status.ACTIVE,
                    start_date=enroll_form.cleaned_data['start_date'],
                    monthly_tariff_amount=enroll_form.cleaned_data[
                        'monthly_tariff_amount'
                    ],
                    tariff_amount=FRAIS_INSCRIPTION,
                    discount_amount=0,
                    net_amount=FRAIS_INSCRIPTION,
                    registered_by=request.user,
                )

                if prospect:
                    prospect.converted_student = student
                    prospect.converted_at = timezone.now()
                    prospect.status = Prospect.Status.ENROLLED
                    prospect.save(update_fields=[
                        'converted_student', 'converted_at', 'status', 'updated_at'
                    ])

            log_audit(
                request, 'STUDENT_CREATE', 'User', str(student.id),
                after={
                    'email': student.email,
                    'code': student.internal_code,
                    'enrollment': str(enrollment.id),
                    'prospect': prospect.reference if prospect else None,
                },
            )
            messages.success(
                request,
                _("Étudiant %(nom)s créé (%(code)s) et inscrit à %(formation)s — frais d'inscription : %(frais)s %(dv)s. Envoyez-lui le lien de création de compte depuis sa fiche.") % {
                    'nom': student.get_full_name(),
                    'code': student.internal_code,
                    'formation': enrollment.session.course.title,
                    'frais': FRAIS_INSCRIPTION,
                    'dv': parametres.devise(),
                },
            )
            return redirect('core:dashboard:student-detail', student_id=student.id)

    return render(request, 'dashboard/secretaire/student_form.html', {
        'form': form,
        'enroll_form': enroll_form,
        'prospect': prospect,
        'frais_inscription': FRAIS_INSCRIPTION,
        'creating': True,
    })


@role_required(*SECRETARIAT_ROLES, 'ASSISTANT_ADMIN')
def student_detail(request, student_id):
    student = get_object_or_404(
        _students_queryset().prefetch_related('roles'), id=student_id
    )
    enrollments = Enrollment.objects.filter(student=student).select_related(
        'session__course'
    ).order_by('-enrolled_at')
    payments = Payment.objects.filter(
        enrollment__student=student
    ).select_related('enrollment__session__course', 'transaction').order_by(
        '-paid_at'
    )
    attendances = student.enrollments.model.objects.none()  # placeholder
    from .models import Attendance

    attendances = Attendance.objects.filter(
        enrollment__student=student
    ).select_related('enrollment__session__course').order_by('-date')[:30]

    total_due = sum(enrollment.total_due for enrollment in enrollments)
    total_paid = payments.filter(
        status=Payment.Status.COMPLETED
    ).aggregate(total=Sum('amount'))['total'] or 0
    monthly_year = timezone.localdate().year
    monthly_totals = Payment.objects.filter(
        enrollment__in=enrollments,
        status=Payment.Status.COMPLETED,
        motif=Payment.Motif.MONTHLY,
        period_year=monthly_year,
    ).values('enrollment_id', 'period_month').annotate(total=Sum('amount'))
    paid_by_month = {
        (row['enrollment_id'], row['period_month']): row['total']
        for row in monthly_totals
    }
    monthly_tracking = []
    aujourd_hui = timezone.localdate()
    for enrollment in enrollments:
        for month_number, month_label in MOIS:
            planifie = enrollment.monthly_amount_due(
                monthly_year, month_number) > 0
            exigible = planifie and enrollment.mois_exigible(
                monthly_year, month_number, aujourd_hui)
            expected = enrollment.monthly_amount_due(
                monthly_year, month_number) if exigible else 0
            paid = paid_by_month.get((enrollment.pk, month_number), 0)
            remaining = max(expected - paid, 0)
            monthly_tracking.append({
                'enrollment': enrollment,
                'number': month_number,
                'label': month_label,
                'expected': expected,
                'paid': paid,
                'remaining': remaining,
                'state': (
                    'pause' if enrollment.est_en_pause(monthly_year, month_number)
                    else 'paid' if expected and remaining == 0 else
                    'partial' if paid else
                    'unpaid' if expected else
                    'avenir' if planifie else 'not_due'
                ),
            })

    # Les rôles élevés gèrent aussi les groupes : le bloc « Ajouter un groupe »
    # leur reste visible sur la fiche étudiant, comme le CRUD des groupes.
    can_add_group = (
        request.user.is_elevated
        or request.user.has_any_role(*SECRETARIAT_ROLES)
    )
    add_group_form = (
        StudentGroupForm(student=student) if can_add_group else None
    )
    return render(request, 'dashboard/secretaire/student_detail.html', {
        'student': student,
        'enrollments': enrollments,
        'payments': payments,
        'attendances': attendances,
        'documents': student.student_documents.all(),
        'total_due': total_due,
        'total_paid': total_paid,
        # Le solde affiché ne retient que les mois déjà exigibles : un mois en
        # cours ou à venir n'est pas un retard de paiement.
        'balance': sum(row['remaining'] for row in monthly_tracking),
        'monthly_tracking': monthly_tracking,
        'pause_par_dossier': {
            e.pk: e.pause_active() for e in enrollments
        },
        'aujourd_hui': aujourd_hui,
        'monthly_year': monthly_year,
        'can_record_payment': (
            request.user.is_elevated
            or request.user.has_perm_key('finance.write')
        ),
        'doc_form': StudentDocumentForm(),
        'avatar_form': AvatarForm(),
        'can_add_group': can_add_group,
        'add_group_form': add_group_form,
        'a_des_groupes': (
            add_group_form.fields['session'].queryset.exists()
            if add_group_form else False
        ),
        'can_manage_documents': (
            not request.user.is_elevated
            and request.user.has_any_role('ASSISTANT_ADMIN', 'DIRECTION')
        ),
        # La photo se pose aux mêmes conditions que l'écriture sur la fiche.
        'peut_changer_photo': (
            not request.user.is_elevated
            and request.user.has_any_role(*SECRETARIAT_ROLES)
        ),
        'activation_link': (
            lien_activation_compte(student, request)
            if not student.has_usable_password() else ''
        ),
        'frais_inscription': FRAIS_INSCRIPTION,
        'audit_entries': AuditLog.objects.filter(
            entity_type='User', entity_id=str(student.id),
        ).select_related('actor').order_by('-created_at')[:20],
    })


@role_required(*SECRETARIAT_ROLES)
@require_POST
def envoyer_lien_compte(request, student_id):
    """Envoie à l'étudiant le lien signé lui permettant de créer son mot de passe."""
    student = get_object_or_404(
        _students_queryset(), id=student_id
    )
    if student.has_usable_password():
        messages.warning(
            request, _("Ce compte a déjà un mot de passe ; aucun lien à envoyer."))
        return redirect('core:dashboard:student-detail', student_id=student.id)

    lien = lien_activation_compte(student, request)
    nom_app = parametres.ligne().nom
    objet = _("Activez votre compte %(nom)s") % {'nom': nom_app}
    corps = "\n\n".join(str(partie) for partie in [
        _("Bonjour %(nom)s,") % {'nom': student.get_full_name() or student.email},
        _("Votre inscription à %(nom)s est enregistrée.") % {'nom': nom_app},
        _("Pour créer votre mot de passe et accéder à votre espace, ouvrez ce lien :"),
        lien,
        _("Ce lien est personnel et à usage unique."),
    ])
    envoye = 0
    try:
        envoye = send_mail(objet, corps, None, [student.email],
                           fail_silently=False)
    except Exception:
        logger.exception("Envoi du lien d'activation impossible")  # i18n-exempt: log interne

    log_audit(
        request, 'STUDENT_ACTIVATION_LINK_SENT', 'User', str(student.id),
        after={'email': student.email, 'envoye': bool(envoye),
               'link_path': lien_activation_compte(student)},
    )
    if envoye:
        messages.success(
            request,
            _("Lien de création de compte envoyé à %(email)s.") % {
                'email': student.email},
        )
    else:
        messages.warning(
            request,
            _("E-mail non envoyé : transmettez le lien affiché sur la fiche à %(email)s.") % {
                'email': student.email},
        )
    return redirect('core:dashboard:student-detail', student_id=student.id)


def _retour_apres_ajout_groupe(request, student):
    """Retour à l'écran d'origine, fiche secrétariat par défaut.

    Le même geste sert depuis la fiche étudiant du secrétariat et depuis la
    fiche utilisateur du super administrateur : ``next`` ramène chacun chez lui.
    """
    cible = request.POST.get('next') or ''
    if cible and url_has_allowed_host_and_scheme(
        cible,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(cible)
    return redirect('core:dashboard:student-detail', student_id=student.id)


@role_required(*SECRETARIAT_ROLES)
def student_add_group(request, student_id):
    """Ajoute rapidement un étudiant à un groupe depuis sa fiche.

    Le geste crée une inscription active au tarif catalogue du groupe. Les
    remises et modalités de paiement restent modifiables dans le dossier
    d'inscription, comme pour une inscription créée au guichet.
    """
    student = get_object_or_404(_students_queryset(), id=student_id)
    if request.method != 'POST':
        return _retour_apres_ajout_groupe(request, student)

    form = StudentGroupForm(request.POST, student=student)
    if not form.is_valid():
        messages.error(request, _("Choisissez un groupe valide."))
        return _retour_apres_ajout_groupe(request, student)

    session = form.cleaned_data['session']
    enrollment, created = Enrollment.objects.get_or_create(
        student=student,
        session=session,
        defaults={
            'status': Enrollment.Status.ACTIVE,
            'start_date': session.starts_at,
            'monthly_tariff_amount': session.effective_monthly_fee,
            'tariff_amount': session.course.fee_amount,
            'discount_amount': 0,
            'net_amount': session.course.fee_amount,
            'registered_by': request.user,
        },
    )
    if not created:
        messages.info(
            request, _("Cet étudiant est déjà inscrit à ce groupe."))
        return _retour_apres_ajout_groupe(request, student)

    log_audit(
        request, 'ENROLLMENT_CREATE', 'Enrollment', str(enrollment.id),
        after={
            'student': str(student.id),
            'session': str(session.id),
            'net': enrollment.net_amount,
            'source': (
                'user-detail' if request.POST.get('next')
                else 'student-detail'
            ),
        },
    )
    messages.success(
        request,
        _("%(nom)s a été ajouté au groupe %(groupe)s.") % {
            'nom': student.display_label,
            'groupe': session.display_name,
        },
    )
    return _retour_apres_ajout_groupe(request, student)


@business_write_required(*SECRETARIAT_ROLES)
def student_edit(request, student_id):
    student = get_object_or_404(_students_queryset(), id=student_id)
    form = StudentEditForm(instance=student)
    if request.method == 'POST':
        before = {
            'first_name': student.first_name,
            'last_name': student.last_name,
            'phone': student.phone,
        }
        form = StudentEditForm(request.POST, instance=student)
        if form.is_valid():
            form.save()
            log_audit(
                request, 'STUDENT_EDIT', 'User', str(student.id),
                before=before,
                after={'first_name': student.first_name,
                       'last_name': student.last_name,
                       'phone': student.phone},
            )
            messages.success(request, _("Fiche étudiant mise à jour."))
            return redirect('core:dashboard:student-detail', student_id=student.id)
    return render(request, 'dashboard/secretaire/student_edit.html', {
        'form': form, 'student': student,
    })


@business_write_required(*SECRETARIAT_ROLES)
def student_avatar(request, student_id):
    """Le service scolaire pose la photo d'un étudiant.

    Une fiche sortie des classeurs ne se connecte jamais : sans cet écran, la
    photo d'un élève ne pourrait jamais être prise au centre et les listes
    resteraient en initiales.
    """
    etudiant = get_object_or_404(_students_queryset(), id=student_id)
    if request.method == 'POST':
        changer_avatar(request, etudiant)
    return redirect('core:dashboard:student-detail', student_id=etudiant.id)


@role_required(*SECRETARIAT_ROLES)
def enrollment_create(request):
    initial = {}
    student_id = request.GET.get('student')
    if student_id:
        initial['student'] = student_id
    session_id = request.GET.get('session')
    if session_id:
        initial['session'] = session_id
    form = QuickEnrollmentForm(initial=initial)
    if request.method == 'POST':
        form = QuickEnrollmentForm(request.POST)
        if form.is_valid():
            session = form.cleaned_data['session']
            enrollment = Enrollment.objects.create(
                student=form.cleaned_data['student'],
                session=session,
                status=Enrollment.Status.ACTIVE,
                start_date=form.cleaned_data['start_date'],
                monthly_tariff_amount=session.effective_monthly_fee,
                tariff_amount=FRAIS_INSCRIPTION,
                discount_amount=0,
                net_amount=FRAIS_INSCRIPTION,
                registered_by=request.user,
            )
            log_audit(
                request, 'ENROLLMENT_CREATE', 'Enrollment', str(enrollment.id),
                after={'student': str(enrollment.student_id),
                       'session': str(enrollment.session_id),
                       'net': enrollment.net_amount},
            )
            messages.success(
                request,
                _("Inscription enregistrée : %(frais)s %(dv)s pour toutes les formations.") % {
                    'frais': FRAIS_INSCRIPTION, 'dv': parametres.devise(),
                },
            )
            return redirect('core:dashboard:enrollment-detail',
                            enrollment_id=enrollment.id)
    return render(request, 'dashboard/secretaire/enrollment_form.html', {
        'form': form, 'creating': True, 'frais_inscription': FRAIS_INSCRIPTION,
    })


@role_required(*SECRETARIAT_ROLES)
def enrollment_edit(request, enrollment_id):
    enrollment = get_object_or_404(Enrollment, id=enrollment_id)
    form = EnrollmentForm(instance=enrollment)
    if request.method == 'POST':
        before = {
            'status': enrollment.status,
            'net_amount': enrollment.net_amount,
            'session': str(enrollment.session_id),
        }
        form = EnrollmentForm(request.POST, instance=enrollment)
        if form.is_valid():
            enrollment = form.save(commit=False)
            enrollment.save()
            log_audit(
                request, 'ENROLLMENT_EDIT', 'Enrollment', str(enrollment.id),
                before=before,
                after={'status': enrollment.status,
                       'net_amount': enrollment.net_amount,
                       'session': str(enrollment.session_id)},
            )
            messages.success(request, _("Inscription mise à jour."))
            return redirect('core:dashboard:enrollment-detail',
                            enrollment_id=enrollment.id)
    return render(request, 'dashboard/secretaire/enrollment_form.html', {
        'form': form, 'enrollment': enrollment, 'creating': False,
    })


@enrollment_validation_required
def enrollment_validate(request, enrollment_id):
    """Validation d'une inscription créée au guichet (direction, caisse,
    supervision pédagogique, super administrateur)."""
    enrollment = get_object_or_404(
        Enrollment.objects.select_related('student', 'session__course'),
        id=enrollment_id,
    )
    if request.method != 'POST':
        return redirect('core:dashboard:enrollment-detail',
                        enrollment_id=enrollment.id)
    if enrollment.status != Enrollment.Status.PENDING:
        messages.error(
            request,
            _("Seules les inscriptions en attente de validation peuvent être validées."),
        )
    else:
        before = {'status': enrollment.status}
        enrollment.status = Enrollment.Status.ACTIVE
        enrollment.save(update_fields=['status', 'updated_at'])
        approuve = False
        if enrollment.student.account_status == AccountStatus.PENDING_APPROVAL:
            # Valider le dossier est l'acte d'approbation du compte étudiant.
            enrollment.student.account_status = AccountStatus.ACTIVE
            enrollment.student.save(update_fields=['account_status'])
            approuve = True
        log_audit(
            request, 'ENROLLMENT_VALIDATE', 'Enrollment', str(enrollment.id),
            before=before, after={'status': enrollment.status,
                                  'compte_approuve': approuve},
        )
        messages.success(
            request,
            _("Inscription validée : le dossier peut désormais être encaissé.")
            if not approuve else
            _("Inscription validée et compte étudiant approuvé."),
        )
    return redirect('core:dashboard:enrollment-detail',
                    enrollment_id=enrollment.id)


@role_required(*SECRETARIAT_ROLES, 'ASSISTANT_ADMIN', 'RESP_PEDA')
@role_required(*SECRETARIAT_ROLES)
@require_POST
def payment_pause(request, enrollment_id):
    """Met les échéances d'un dossier en pose (ex. maladie)."""
    enrollment = get_object_or_404(
        Enrollment.objects.select_related('student', 'session__course'),
        id=enrollment_id,
    )
    raison = (request.POST.get('reason') or '').strip()
    if raison not in PaymentPause.Motif.values:
        raison = PaymentPause.Motif.AUTRE
    note = (request.POST.get('note') or '').strip()[:500]
    debut = parse_date(request.POST.get('started_at') or '') or timezone.localdate()

    avec = enrollment.pause_active()
    with transaction.atomic():
        if avec:
            avec.ended_at = max(debut, avec.started_at)
            avec.resumed_at = timezone.now()
            avec.save(update_fields=['ended_at', 'resumed_at'])
        pause = PaymentPause.objects.create(
            enrollment=enrollment, started_at=debut, reason=raison,
            note=note, created_by=request.user,
        )
    log_audit(
        request, 'PAYMENT_PAUSE', 'Enrollment', str(enrollment.id),
        after={'reason': raison, 'started_at': debut.isoformat(),
               'note': note},
    )
    messages.success(
        request,
        _("Paiements mis en pause pour %(nom)s (%(motif)s).")
        % {'nom': enrollment.student.display_label,
           'motif': pause.get_reason_display()},
    )
    return redirect('core:dashboard:student-detail', student_id=enrollment.student_id)


@role_required(*SECRETARIAT_ROLES)
@require_POST
def payment_resume(request, enrollment_id):
    """Reprend les échéances d'un dossier mis en pause."""
    enrollment = get_object_or_404(
        Enrollment.objects.select_related('student'), id=enrollment_id
    )
    pause = enrollment.pause_active()
    if pause:
        aujourd_hui = timezone.localdate()
        pause.ended_at = max(aujourd_hui, pause.started_at)
        pause.resumed_at = timezone.now()
        pause.save(update_fields=['ended_at', 'resumed_at'])
        log_audit(
            request, 'PAYMENT_RESUME', 'Enrollment', str(enrollment.id),
            after={'reason': pause.reason, 'ended_at': pause.ended_at.isoformat()},
        )
        messages.success(
            request,
            _("Paiements repris pour %(nom)s.")
            % {'nom': enrollment.student.display_label},
        )
    return redirect('core:dashboard:student-detail', student_id=enrollment.student_id)


def enrollment_detail(request, enrollment_id):
    enrollment = get_object_or_404(
        Enrollment.objects.select_related('student', 'session__course'),
        id=enrollment_id,
    )
    year_value = request.GET.get('year', '')
    year = int(year_value) if year_value.isdigit() else timezone.localdate().year
    payment_form = EnrollmentMonthlyPaymentForm(
        enrollment=enrollment,
        initial={
            'year': year,
            'month': request.GET.get('month') or '',
        },
    )
    if request.method == 'POST' and request.POST.get('action') == 'monthly-payment':
        if not (request.user.is_elevated or request.user.has_perm_key('finance.write')):
            return HttpResponseForbidden(
                _("L'encaissement demande le droit de saisir des paiements.")
            )
        if enrollment.status not in (
                Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED):
            messages.error(request, _("Cette inscription ne peut pas recevoir de paiement."))
        else:
            payment_form = EnrollmentMonthlyPaymentForm(
                request.POST, enrollment=enrollment)
            if payment_form.is_valid():
                from .views_comptabilite import _encaisser

                try:
                    payment = _encaisser(
                        request,
                        enrollment=enrollment,
                        amount=payment_form.cleaned_data['amount'],
                        method=payment_form.cleaned_data['method'],
                        account=payment_form.cleaned_data['account'],
                        paid_at=payment_form.cleaned_data['paid_at'],
                        note='',
                        motif=Payment.Motif.MONTHLY,
                        period_year=payment_form.cleaned_data['year'],
                        period_month=payment_form.cleaned_data['month'],
                        submission_key=payment_form.cleaned_data['submission_key'],
                    )
                except ValidationError as error:
                    payment_form.add_error(None, error)
                else:
                    messages.success(request, _("Paiement enregistré."))
                    return redirect(
                        'core:dashboard:payment-receipt',
                        payment_id=payment.id,
                    )

    payments = enrollment.payments.select_related(
        'recorded_by', 'transaction'
    ).order_by('-paid_at')
    paid_by_month = {}
    for payment in payments:
        if (payment.status == Payment.Status.COMPLETED
                and payment.motif == Payment.Motif.MONTHLY
                and payment.period_year == year
                and payment.period_month):
            paid_by_month[payment.period_month] = (
                paid_by_month.get(payment.period_month, 0) + payment.amount
            )
    monthly_rows = []
    for month_number, month_label in MOIS:
        expected = enrollment.monthly_amount_due(year, month_number)
        paid = paid_by_month.get(month_number, 0)
        remaining = max(expected - paid, 0)
        monthly_rows.append({
            'number': month_number,
            'label': month_label,
            'expected': expected,
            'paid': paid,
            'remaining': remaining,
            'state': (
                'paid' if expected and remaining == 0 else
                'partial' if paid else
                'unpaid' if expected else 'not_due'
            ),
        })
    if request.method == 'POST' and request.POST.get('action') == 'monthly-payment':
        payment_form.initial.update({
            'year': payment_form.data.get('year'),
            'month': payment_form.data.get('month'),
        })
    monthly_paid_total = payments.filter(
        status=Payment.Status.COMPLETED,
        motif=Payment.Motif.MONTHLY,
    ).aggregate(total=Sum('amount'))['total'] or 0
    return render(request, 'dashboard/secretaire/enrollment_detail.html', {
        'enrollment': enrollment,
        'payments': payments,
        'monthly_rows': monthly_rows,
        'monthly_paid_total': monthly_paid_total,
        'selected_year': year,
        'payment_form': payment_form,
        'can_record_payment': (
            request.user.is_elevated
            or request.user.has_perm_key('finance.write')
        ),
        'documents': enrollment.documents.all(),
        'audit_entries': AuditLog.objects.filter(
            entity_type='Enrollment', entity_id=str(enrollment.id),
        ).select_related('actor').order_by('-created_at')[:20],
    })


@business_write_required(*SECRETARIAT_ROLES)
def student_document_upload(request, student_id):
    student = get_object_or_404(_students_queryset(), id=student_id)
    if request.method == 'POST':
        form = StudentDocumentForm(request.POST, request.FILES)
        if form.is_valid():
            document = form.save(commit=False)
            document.student = student
            uploaded = request.FILES['file']
            enrollment_id = request.POST.get('enrollment')
            if enrollment_id:
                document.enrollment = Enrollment.objects.filter(
                    id=enrollment_id, student=student
                ).first()
            document.original_name = uploaded.name
            document.mime_type = (
                getattr(uploaded, 'content_type', '')
                or mimetypes.guess_type(uploaded.name)[0]
                or 'application/octet-stream'
            )
            document.size_bytes = uploaded.size
            document.uploaded_by = request.user
            if uploaded.size > 10 * 1024 * 1024:
                messages.error(request, _("Le document dépasse 10 Mo."))
            else:
                document.save()
                log_audit(
                    request, 'STUDENT_DOCUMENT_UPLOAD', 'StudentDocument',
                    str(document.id),
                    after={'student': str(student.id),
                           'type': document.doc_type},
                )
                messages.success(request, _("Document ajouté au dossier."))
        else:
            messages.error(request, _("Le document n'a pas pu être enregistré."))
    return redirect('core:dashboard:student-detail', student_id=student.id)


@role_required(*SECRETARIAT_ROLES, 'ETUDIANT')
def student_document_download(request, doc_id):
    document = get_object_or_404(StudentDocument, id=doc_id)
    user = request.user
    is_owner = document.student_id == user.id
    allowed = is_owner or user.has_any_role(
        'DIRECTION', 'ASSISTANT_ADMIN', 'SUPER_ADMIN', 'ADMIN'
    )
    if not allowed:
        log_audit(request, 'UNAUTHORIZED_FILE_ACCESS', 'StudentDocument',
                  str(document.id))
        raise Http404
    log_audit(request, 'FILE_ACCESS', 'StudentDocument', str(document.id))
    try:
        return FileResponse(
            document.file.open('rb'),
            content_type=document.mime_type or 'application/octet-stream',
            as_attachment=True,
            filename=document.original_name,
        )
    except Exception:
        raise Http404
