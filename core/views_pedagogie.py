"""Dashboard pédagogie : programmes, groupes, présences et ressources.

La planification de séances a disparu de l'interface. Les groupes restent le
point d'entrée : on y inscrit les apprenants, on y saisit les présences par
date, on y publie des ressources et chaque groupe dispose de son chat d'ensemble.
"""
from datetime import date

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, ProtectedError, Q
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST, require_http_methods

from . import annee_academique
from .decorators import business_write_required, role_required
from .forms import (
    CourseForm, CourseSessionForm, LessonForm, ModuleForm, ResourceFeedbackForm,
    ResourceForm, TextbookEntryForm, TrainerCheckInForm,
)
from .models import (
    AccountStatus, Attendance, Certificate, Conversation, Course, CourseSession,
    Enrollment, Lesson, Module, Payment, Resource, ResourceFeedback,
    SessionRecord, TrainerCheckIn, User,
)
from .utils import log_audit

PEDAGOGY_ROLES = ('FORMATEUR', 'RESP_PEDA', 'DIRECTION', 'ASSISTANT_ADMIN')
MANAGE_ROLES = ('FORMATEUR', 'RESP_PEDA', 'DIRECTION')
# Le poste d'assistant administratif est opérationnel sur les groupes de
# formation : il pose les groupes (anglais, bureautique…) et les fait suivre.
GROUP_MANAGE_ROLES = ('SUPER_ADMIN', 'ADMIN', 'RESP_PEDA', 'DIRECTION', 'ASSISTANT_ADMIN')


def _is_manager(user):
    return user.has_any_role('SUPER_ADMIN', 'ADMIN', 'RESP_PEDA', 'DIRECTION')


def _can_access_session(user, session):
    if _is_manager(user) or user.has_role('ASSISTANT_ADMIN'):
        return True
    return session.formateurs.filter(id=user.id).exists()


def _can_write_session(user, session):
    """Écriture pédagogique : formateur affecté, responsable ou direction."""
    if user.is_elevated:
        return False
    if user.has_any_role('RESP_PEDA', 'DIRECTION'):
        return True
    return (
        user.has_role('FORMATEUR')
        and session.formateurs.filter(id=user.id).exists()
    )


def _my_sessions(user):
    if _is_manager(user) or user.has_role('ASSISTANT_ADMIN'):
        return CourseSession.objects.all()
    return CourseSession.objects.filter(formateurs=user)


# ---------------------------------------------------------------------------
# Programmes : formations, modules et leçons
# ---------------------------------------------------------------------------

@role_required(*PEDAGOGY_ROLES)
def program_list(request):
    sessions = _my_sessions(request.user).select_related('course').distinct()
    courses = Course.objects.filter(
        id__in=sessions.values_list('course_id', flat=True)
    ).annotate(nb_groupes=Count('sessions')).prefetch_related(
        'modules__lessons'  # i18n-exempt: lookup ORM, jamais affiché
    )
    can_manage_courses = (
        not request.user.is_elevated
        and request.user.has_any_role('RESP_PEDA', 'DIRECTION')
    )
    show_archived = (
        can_manage_courses and request.GET.get('archives') == '1'
    )
    if _is_manager(request.user):
        courses = Course.objects.filter(active=not show_archived).annotate(
            nb_groupes=Count('sessions')
        ).prefetch_related(
            'modules__lessons'  # i18n-exempt: lookup ORM, jamais affiché
        )
    return render(request, 'dashboard/pedagogie/programs.html', {
        'courses': courses,
        'can_manage': not request.user.is_elevated and request.user.has_any_role(
            'FORMATEUR', 'RESP_PEDA', 'DIRECTION'
        ),
        'can_manage_courses': can_manage_courses,
        'show_archived': show_archived,
    })


@role_required(*GROUP_MANAGE_ROLES)
def course_create(request):
    form = CourseForm(
        request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        course = form.save()
        log_audit(request, 'COURSE_CREATE', 'Course', str(course.id),
                  after={'title': course.title, 'domain': course.domain})
        messages.success(request, _("Formation créée."))
        return redirect(
            f'{reverse("core:dashboard:programs")}#formation-{course.id}')
    return render(request, 'dashboard/pedagogie/course_form.html', {
        'form': form,
        'creating': True,
    })


@role_required(*GROUP_MANAGE_ROLES)
def course_edit(request, course_id):
    course = get_object_or_404(Course, id=course_id)
    form = CourseForm(
        request.POST if request.method == 'POST' else None,
        instance=course,
    )
    if request.method == 'POST' and form.is_valid():
        previous_title = course.title
        course = form.save()
        log_audit(
            request, 'COURSE_EDIT', 'Course', str(course.id),
            before={'title': previous_title},
            after={'title': course.title, 'domain': course.domain},
        )
        messages.success(request, _("Formation mise à jour."))
        return redirect(
            f'{reverse("core:dashboard:programs")}'
            f'{"?archives=1" if not course.active else ""}'
            f'#formation-{course.id}')
    return render(request, 'dashboard/pedagogie/course_form.html', {
        'form': form,
        'course': course,
        'creating': False,
    })


@role_required(*GROUP_MANAGE_ROLES)
@require_POST
def course_archive(request, course_id):
    course = get_object_or_404(Course, id=course_id)
    if course.active:
        course.active = False
        course.save(update_fields=['active'])
        log_audit(
            request, 'COURSE_ARCHIVE', 'Course', str(course.id),
            before={'active': True},
            after={'active': False, 'title': course.title},
        )
        messages.success(
            request,
            _("Formation retirée du catalogue. Les inscriptions et l'historique sont conservés."),
        )
    return redirect(
        f'{reverse("core:dashboard:programs")}?archives=1'
        f'#formation-{course.id}')


@role_required(*GROUP_MANAGE_ROLES)
@require_POST
def course_restore(request, course_id):
    course = get_object_or_404(Course, id=course_id)
    if not course.active:
        course.active = True
        course.save(update_fields=['active'])
        log_audit(
            request, 'COURSE_RESTORE', 'Course', str(course.id),
            before={'active': False},
            after={'active': True, 'title': course.title},
        )
        messages.success(request, _("Formation réactivée."))
    return redirect(
        f'{reverse("core:dashboard:programs")}#formation-{course.id}')


@role_required(*GROUP_MANAGE_ROLES)
@require_POST
def course_delete(request, course_id):
    """Supprime définitivement une formation vierge de tout groupe.

    Une formation qui a déjà des groupes ne peut pas être effacée : les
    inscriptions et les paiements qui y sont rattachés doivent rester. Elle
    reste retirable du catalogue via « archiver ».
    """
    course = get_object_or_404(Course, id=course_id)
    if course.sessions.exists():
        messages.error(
            request,
            _("Cette formation a des groupes : elle ne peut pas être supprimée. Utilisez « Retirer du catalogue ».")
        )
        return redirect(
            f'{reverse("core:dashboard:programs")}#formation-{course.id}')
    before = {
        'title': course.title,
        'domain': course.domain,
        'active': course.active,
    }
    course.delete()
    log_audit(
        request, 'COURSE_DELETE', 'Course', str(course.id),
        before=before,
        after={'deleted': True},
    )
    messages.success(request, _("Formation supprimée définitivement."))
    return redirect(reverse('core:dashboard:programs'))


@business_write_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION')
def module_create(request):
    course_id = (request.GET.get('course') or '').strip()
    form = ModuleForm(initial={'course': course_id} if course_id else None)
    if request.method == 'POST':
        form = ModuleForm(request.POST)
        if form.is_valid():
            module = form.save()
            log_audit(request, 'MODULE_CREATE', 'Module', str(module.id),  # i18n-exempt: 'Module' = nom de classe technique (audit)
                      after={'title': module.title,
                             'course': str(module.course_id)})
            messages.success(request, _("Module créé."))
            return redirect(
                f'{reverse("core:dashboard:programs")}'
                f'#formation-{module.course_id}')
    return render(request, 'dashboard/pedagogie/module_form.html', {
        'form': form, 'creating': True, 'course_id': course_id,
    })


@business_write_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION')
def module_edit(request, module_id):
    module = get_object_or_404(Module, id=module_id)
    form = ModuleForm(instance=module)
    if request.method == 'POST':
        form = ModuleForm(request.POST, instance=module)
        if form.is_valid():
            module = form.save()
            log_audit(request, 'MODULE_EDIT', 'Module', str(module.id),  # i18n-exempt: 'Module' = nom de classe technique (audit)
                      after={'title': module.title})
            messages.success(request, _("Module mis à jour."))
            return redirect(
                f'{reverse("core:dashboard:programs")}'
                f'#formation-{module.course_id}')
    return render(request, 'dashboard/pedagogie/module_form.html', {
        'form': form, 'module': module, 'creating': False,
    })


@business_write_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION')
def lesson_create(request):
    form = LessonForm()
    module_id = request.GET.get('module')
    if module_id:
        form.initial['module'] = module_id
    if request.method == 'POST':
        form = LessonForm(request.POST)
        if form.is_valid():
            lesson = form.save()
            log_audit(request, 'LESSON_CREATE', 'Lesson', str(lesson.id),
                      after={'title': lesson.title,
                             'module': str(lesson.module_id)})
            messages.success(request, _("Leçon créée."))
            return redirect(
                f'{reverse("core:dashboard:programs")}'
                f'#module-{lesson.module_id}')
    return render(request, 'dashboard/pedagogie/lesson_form.html', {
        'form': form, 'creating': True,
    })


@business_write_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION')
def lesson_edit(request, lesson_id):
    lesson = get_object_or_404(Lesson, id=lesson_id)
    form = LessonForm(instance=lesson)
    if request.method == 'POST':
        form = LessonForm(request.POST, instance=lesson)
        if form.is_valid():
            lesson = form.save()
            log_audit(request, 'LESSON_EDIT', 'Lesson', str(lesson.id),
                      after={'title': lesson.title})
            messages.success(request, _("Leçon mise à jour."))
            return redirect(
                f'{reverse("core:dashboard:programs")}'
                f'#module-{lesson.module_id}')
    return render(request, 'dashboard/pedagogie/lesson_form.html', {
        'form': form, 'lesson': lesson, 'creating': False,
    })


# ---------------------------------------------------------------------------
# Groupes de formation (CourseSession)
# ---------------------------------------------------------------------------

@role_required(*PEDAGOGY_ROLES)
def emploi_du_temps(request):
    """Emploi du temps hebdomadaire des groupes (jours et horaires)."""
    sessions = (
        CourseSession.objects.exclude(weekdays='')
        .filter(start_time__isnull=False)
        .select_related('course')
        .prefetch_related('formateurs')
        .order_by('start_time', 'course__title')
    )
    jours = [
        (0, _('Lundi')), (1, _('Mardi')), (2, _('Mercredi')),
        (3, _('Jeudi')), (4, _('Vendredi')), (5, _('Samedi')),
        (6, _('Dimanche')),
    ]
    par_jour = {index: [] for index, _libelle in jours}
    for session in sessions:
        for jour in session.jours_semaine:
            par_jour[jour].append(session)
    return render(request, 'dashboard/pedagogie/emploi_du_temps.html', {
        'jours': jours,
        'par_jour': par_jour,
        'total_seances': sessions.count(),
        'can_manage': request.user.has_any_role(*GROUP_MANAGE_ROLES),
    })


@role_required(*PEDAGOGY_ROLES)
def course_session_list(request):
    sessions = _my_sessions(request.user).select_related(
        'course'
    ).annotate(
        nb_inscrits=Count('enrollments', distinct=True),
        nb_paiements=Count('enrollments__payments', distinct=True),
        nb_ressources=Count('resources', distinct=True),
    ).prefetch_related('formateurs')

    status = request.GET.get('status') or ''
    query = (request.GET.get('q') or '').strip()
    annee = annee_academique.depuis_la_requete(request)
    sessions = annee_academique.fil_groupes(sessions, annee)
    if status:
        sessions = sessions.filter(status=status)
    if query:
        sessions = sessions.filter(
            Q(name__icontains=query) |
            Q(course__title__icontains=query) |
            Q(schedule__icontains=query)
        )

    paginator = Paginator(
        sessions.distinct().order_by('course__title', 'starts_at', 'id'), 20)
    page = paginator.get_page(request.GET.get('page', 1))
    annees = annee_academique.toutes_les_annees()
    return render(request, 'dashboard/pedagogie/course_session_list.html', {
        'page': page,
        'query': query,
        'status_filter': status,
        'status_choices': CourseSession.Status.choices,
        'annee_academique': annee,
        'annees': annees,
        'toutes': annee_academique.TOUTES,
        'drapeau': (annee_academique.drapeau(annee) if annee or not annees else ''),
        'can_manage': request.user.has_any_role(*GROUP_MANAGE_ROLES),
    })


@role_required(*PEDAGOGY_ROLES)
def course_session_detail(request, session_id):
    """Fiche d'un groupe : effectif, formateurs, présences et chat."""
    session = get_object_or_404(
        CourseSession.objects.select_related('course').prefetch_related(
            'formateurs'
        ),
        id=session_id,
    )
    if not _can_access_session(request.user, session):
        return render(request, 'dashboard/403.html', status=403)

    enrollments = Enrollment.objects.filter(
        session=session,
        status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED],
    ).select_related('student').order_by(
        'student__last_name',  # i18n-exempt: lookup ORM, jamais affiché
        'student__first_name',  # i18n-exempt: lookup ORM, jamais affiché
        'student__email',  # i18n-exempt: lookup ORM, jamais affiché
    )
    return render(request, 'dashboard/pedagogie/course_session_detail.html', {
        'session': session,
        'enrollments': enrollments,
        'nb_inscrits': Enrollment.objects.filter(session=session).count(),
        'peut_supprimer': (
            not Payment.objects.filter(enrollment__session=session).exists()
            and not Certificate.objects.filter(
                enrollment__session=session).exists()
            and not Resource.objects.filter(session=session).exists()
        ),
        'can_manage': request.user.has_any_role(*GROUP_MANAGE_ROLES),
        'can_write': _can_write_session(request.user, session),
        'can_chat': (
            request.user.is_elevated
            or session.formateurs.filter(pk=request.user.pk).exists()
        ),
        'today': timezone.localdate(),
    })


@role_required(*GROUP_MANAGE_ROLES)
def course_session_create(request):
    initial = {}
    course_id = (request.GET.get('course') or '').strip()
    if course_id:
        initial['course'] = course_id
    form = CourseSessionForm(initial=initial)
    if request.method == 'POST':
        form = CourseSessionForm(request.POST)
        if form.is_valid():
            duree_avant = form.cleaned_data['course'].duration_months
            session = form.save()
            if getattr(form, 'duree_modifiee', False):
                log_audit(
                    request, 'COURSE_EDIT', 'Course', str(session.course_id),
                    before={'duration_months': duree_avant},
                    after={'duration_months': session.course.duration_months},
                )
            log_audit(
                request, 'COURSE_SESSION_CREATE', 'CourseSession',
                str(session.id),
                after={'course': str(session.course_id),
                       'course_duration_months': session.course.duration_months,
                       'starts_at': str(session.starts_at),
                       'ends_at': str(session.ends_at),
                       'status': session.status,
                       'formateurs': [str(f.id) for f in session.formateurs.all()]},
            )
            messages.success(request, _("Groupe créé."))
            return redirect('core:dashboard:course-sessions')
    return render(request, 'dashboard/pedagogie/course_session_form.html', {
        'form': form, 'creating': True,
    })


@role_required(*GROUP_MANAGE_ROLES)
def course_session_edit(request, session_id):
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    form = CourseSessionForm(instance=session)
    if request.method == 'POST':
        before = {
            'course': str(session.course_id),
            'course_duration_months': session.course.duration_months,
            'starts_at': str(session.starts_at),
            'ends_at': str(session.ends_at),
            'status': session.status,
            'formateurs': [str(f.id) for f in session.formateurs.all()],
        }
        form = CourseSessionForm(request.POST, instance=session)
        if form.is_valid():
            session = form.save()
            if getattr(form, 'duree_modifiee', False):
                log_audit(
                    request, 'COURSE_EDIT', 'Course', str(session.course_id),
                    before={'duration_months': before['course_duration_months']},
                    after={'duration_months': session.course.duration_months},
                )
            log_audit(
                request, 'COURSE_SESSION_EDIT', 'CourseSession',
                str(session.id),
                before=before,
                after={'course': str(session.course_id),
                       'course_duration_months': session.course.duration_months,
                       'starts_at': str(session.starts_at),
                       'ends_at': str(session.ends_at),
                       'status': session.status,
                       'formateurs': [str(f.id) for f in session.formateurs.all()]},
            )
            messages.success(request, _("Groupe mis à jour."))
            return redirect('core:dashboard:course-sessions')
    return render(request, 'dashboard/pedagogie/course_session_form.html', {
        'form': form, 'session': session, 'creating': False,
    })


@role_required(*GROUP_MANAGE_ROLES)
@require_POST
def course_session_archive(request, session_id):
    """Retire un groupe du tableau de bord sans effacer son historique."""
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    if session.status != CourseSession.Status.CANCELLED:
        previous_status = session.status
        session.status = CourseSession.Status.CANCELLED
        session.save(update_fields=['status'])
        log_audit(
            request, 'COURSE_SESSION_ARCHIVE', 'CourseSession', str(session.id),
            before={'status': previous_status},
            after={'status': session.status, 'title': session.display_name},
        )
        messages.success(
            request,
            _("Groupe archivé. Les inscriptions et l’historique sont conservés."),
        )
    return redirect('core:dashboard:course-sessions')


@role_required(*GROUP_MANAGE_ROLES)
@require_POST
def course_session_delete(request, session_id):
    """Supprime un groupe, avec ses inscriptions, si aucune donnée financière
    n'y est rattachée. Les groupes déjà encaissés restent archivables seulement.
    """
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    inscriptions = Enrollment.objects.filter(session=session)
    paiements = Payment.objects.filter(enrollment__in=inscriptions).count()
    certificats = Certificate.objects.filter(enrollment__in=inscriptions).count()
    ressources = Resource.objects.filter(session=session).count()

    if paiements or certificats or ressources:
        messages.error(
            request,
            _("Ce groupe contient %(p)s paiement(s), %(c)s certificat(s) et %(r)s ressource(s) : sa suppression est refusée pour protéger l'historique. Utilisez « Archiver ».")
            % {'p': paiements, 'c': certificats, 'r': ressources},
        )
        return redirect('core:dashboard:course-sessions')

    before = {
        'nom': session.display_name,
        'formation': str(session.course_id),
        'starts_at': str(session.starts_at),
        'ends_at': str(session.ends_at),
        'status': session.status,
        'inscriptions': inscriptions.count(),
    }
    try:
        with transaction.atomic():
            # Les présences et notes partent avec l'inscription (CASCADE) ;
            # le chat de groupe et les séances partent avec le groupe.
            inscriptions.delete()
            session.delete()
    except ProtectedError:
        messages.error(
            request,
            _("Ce groupe est lié à d'autres données et ne peut pas être supprimé."),
        )
        return redirect('core:dashboard:course-sessions')

    log_audit(
        request, 'COURSE_SESSION_DELETE', 'CourseSession', str(session.id),
        before=before, after={'deleted': True},
    )
    messages.success(request, _("Groupe supprimé définitivement."))
    return redirect('core:dashboard:course-sessions')


# ---------------------------------------------------------------------------
# Présences : feuille par groupe et par date, historique
# ---------------------------------------------------------------------------

@role_required(*GROUP_MANAGE_ROLES)
@require_POST
def course_session_tarif(request, session_id):
    """Renseigne ou corrige le montant mensuel à payer pour un groupe.

    Le montant est propre au groupe et peut varier d'une formation à l'autre
    (ex. Anglais 25 000 F, Bureautique 20 000 F). Il est figé sur les
    inscriptions actives du groupe pour que les échéances suivent le tarif
    affiché, sans réécrire les paiements déjà encaissés.
    """
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    brut = (request.POST.get('monthly_fee_amount') or '').strip()
    if not brut:
        montant = None
    else:
        try:
            montant = int(brut.replace(' ', ''))
        except ValueError:
            messages.error(
                request, _("Indiquez un montant en chiffres (FCFA)."))
            return redirect('core:dashboard:course-sessions')
        if montant < 0 or montant > 1000000:
            messages.error(
                request, _("Le montant doit être compris entre 0 et 1 000 000 FCFA."))
            return redirect('core:dashboard:course-sessions')

    avant = session.monthly_fee_amount
    with transaction.atomic():
        session.monthly_fee_amount = montant
        session.save(update_fields=['monthly_fee_amount'])
        duree = max(session.course.duration_months or 1, 1)
        Enrollment.objects.filter(
            session=session, status=Enrollment.Status.ACTIVE
        ).update(
            monthly_tariff_amount=montant,
            tariff_amount=(montant or 0) * duree,
            net_amount=(montant or 0) * duree,
        )
    log_audit(
        request, 'COURSE_SESSION_TARIF', 'CourseSession', str(session.id),
        before={'monthly_fee_amount': avant},
        after={'monthly_fee_amount': montant, 'formation': session.course.title},
    )
    messages.success(
        request,
        _("Montant mis à jour : %(montant)s FCFA par mois pour %(formation)s.")
        % {'montant': montant if montant is not None else 0,
           'formation': session.course.title},
    )
    return redirect('core:dashboard:course-sessions')


@role_required(*PEDAGOGY_ROLES)
def group_attendance(request, session_id):
    """Feuille de présence simplifiée : un groupe, une date, aucun planning."""
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    if not _can_access_session(request.user, session):
        return render(request, 'dashboard/403.html', status=403)

    can_edit = _can_write_session(request.user, session)
    selected = timezone.localdate()
    raw_date = (
        request.POST.get('date') if request.method == 'POST'
        else request.GET.get('date')
    )
    if raw_date:
        try:
            selected = date.fromisoformat(raw_date)
        except ValueError:
            messages.error(request, _("Date invalide."))

    enrollments = list(
        Enrollment.objects.filter(
            session=session,
            status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED],
        ).select_related('student').order_by(
            'student__last_name',  # i18n-exempt: lookup ORM, jamais affiché
            'student__first_name',  # i18n-exempt: lookup ORM, jamais affiché
            'student__email',  # i18n-exempt: lookup ORM, jamais affiché
        )
    )

    if request.method == 'POST':
        if not can_edit:
            if request.user.is_elevated:
                return HttpResponseForbidden(
                    _("Consultation seule : cette action relève du rôle métier.")
                )
            return render(request, 'dashboard/403.html', status=403)
        valid = {choice for choice, _libelle in Attendance.Status.choices}
        saved = 0
        for enrollment in enrollments:
            raw_status = request.POST.get(f'status_{enrollment.pk}')
            if not raw_status or raw_status not in valid:
                continue
            # On ne touche pas à session_record : une présence historique garde
            # sa séance d'origine, une nouvelle ligne reste sans séance planifiée.
            Attendance.objects.update_or_create(
                enrollment=enrollment,
                date=selected,
                defaults={
                    'status': raw_status,
                    'note': (
                        request.POST.get(f'note_{enrollment.pk}') or ''
                    ).strip(),
                    'recorded_by': request.user,
                },
            )
            saved += 1
        log_audit(
            request, 'ATTENDANCE_RECORD', 'CourseSession', str(session.id),
            after={'date': str(selected), 'count': saved},
        )
        messages.success(
            request,
            _("%(nb)s présence(s) enregistrée(s).") % {'nb': saved},
        )
        return redirect(
            f'{reverse("core:dashboard:group-attendance", args=[session.id])}'
            f'?date={selected.isoformat()}'
        )

    existing = {
        attendance.enrollment_id: attendance
        for attendance in Attendance.objects.filter(
            enrollment__in=enrollments, date=selected,
        )
    }
    rows = [
        {
            'enrollment': enrollment,
            'student': enrollment.student,
            'attendance': existing.get(enrollment.pk),
        }
        for enrollment in enrollments
    ]
    summary = {
        'inscrits': len(rows),
        'presents': sum(
            1 for row in rows if row['attendance']
            and row['attendance'].status == Attendance.Status.PRESENT
        ),
        'absents': sum(
            1 for row in rows if row['attendance']
            and row['attendance'].status == Attendance.Status.ABSENT
        ),
        'retards': sum(
            1 for row in rows if row['attendance']
            and row['attendance'].status == Attendance.Status.LATE
        ),
        'excuses': sum(
            1 for row in rows if row['attendance']
            and row['attendance'].status == Attendance.Status.EXCUSED
        ),
    }
    return render(request, 'dashboard/pedagogie/group_attendance.html', {
        'session': session,
        'selected_date': selected,
        'rows': rows,
        'summary': summary,
        'can_edit': can_edit,
        'attendance_choices': Attendance.Status.choices,
        'present_status': Attendance.Status.PRESENT,
        'absent_status': Attendance.Status.ABSENT,
    })


# ---------------------------------------------------------------------------
# Cahier de texte : une ligne par séance, par groupe
# ---------------------------------------------------------------------------

def _textbook_records(session):
    """Lignes du cahier de texte, dans l'ordre chronologique."""
    return SessionRecord.objects.filter(session=session).select_related(
        'module', 'lesson', 'recorded_by'
    ).annotate(
        present_count=Count(
            'attendances',
            filter=~Q(attendances__status=Attendance.Status.ABSENT),
        )
    ).order_by('date', 'planned_start')


def _textbook_header(session):
    formateurs = ', '.join(
        f.display_label for f in session.formateurs.all()
    ) or '—'
    return {
        'formateur': formateurs,
        'filiere': session.course.domain or session.course.title,
        'classe': _("%(titre)s — du %(de)s au %(au)s") % {
            'titre': session.course.title,
            'de': session.starts_at.strftime('%d/%m/%Y'),
            'au': session.ends_at.strftime('%d/%m/%Y'),
        },
    }


def _textbook_context(request, session, form=None):
    records = list(_textbook_records(session))
    return {
        'session': session,
        'records': records,
        'can_edit': _can_write_session(request.user, session),
        'form': form or TextbookEntryForm(
            session=session,
            initial={
                'date': timezone.localdate(),
                'status': SessionRecord.Status.COMPLETED,
            },
        ),
        'header': _textbook_header(session),
        'totals': {
            'seances': len(records),
            'duration_minutes': sum(
                m for m in (r.display_minutes for r in records) if m is not None
            ),
            'apprenants': sum(r.displayed_attendee_count for r in records),
            'notions': sum(1 for r in records if r.content_covered.strip()),
        },
    }


@role_required(*PEDAGOGY_ROLES)
def textbook_index(request):
    sessions = _my_sessions(request.user).select_related(
        'course'
    ).prefetch_related('formateurs').annotate(
        record_count=Count('records', distinct=True)
    )
    query = (request.GET.get('q') or '').strip()
    if query:
        sessions = sessions.filter(
            Q(course__title__icontains=query) |
            Q(course__domain__icontains=query)
        )
    return render(request, 'dashboard/pedagogie/textbook_index.html', {
        'sessions': sessions.order_by('-starts_at', 'course__title'),
        'query': query,
    })


@role_required(*PEDAGOGY_ROLES)
def textbook_session(request, session_id):
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    if not _can_access_session(request.user, session):
        return render(request, 'dashboard/403.html', status=403)
    return render(
        request, 'dashboard/pedagogie/textbook_session.html',
        _textbook_context(request, session),
    )


@business_write_required(*MANAGE_ROLES)
def textbook_create(request, session_id):
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    if not _can_write_session(request.user, session):
        return render(request, 'dashboard/403.html', status=403)
    if request.method != 'POST':
        return redirect('core:dashboard:textbook-session',
                        session_id=session.id)

    form = TextbookEntryForm(request.POST, session=session)
    if form.is_valid():
        record = form.save(commit=False)
        record.session = session
        record.recorded_by = request.user
        if record.status == SessionRecord.Status.COMPLETED:
            record.actual_start = record.actual_start or record.planned_start
            record.actual_end = record.actual_end or record.planned_end
        if not record.topic and record.content_covered:
            record.topic = record.content_covered.strip()[:200]
        record.save()
        log_audit(
            request, 'SESSION_CREATE', 'SessionRecord', str(record.id),
            after={
                'source': 'cahier_de_texte',
                'session': str(session.id),
                'date': str(record.date),
                'status': record.status,
                'attendee_count': record.attendee_count,
            },
        )
        messages.success(request, _("Séance enregistrée dans le cahier de texte."))
        return redirect('core:dashboard:textbook-session',
                        session_id=session.id)

    return render(
        request, 'dashboard/pedagogie/textbook_session.html',
        _textbook_context(request, session, form=form),
    )


@business_write_required(*MANAGE_ROLES)
def textbook_edit(request, record_id):
    record = get_object_or_404(
        SessionRecord.objects.select_related(
            'session__course', 'module', 'lesson'
        ),
        id=record_id,
    )
    if not _can_write_session(request.user, record.session):
        return render(request, 'dashboard/403.html', status=403)

    form = TextbookEntryForm(session=record.session, instance=record)
    if request.method == 'POST':
        before = {
            'date': str(record.date),
            'content_covered': record.content_covered,
            'attendee_count': record.attendee_count,
            'notes': record.notes,
        }
        form = TextbookEntryForm(
            request.POST, session=record.session, instance=record
        )
        if form.is_valid():
            record = form.save(commit=False)
            record.recorded_by = request.user
            if record.status == SessionRecord.Status.COMPLETED:
                record.actual_start = record.actual_start or record.planned_start
                record.actual_end = record.actual_end or record.planned_end
            record.save()
            log_audit(
                request, 'SESSION_UPDATE', 'SessionRecord', str(record.id),
                before=before,
                after={
                    'source': 'cahier_de_texte',
                    'date': str(record.date),
                    'content_covered': record.content_covered,
                    'attendee_count': record.attendee_count,
                    'notes': record.notes,
                },
            )
            messages.success(request, _("Ligne du cahier de texte mise à jour."))
            return redirect('core:dashboard:textbook-session',
                            session_id=record.session_id)

    return render(request, 'dashboard/pedagogie/textbook_form.html', {
        'form': form,
        'record': record,
        'session': record.session,
    })


@role_required(*PEDAGOGY_ROLES)
def textbook_print(request, session_id):
    session = get_object_or_404(
        CourseSession.objects.select_related('course'), id=session_id
    )
    if not _can_access_session(request.user, session):
        return render(request, 'dashboard/403.html', status=403)
    context = _textbook_context(request, session)
    context['today'] = timezone.localdate()
    return render(
        request, 'dashboard/pedagogie/textbook_print.html', context
    )


@business_write_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION')
def attendance_take(request):
    """Raccourci de pointage : ouvre directement la feuille du groupe.

    L'historique ne permet pas de saisir les présences ; ce point d'entrée
    évite d'y chercher un bouton qui n'y est pas. Un formateur qui n'anime
    qu'un seul groupe arrive immédiatement sur sa feuille du jour.
    """
    sessions = list(
        _my_sessions(request.user)
        .select_related('course')
        .prefetch_related('formateurs')
        .distinct()
        .order_by('course__title', 'name')
    )
    if len(sessions) == 1:
        return redirect(
            f'{reverse("core:dashboard:group-attendance", args=[sessions[0].id])}'
            f'?date={timezone.localdate().isoformat()}'
        )
    return render(request, 'dashboard/pedagogie/attendance_take.html', {
        'sessions': sessions,
        'today': timezone.localdate(),
    })


@role_required(*PEDAGOGY_ROLES)
def attendance_history(request):
    attendances = Attendance.objects.select_related(
        'enrollment__student', 'enrollment__session__course', 'session_record'
    )
    if not (_is_manager(request.user) or request.user.has_role('ASSISTANT_ADMIN')):
        attendances = attendances.filter(
            enrollment__session__formateurs=request.user
        )

    query = (request.GET.get('q') or '').strip()
    status = request.GET.get('status') or ''
    course_id = request.GET.get('course') or ''
    session_id = request.GET.get('session') or ''
    date_from = request.GET.get('from') or ''
    date_to = request.GET.get('to') or ''

    if query:
        attendances = attendances.filter(
            Q(enrollment__student__first_name__icontains=query) |
            Q(enrollment__student__last_name__icontains=query) |
            Q(enrollment__student__internal_code__icontains=query)
        )
    if status:
        attendances = attendances.filter(status=status)
    if course_id:
        attendances = attendances.filter(
            enrollment__session__course_id=course_id
        )
    if session_id:
        attendances = attendances.filter(
            enrollment__session_id=session_id
        )
    if date_from:
        attendances = attendances.filter(date__gte=date_from)
    if date_to:
        attendances = attendances.filter(date__lte=date_to)

    totals = attendances.aggregate(
        total=Count('id'),
        presents=Count('id', filter=Q(status='PRESENT')),
        absents=Count('id', filter=Q(status='ABSENT')),
        retards=Count('id', filter=Q(status='LATE')),
        excuses=Count('id', filter=Q(status='EXCUSED')),
    )

    recurrent = (
        attendances
        .filter(status__in=['ABSENT', 'LATE', 'EXCUSED'])
        .values('enrollment__student__id',
                'enrollment__student__first_name',
                'enrollment__student__last_name',
                'enrollment__student__internal_code')
        .annotate(count=Count('id'))
        .order_by('-count')[:10]
    )

    paginator = Paginator(attendances.order_by('-date'), 30)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/pedagogie/attendance_history.html', {
        'page': page,
        'totals': totals,
        'recurrent': recurrent,
        'query': query,
        'status_filter': status,
        'course_filter': course_id,
        'session_filter': session_id,
        'date_from': date_from,
        'date_to': date_to,
        'status_choices': Attendance.Status.choices,
        'courses': Course.objects.filter(active=True),
        'sessions': _my_sessions(request.user).select_related('course').distinct(),
    })


# ---------------------------------------------------------------------------
# Ressources pédagogiques
# ---------------------------------------------------------------------------

def _resource_access(user, resource, student=False):
    if user.has_any_role('SUPER_ADMIN', 'ADMIN', 'RESP_PEDA', 'DIRECTION'):
        return True
    if user.has_role('FORMATEUR'):
        return resource.author_id == user.id or (
            resource.session and resource.session.formateurs.filter(
                id=user.id).exists()
        )
    if user.has_role('ETUDIANT'):
        if resource.status != Resource.Status.PUBLISHED:
            return False
        enrollments = Enrollment.objects.filter(
            student=user,
            session__course=resource.course,
        )
        if resource.session_id:
            enrollments = enrollments.filter(session_id=resource.session_id)
        active = enrollments.filter(status=Enrollment.Status.ACTIVE)
        if active.exists():
            return True
        if not resource.published_at:
            return False
        # La date de fin est un jour civil local : la date de publication doit
        # être convertie dans le même fuseau (le lookup __date de la liste fait
        # déjà cette conversion). Utiliser .date() conserverait le jour UTC et,
        # en fin de soirée, rouvrirait l'accès aux ressources publiées après le
        # départ de l'étudiant.
        return enrollments.filter(
            ended_at__isnull=False,
            ended_at__gte=timezone.localdate(resource.published_at),
        ).exists()
    return False


@role_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION')
def resource_list(request):
    resources = Resource.objects.select_related(
        'course', 'module', 'lesson', 'session', 'author'
    ).annotate(feedback_count=Count('feedback', distinct=True)).order_by(
        '-published_at', '-created_at'
    )
    if not _is_manager(request.user):
        resources = resources.filter(
            Q(author=request.user) |
            Q(session__formateurs=request.user)
        ).distinct()

    query = (request.GET.get('q') or '').strip()
    kind = request.GET.get('kind') or ''
    status = request.GET.get('status') or ''
    if query:
        resources = resources.filter(
            Q(title__icontains=query) | Q(description__icontains=query)
        )
    if kind:
        resources = resources.filter(kind=kind)
    if status:
        resources = resources.filter(status=status)

    paginator = Paginator(resources, 20)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/pedagogie/resources.html', {
        'page': page,
        'query': query,
        'kind_filter': kind,
        'status_filter': status,
        'kind_choices': Resource.Kind.choices,
        'status_choices': Resource.Status.choices,
    })


@business_write_required(*MANAGE_ROLES)
def resource_create(request):
    course = None
    course_id = request.GET.get('course')
    if course_id:
        course = Course.objects.filter(id=course_id).first()

    module = None
    module_id = request.GET.get('module')
    if module_id:
        module = Module.objects.select_related('course').filter(
            id=module_id).first()
        if module and not course:
            course = module.course

    lesson = None
    lesson_id = request.GET.get('lesson')
    if lesson_id:
        lesson = Lesson.objects.select_related('module__course').filter(  # i18n-exempt: lookup ORM, jamais affiché
            id=lesson_id).first()
        if lesson and not course:
            course = lesson.module.course

    session = None
    session_id = request.GET.get('session')
    if session_id:
        session = CourseSession.objects.select_related('course').filter(
            id=session_id).first()
        if session and not course:
            course = session.course

    if not course and not _is_manager(request.user):
        first_session = _my_sessions(request.user).select_related('course').first()
        course = first_session.course if first_session else None

    initial = {}
    if course:
        initial['course'] = course.pk
    if module:
        initial['module'] = module.pk
    if lesson:
        initial['lesson'] = lesson.pk
    if session:
        initial['session'] = session.pk

    form = ResourceForm(course=course, initial=initial)
    if request.method == 'POST':
        form = ResourceForm(request.POST, request.FILES, course=course)
        if form.is_valid():
            resource = form.save(commit=False)
            resource.author = request.user
            if resource.status == Resource.Status.PUBLISHED:
                resource.published_at = timezone.now()
            resource.save()
            log_audit(request, 'RESOURCE_CREATE', 'Resource', str(resource.id),
                      after={'title': resource.title,
                             'status': resource.status,
                             'kind': resource.kind})
            messages.success(request, _("Ressource enregistrée."))
            return redirect('core:dashboard:resources')
    return render(request, 'dashboard/pedagogie/resource_form.html', {
        'form': form, 'creating': True,
    })


@business_write_required(*MANAGE_ROLES)
def resource_edit(request, resource_id):
    resource = get_object_or_404(Resource, id=resource_id)
    if not _resource_access(request.user, resource):
        return render(request, 'dashboard/403.html', status=403)
    form = ResourceForm(instance=resource, course=resource.course)
    if request.method == 'POST':
        before = {'title': resource.title, 'status': resource.status}
        form = ResourceForm(
            request.POST, request.FILES, instance=resource,
            course=resource.course,
        )
        if form.is_valid():
            resource = form.save(commit=False)
            if resource.status == Resource.Status.PUBLISHED and not resource.published_at:
                resource.published_at = timezone.now()
            resource.save()
            log_audit(request, 'RESOURCE_EDIT', 'Resource', str(resource.id),
                      before=before,
                      after={'title': resource.title, 'status': resource.status})
            messages.success(request, _("Ressource mise à jour."))
            return redirect('core:dashboard:resources')
    return render(request, 'dashboard/pedagogie/resource_form.html', {
        'form': form, 'resource': resource, 'creating': False,
    })


@role_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION', 'ETUDIANT', 'ASSISTANT_ADMIN')
def resource_download(request, resource_id):
    resource = get_object_or_404(Resource, id=resource_id)
    if not _resource_access(request.user, resource, student=True):
        log_audit(request, 'UNAUTHORIZED_FILE_ACCESS', 'Resource',
                  str(resource.id))
        raise Http404
    if not resource.file:
        raise Http404
    log_audit(request, 'FILE_ACCESS', 'Resource', str(resource.id))
    try:
        return FileResponse(
            resource.file.open('rb'),
            as_attachment=True,
            filename=resource.file.name.rsplit('/', 1)[-1],
        )
    except Exception:
        raise Http404


@role_required('FORMATEUR', 'RESP_PEDA', 'DIRECTION', 'ETUDIANT')
def resource_view(request, resource_id):
    resource = get_object_or_404(Resource, id=resource_id)
    if not _resource_access(request.user, resource, student=True):
        raise Http404
    is_student = (
        request.user.has_role('ETUDIANT') and not request.user.is_elevated
    )
    feedback = resource.feedback.select_related('student')
    my_feedback = None
    if is_student:
        my_feedback = feedback.filter(student=request.user).first()
    return render(request, 'dashboard/pedagogie/resource_view.html', {
        'resource': resource,
        'feedback': feedback,
        'my_feedback': my_feedback,
        'is_student': is_student,
        'feedback_form': ResourceFeedbackForm(),
    })


@role_required('ETUDIANT')
def resource_feedback(request, resource_id):
    if request.user.is_elevated:
        return HttpResponseForbidden(
            _("Consultation seule : cette action relève du rôle métier.")
        )
    resource = get_object_or_404(Resource, id=resource_id)
    if not _resource_access(request.user, resource, student=True):
        raise Http404
    if request.method != 'POST':
        return redirect('core:dashboard:resource-view', resource_id=resource.id)
    form = ResourceFeedbackForm(request.POST)
    if form.is_valid():
        rating = form.cleaned_data.get('rating')
        ResourceFeedback.objects.update_or_create(
            resource=resource,
            student=request.user,
            defaults={
                'rating': int(rating) if rating else None,
                'comment': (form.cleaned_data.get('comment') or '').strip(),
            },
        )
        log_audit(
            request, 'RESOURCE_FEEDBACK', 'Resource', str(resource.id),
            after={
                'student': str(request.user.id),
                'rating': rating or None,
                'comment': (form.cleaned_data.get('comment') or '')[:200],
            },
        )
        messages.success(request, _("Merci, votre retour a été enregistré."))
        return redirect('core:dashboard:resource-view', resource_id=resource.id)
    is_student = True
    feedback = resource.feedback.select_related('student')
    my_feedback = feedback.filter(student=request.user).first()
    return render(request, 'dashboard/pedagogie/resource_view.html', {
        'resource': resource,
        'feedback': feedback,
        'my_feedback': my_feedback,
        'is_student': is_student,
        'feedback_form': form,
    }, status=400)


# ---------------------------------------------------------------------------
# Espace étudiant
# ---------------------------------------------------------------------------

def _student_sessions(user):
    return Enrollment.objects.filter(
        student=user,
        status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED],
    ).select_related('session__course')


@role_required('ETUDIANT')
def student_groups(request):
    """Les groupes de l'apprenant, avec accès direct au chat et aux présences."""
    rows = []
    for enrollment in _student_sessions(request.user):
        conversation, _cree = Conversation.pour_groupe(enrollment.session)
        rows.append({
            'enrollment': enrollment,
            'session': enrollment.session,
            'conversation': conversation,
        })
    return render(request, 'dashboard/etudiant/groups.html', {
        'rows': rows,
    })


@role_required('ETUDIANT')
def student_resources(request):
    enrollments = Enrollment.objects.filter(
        student=request.user
    ).select_related('session__course')
    courses = [e.session.course_id for e in enrollments]

    resources = Resource.objects.filter(
        status=Resource.Status.PUBLISHED,
        course_id__in=courses,
    ).filter(
        (
            Q(session__enrollments__student=request.user,
              session__enrollments__status=Enrollment.Status.ACTIVE) |
            Q(session__enrollments__student=request.user,
              session__enrollments__ended_at__isnull=False,
              published_at__date__lte=F('session__enrollments__ended_at'))
        ) & ~Q(session__isnull=True) |
        (
            Q(session__isnull=True) &
            (
                Q(course__sessions__enrollments__student=request.user,
                  course__sessions__enrollments__status=Enrollment.Status.ACTIVE) |
                Q(course__sessions__enrollments__student=request.user,
                  course__sessions__enrollments__ended_at__isnull=False,
                  published_at__date__lte=F(
                      'course__sessions__enrollments__ended_at'))
            )
        )
    ).distinct().select_related('course', 'module', 'lesson', 'session', 'author')

    course_id = request.GET.get('course') or ''
    kind = request.GET.get('kind') or ''
    query = (request.GET.get('q') or '').strip()
    if course_id:
        resources = resources.filter(course_id=course_id)
    if kind:
        resources = resources.filter(kind=kind)
    if query:
        resources = resources.filter(title__icontains=query)

    paginator = Paginator(resources.order_by('-published_at', '-created_at'), 20)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/etudiant/resources.html', {
        'page': page,
        'enrollments': enrollments,
        'query': query,
        'kind_filter': kind,
        'course_filter': course_id,
        'kind_choices': Resource.Kind.choices,
        'today': timezone.localdate(),
    })


@role_required('ETUDIANT')
def student_attendance(request):
    attendances = Attendance.objects.filter(
        enrollment__student=request.user
    ).select_related(
        'enrollment__session__course', 'session_record'
    )
    status = request.GET.get('status') or ''
    date_from = request.GET.get('from') or ''
    date_to = request.GET.get('to') or ''
    if status:
        attendances = attendances.filter(status=status)
    if date_from:
        attendances = attendances.filter(date__gte=date_from)
    if date_to:
        attendances = attendances.filter(date__lte=date_to)

    totals = attendances.aggregate(
        total=Count('id'),
        presents=Count('id', filter=Q(status='PRESENT')),
        absents=Count('id', filter=Q(status='ABSENT')),
        retards=Count('id', filter=Q(status='LATE')),
        excuses=Count('id', filter=Q(status='EXCUSED')),
    )
    paginator = Paginator(attendances.order_by('-date'), 30)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/etudiant/attendance.html', {
        'page': page,
        'totals': totals,
        'status_filter': status,
        'date_from': date_from,
        'date_to': date_to,
        'status_choices': Attendance.Status.choices,
    })


def _retard_formateur(formateur, date, arrivee):
    """Calcule (heure de début prévue, minutes de retard, pénalité FCFA)."""
    from .periodes import PENALITE_RETARD_PAR_MINUTE, TOLERANCE_RETARD_MINUTES

    débuts = [
        heure for heure in (
            s.heure_debut_ce_jour(date)
            for s in CourseSession.objects.filter(formateurs=formateur).distinct()
        )
        if heure
    ]
    if not débuts or arrivee is None:
        return None, 0, 0
    prévu = min(débuts)
    minutes = max(
        0, (arrivee.hour * 60 + arrivee.minute)
        - (prévu.hour * 60 + prévu.minute)
    )
    penalite = max(0, minutes - TOLERANCE_RETARD_MINUTES) * PENALITE_RETARD_PAR_MINUTE
    return prévu, minutes, penalite


@role_required('DIRECTION', 'ASSISTANT_ADMIN', 'RESP_PEDA')
@require_http_methods(['GET', 'POST'])
def trainer_checkin(request):
    """Pointage quotidien des formateurs, tenu par l'administration.

    Le poste du responsable administratif, du responsable pédagogique, de
    l'administrateur ou du super-administrateur reste connecté : le formateur
    se présente à lui et saisit son nom et son code interne, sans avoir besoin
    de son mot de passe. Le nom et le code sont confrontés au compte actif qui
    porte le rôle FORMATEUR.
    """
    form = TrainerCheckInForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        formateur = form.cleaned_data['trainer']
        today = timezone.localdate()
        arrivee = form.cleaned_data.get('arrival_time') or timezone.localtime().time()
        prevu, retard, penalite = _retard_formateur(formateur, today, arrivee)
        pointage, cree = TrainerCheckIn.objects.get_or_create(
            trainer=formateur, date=today,
            defaults={
                'arrival_time': arrivee,
                'scheduled_start': prevu,
                'retard_minutes': retard,
                'penalite': penalite,
            },
        )
        heure = (pointage.arrival_time or timezone.localtime(pointage.checked_in_at).time()
                 ).strftime('%H:%M')
        if cree:
            log_audit(
                request, 'TRAINER_CHECK_IN', 'TrainerCheckIn',
                str(pointage.pk),
                after={
                    'trainer': formateur.display_label,
                    'trainer_id': str(formateur.pk),
                    'date': today.isoformat(),
                    'arrival_time': heure,
                    'retard_minutes': retard,
                    'penalite': penalite,
                },
            )
            texte = _("Présence de %(nom)s validée à %(heure)s. Bon cours !") % {
                'nom': formateur.display_label, 'heure': heure,
            }
            if retard > 0:
                texte += " " + _(
                    "Retard de %(min)s min (prévu à %(prevu)s) : pénalité %(pen)s FCFA."
                ) % {
                    'min': retard,
                    'prevu': prevu.strftime('%H:%M') if prevu else '—',
                    'pen': penalite,
                }
            messages.success(request, texte)
        else:
            messages.info(
                request,
                _("%(nom)s a déjà pointé aujourd'hui à %(heure)s.") % {
                    'nom': formateur.display_label, 'heure': heure,
                },
            )
        return redirect('core:dashboard:trainer-checkin')

    today = timezone.localdate()
    pointages = (
        TrainerCheckIn.objects.filter(date=today)
        .select_related('trainer')
        .order_by('checked_in_at')
    )
    return render(request, 'public/trainer_checkin.html', {
        'form': form,
        'today': today,
        'checkins': pointages,
    })
