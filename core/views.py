import calendar
from uuid import UUID

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpResponseForbidden, FileResponse, Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.db.models import (
    Q, Sum, Count, F, Case, When, IntegerField, OuterRef, Subquery,
)
from django.db.models.functions import Coalesce
from django.core.paginator import Paginator
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import (
    User, Role, UserRole, AccessRequest, AccountStatus,
    PasswordResetRequest,
    ScholarshipApplication, ScholarshipDocument, Destination,
    Course, CourseSession, Enrollment, Attendance, Payment,
    AccessEvent, Notification, AuditLog,
    ROLE_DASHBOARD_ROUTES, PRIVILEGED_ROLES, RoleKey, ELEVATED_ROLES,
    REQUESTABLE_ROLES, REQUESTABLE_ROLE_CHOICES, ROLES_DISSOUS,
    DIRECTION_ADMIN_ROLES,
    STAFF_CHAT_ROLES,
    Permission, RolePermission, PERMISSION_LABELS,
    Visit, Prospect, ProspectFollowUp, Contact,
    Module, Lesson, Resource, StudentDocument, Conversation,
    CashAccount, CashTransaction, CashClosure, TransactionCategory,
    MOIS,
)
from .annee_academique import STATUTS_SUIVIS
from .forms import (
    LoginForm, RegisterForm, UserCreateForm, UserEditForm,
    AccessApprovalForm, AccessRequestCompletionForm, enrollable_sessions,
    AvatarForm, ScholarshipApplicationForm, ScholarshipDocumentForm,
    AccessEventForm, StudentGroupForm,
)
from .decorators import (
    active_account_required, business_write_required, permission_required,
    ACCESS_REQUEST_REVIEW_ROLES, role_required, roles_attribuables,
    super_admin_required, user_management_required,
)
from .utils import (
    doublon_importe, enrollments_waiting_validation, log_audit,
    notifier_changement_statut_bourse, rapprocher_comptes,
    outstanding_receivables,
    salaire_formateur as calculer_salaire_formateur,
    solde_formateur,
    salaires_formateurs as calculer_salaires_formateurs,
    students_count,
)
from .taches import (
    marqueur_evenements, marqueur_notifications_non_lues, tableau_des_files,
)
from .views_profile import changer_avatar
from .views_comptabilite import _date_filtre
from .graphiques import pour_comptabilite, pour_direction, pour_pedagogie

# Catégories de dépenses qui représentent un salaire, y compris les avances et
# les honoraires de formateur : elles viennent du journal de caisse, pas des
# paiements d'étudiants servant à l'estimation de 30 %.
CATEGORIES_SALAIRES = (
    'Salaires', 'Avances sur salaire', 'Paiements des formateurs',  # i18n-exempt : noms stockés en base, affichés tels quels
)

# Caisse de référence des imports et du « reste du mois » : c'est le compte que
# la saisie et les classeurs alimentent par défaut.
CAISSE_PRINCIPALE = 'Caisse principale'  # i18n-exempt : nom stocké en base, caisse de référence


def peut_gerer_comptes(user):
    """Super admin et assistant admin peuvent gérer les comptes et les rôles."""
    return user.has_any_role('SUPER_ADMIN', 'ASSISTANT_ADMIN')


def roles_attribuables_depuis_fiche(user):
    """Rôles proposés sur la fiche : les postes privilégiés restent au super admin."""
    roles = Role.objects.exclude(key__in=ROLES_DISSOUS)
    if not user.has_role('SUPER_ADMIN'):
        roles = roles.exclude(key__in=PRIVILEGED_ROLES)
    return roles


def home(request):
    if request.user.is_authenticated and request.user.is_active_account:
        return redirect('core:dashboard:dashboard-router')
    return render(request, 'public/home.html')


def login_view(request):
    form = LoginForm()
    if request.method == 'POST':
        form = LoginForm(request.POST)
        if form.is_valid():
            identifier = form.cleaned_data['identifier']
            password = form.cleaned_data['password']

            user = None
            try:
                user_obj = User.objects.get(
                    Q(email__iexact=identifier) | Q(internal_code__iexact=identifier)
                )
                user = authenticate(request, username=user_obj.email, password=password)
            except User.DoesNotExist:
                pass

            if user is not None:
                login(request, user)
                log_audit(request, 'LOGIN', 'User', str(user.id))

                if user.account_status == AccountStatus.PENDING_APPROVAL:
                    if user.needs_access_request:
                        return redirect('core:complete-access-request')
                    return redirect('core:pending-approval')
                elif user.account_status != AccountStatus.ACTIVE:
                    logout(request)
                    messages.error(request, _("Votre compte est désactivé ou suspendu."))
                    return redirect('core:login')

                return redirect('core:dashboard:dashboard-router')
            else:
                messages.error(request, _("Identifiant ou mot de passe incorrect."))

    return render(request, 'public/login.html', {'form': form})


def logout_view(request):
    if request.method != 'POST':
        return redirect('core:home')
    if request.user.is_authenticated:
        log_audit(request, 'LOGOUT', 'User', str(request.user.id))
    logout(request)
    return redirect('core:home')


@require_GET
@never_cache
@active_account_required
def notifications_poll(request):
    """État léger de la cloche pour les nouveaux événements du tableau de bord."""
    taches, notifications, total = tableau_des_files(request.user)
    return JsonResponse({
        'event_cursor': marqueur_evenements(request.user),
        'notification_cursor': marqueur_notifications_non_lues(request.user),
        'total': total,
        'tasks': [
            {
                'name': str(tache['nom']),
                'count': tache['nombre'],
                'url': tache['url'],
            }
            for tache in taches
        ],
        'notifications': [
            {
                'title': notification.title,
                'message': notification.message,
                'link': notification.link,
                'created_at': timezone.localtime(
                    notification.created_at
                ).strftime('%d/%m/%Y %H:%M'),
            }
            for notification in notifications
        ],
    })


def register_view(request):
    form = RegisterForm()
    if request.method == 'POST':
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            user.username = form.cleaned_data['email']
            user.account_status = AccountStatus.PENDING_APPROVAL
            user.set_password(form.cleaned_data['password'])
            user.save()

            # Le rôle choisi est une demande, jamais un rôle effectif.
            requested_course = (
                form.cleaned_data.get('requested_course')
                if form.cleaned_data['requested_role'] == RoleKey.ETUDIANT
                else None
            )
            AccessRequest.objects.create(
                user=user,
                requested_role=form.cleaned_data['requested_role'],
                requested_course=requested_course,
            )

            log_audit(
                request, 'REGISTER', 'User', str(user.id),
                after={
                    'requested_role': form.cleaned_data['requested_role'],
                    'requested_course': (
                        str(requested_course.id) if requested_course else None
                    ),
                },
            )
            login(request, user)
            return redirect('core:pending-approval')

    return render(request, 'public/register.html', {
        'form': form,
        'login_form': LoginForm(auto_id='login_%s'),
    })


@login_required
def pending_approval(request):
    user = request.user
    if user.account_status != AccountStatus.PENDING_APPROVAL:
        if user.account_status == AccountStatus.ACTIVE:
            return redirect(user.dashboard_route)
        return redirect('core:access-denied')
    if user.needs_access_request:
        return redirect('core:complete-access-request')
    return render(request, 'public/pending_approval.html', {
        'access_request': user.pending_access_request,
    })


@login_required
def complete_access_request(request):
    """Complète la demande d'accès d'un compte en attente.

    Aucun rôle n'est attribué ici : le choix reste une demande soumise à la
    décision du super administrateur.
    """
    user = request.user
    if user.account_status != AccountStatus.PENDING_APPROVAL:
        if user.account_status == AccountStatus.ACTIVE:
            return redirect(user.dashboard_route)
        return redirect('core:access-denied')

    pending = user.pending_access_request
    form = AccessRequestCompletionForm(
        instance=user,
        initial={
            'requested_role': pending.requested_role if pending else '',
            'requested_course': pending.requested_course if pending else None,
        },
    )
    if request.method == 'POST':
        form = AccessRequestCompletionForm(request.POST, instance=user)
        if form.is_valid():
            user = form.save()
            access_request = pending or AccessRequest.objects.create(user=user)
            access_request.requested_role = form.cleaned_data['requested_role']
            access_request.requested_course = (
                form.cleaned_data.get('requested_course')
                if form.cleaned_data['requested_role'] == RoleKey.ETUDIANT
                else None
            )
            access_request.status = AccessRequest.Status.PENDING
            access_request.save(update_fields=[
                'requested_role', 'requested_course', 'status',
            ])
            log_audit(
                request, 'ACCESS_REQUEST_SUBMIT', 'AccessRequest',
                str(access_request.id),
                after={
                    'user': str(user.id),
                    'requested_role': access_request.requested_role,
                    'requested_course': (
                        str(access_request.requested_course_id)
                        if access_request.requested_course_id else None
                    ),
                },
            )
            messages.success(request, _("Votre demande d'accès a été enregistrée."))
            return redirect('core:pending-approval')

    return render(request, 'public/access_request.html', {'form': form})


def access_denied(request):
    return render(request, 'public/access_denied.html')


def scholarship_apply(request):
    app_form = ScholarshipApplicationForm()
    doc_form = ScholarshipDocumentForm()

    if request.method == 'POST':
        app_form = ScholarshipApplicationForm(request.POST)
        doc_form = ScholarshipDocumentForm(request.POST, request.FILES)

        if app_form.is_valid() and doc_form.is_valid():
            application = app_form.save()

            doc_mapping = {
                'identity_doc': ScholarshipDocument.DocType.IDENTITY,
                'diplomas': ScholarshipDocument.DocType.DIPLOMA,
                'transcripts': ScholarshipDocument.DocType.TRANSCRIPT,
                'photo': ScholarshipDocument.DocType.PHOTO,
                'motivation_letter': ScholarshipDocument.DocType.MOTIVATION,
            }

            for field_name, doc_type in doc_mapping.items():
                file = request.FILES.get(field_name)
                if file:
                    if file.size > 10 * 1024 * 1024:
                        messages.error(request, _("Le fichier %(nom)s est trop volumineux (max 10 Mo).") % {'nom': file.name})
                        continue

                    ScholarshipDocument.objects.create(
                        application=application,
                        document_type=doc_type,
                        file=file,
                        original_name=file.name,
                        mime_type=getattr(file, 'content_type', 'application/octet-stream'),
                        size_bytes=file.size,
                    )

            log_audit(
                request, 'SCHOLARSHIP_SUBMIT', 'ScholarshipApplication',
                str(application.id),
                after={'reference': application.reference, 'email': application.email}
            )

            return redirect('core:bourses:scholarship-confirmation', reference=application.reference)

    return render(request, 'bourses/candidature.html', {
        'app_form': app_form,
        'doc_form': doc_form,
    })


def scholarship_confirmation(request, reference):
    application = get_object_or_404(ScholarshipApplication, reference=reference)
    return render(request, 'bourses/confirmation.html', {
        'application': application,
    })


def scholarship_tracking(request):
    application = None
    if request.method == 'POST':
        ref = request.POST.get('reference', '').strip()
        token = request.POST.get('token', '').strip()
        try:
            application = ScholarshipApplication.objects.get(
                reference=ref, tracking_token=token
            )
        except (ScholarshipApplication.DoesNotExist, ValueError):
            messages.error(request, _("Aucune candidature trouvée avec ces informations."))

    return render(request, 'bourses/suivi.html', {'application': application})


@login_required
@active_account_required
def dashboard_router(request):
    route = request.user.dashboard_route
    return redirect(route)


@role_required('SUPER_ADMIN')
def super_admin_dashboard(request):
    from .views_comptabilite import accounts_with_balance

    today = timezone.localdate()
    month_start = today.replace(day=1)
    month_transactions = CashTransaction.objects.filter(
        status=CashTransaction.Status.VALIDATED,
        occurred_at__date__gte=month_start,
        occurred_at__date__lte=today,
    )
    salaries_categories = (
        'Salaires', 'Paiements des formateurs', 'Avances sur salaire',  # i18n-exempt: noms de catégories tels qu'enregistrés en base (filtre __in)
    )
    month_income = month_transactions.filter(
        tx_type=CashTransaction.Type.IN
    ).aggregate(total=Sum('amount'))['total'] or 0
    month_expense = month_transactions.filter(
        tx_type=CashTransaction.Type.OUT
    ).aggregate(total=Sum('amount'))['total'] or 0
    month_salaries = month_transactions.filter(
        tx_type=CashTransaction.Type.OUT,
        category__name__in=salaries_categories,
    ).aggregate(total=Sum('amount'))['total'] or 0

    finance = _finance_periode_context(request, today)
    periode_debut = today.replace(
        year=finance['finance_annee'], month=finance['finance_mois'], day=1)
    dernier_jour = calendar.monthrange(
        finance['finance_annee'], finance['finance_mois'])[1]
    periode_fin = periode_debut.replace(day=dernier_jour)
    if periode_fin > today:
        periode_fin = today
    periode_transactions = CashTransaction.objects.filter(
        status=CashTransaction.Status.VALIDATED,
        occurred_at__date__gte=periode_debut,
        occurred_at__date__lte=periode_fin,
    )
    finance.update({
        'finance_debut': periode_debut,
        'finance_fin': periode_fin,
        'finance_net': (
            finance['finance_income'] - finance['finance_expense']
        ),
        'finance_payment_total': Payment.objects.filter(
            status=Payment.Status.COMPLETED,
            paid_at__date__gte=periode_debut,
            paid_at__date__lte=periode_fin,
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'finance_salaries': periode_transactions.filter(
            tx_type=CashTransaction.Type.OUT,
            category__name__in=salaries_categories,
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'finance_transaction_count': periode_transactions.count(),
    })

    paid_per_enrollment = Payment.objects.filter(
        enrollment=OuterRef('pk'),
        status=Payment.Status.COMPLETED,
    ).values('enrollment').annotate(total=Sum('amount')).values('total')
    incomplete_enrollments = Enrollment.objects.filter(
        status=Enrollment.Status.ACTIVE
    ).annotate(
        paid_total=Coalesce(
            Subquery(paid_per_enrollment, output_field=IntegerField()), 0
        )
    ).filter(net_amount__gt=F('paid_total')).count()

    cash_rows = accounts_with_balance()
    entrees_par_compte = {
        ligne['account_id']: ligne['total']
        for ligne in periode_transactions.filter(
            tx_type=CashTransaction.Type.IN
        ).values('account_id').annotate(total=Sum('amount'))
    }
    for row in cash_rows:
        row['income_month'] = entrees_par_compte.get(row['account'].pk, 0)

    context = {
        **finance,
        'pending_requests': AccessRequest.objects.filter(
            status=AccessRequest.Status.PENDING
        ).count(),
        'pending_password_resets': PasswordResetRequest.objects.filter(
            status=PasswordResetRequest.Status.PENDING
        ).exclude(user=request.user).count(),
        'active_students': students_count(only_active=True),
        'scholarship_pending': ScholarshipApplication.objects.filter(
            status=ScholarshipApplication.Status.SUBMITTED
        ).count(),
        'recent_audit': AuditLog.objects.select_related('actor')[:10],
        'recent_access_requests': AccessRequest.objects.select_related(
            'user'
        ).filter(status=AccessRequest.Status.PENDING)[:5],
        'recent_scholarships': ScholarshipApplication.objects.select_related(
            'destination'
        ).order_by('-submitted_at')[:5],
        'enrollments_to_validate': enrollments_waiting_validation(),
        # Contrôle financier global.
        'today': today,
        'month_start': month_start,
        'month_income': month_income,
        'month_expense': month_expense,
        'month_salaries': month_salaries,
        'month_payment_total': Payment.objects.filter(
            status=Payment.Status.COMPLETED,
            paid_at__date__gte=month_start,
            paid_at__date__lte=today,
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'month_transaction_count': month_transactions.count(),
        'pending_transactions': CashTransaction.objects.filter(
            status=CashTransaction.Status.DRAFT
        ).count(),
        'cash_rows': cash_rows,
        'cash_total': sum(row['balance'] for row in cash_rows),
        'cash_income_total': sum(row['income_month'] for row in cash_rows),
        'outstanding_amount': outstanding_receivables(),
        'incomplete_enrollments': incomplete_enrollments,
        'closure_gap_count': CashClosure.objects.exclude(
            difference=0
        ).count(),
        'recent_transactions': CashTransaction.objects.select_related(
            'account', 'category', 'created_by'
        ).order_by('-occurred_at', '-created_at')[:8],
    }
    return render(request, 'dashboard/super_admin/index.html', context)


@role_required('SUPER_ADMIN', 'ADMIN', 'ASSISTANT_ADMIN')
def user_list(request):
    query = request.GET.get('q', '')
    status_filter = request.GET.get('status', '')
    role_filter = request.GET.get('role', '')
    course_filter = request.GET.get('course', '')
    sort_filter = request.GET.get('sort', 'recent')
    est_etudiant = role_filter == RoleKey.ETUDIANT.value
    est_staff = role_filter == 'STAFF'

    tri_choices = [
        ('recent', _("Plus récents")),
        ('name', _("Nom")),
        ('formation', _("Formation")),
    ]
    if sort_filter not in {valeur for valeur, _label in tri_choices}:
        sort_filter = 'recent'
    if sort_filter == 'formation' and not est_etudiant:
        sort_filter = 'recent'

    # Un identifiant invalide ne doit pas transformer la liste en 500.
    if course_filter:
        try:
            course_filter = str(UUID(course_filter))
        except (ValueError, TypeError, AttributeError):
            course_filter = ''
        else:
            if not Course.objects.filter(pk=course_filter, active=True).exists():
                course_filter = ''

    formation_condition = Q(status__in=STATUTS_SUIVIS)
    if est_etudiant and course_filter:
        formation_condition &= Q(session__course_id=course_filter)
    formation = Enrollment.objects.filter(
        student=OuterRef('pk')
    ).filter(
        formation_condition
    ).order_by(
        'session__course__title', '-start_date'
    ).values('session__course__title')[:1]

    users = User.objects.prefetch_related('roles').annotate(
        formation=Subquery(formation)
    )

    if query:
        users = users.filter(
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(email__icontains=query) |
            Q(internal_code__icontains=query)
        )
    if status_filter:
        users = users.filter(account_status=status_filter)
    if est_staff:
        users = users.filter(roles__key__in=STAFF_CHAT_ROLES)
    elif role_filter:
        users = users.filter(roles__key=role_filter)
    if est_etudiant and course_filter:
        users = users.filter(
            enrollments__session__course_id=course_filter,
            enrollments__status__in=STATUTS_SUIVIS,
        )

    if sort_filter == 'formation':
        users = users.order_by('formation', 'last_name', 'first_name')
    elif sort_filter == 'name':
        users = users.order_by('last_name', 'first_name')
    else:
        users = users.order_by('-date_joined')

    paginator = Paginator(users.distinct(), 20)
    page = paginator.get_page(request.GET.get('page', 1))

    return render(request, 'dashboard/super_admin/users.html', {
        'page': page,
        'can_manage_users': peut_gerer_comptes(request.user),
        'query': query,
        'status_filter': status_filter,
        'role_filter': role_filter,
        'course_filter': course_filter,
        'sort_filter': sort_filter,
        'sort_choices': tri_choices,
        'courses': Course.objects.filter(active=True).order_by('title'),
        'show_formation': est_etudiant,
        'status_choices': AccountStatus.choices,
        'role_choices': [('STAFF', _("Staff"))] + [
            (valeur, label) for valeur, label in RoleKey.choices
            if valeur not in ROLES_DISSOUS
        ],
    })


@user_management_required
def user_create(request):
    form = UserCreateForm(user=request.user)
    if request.method == 'POST':
        form = UserCreateForm(request.POST, user=request.user)
        if form.is_valid():
            user = form.save(commit=False)
            user.username = form.cleaned_data['email']
            user.account_status = AccountStatus.ACTIVE
            role_key = form.cleaned_data['role']
            user.generate_internal_code(role_key)

            password = form.cleaned_data.get('password')
            if password:
                user.set_password(password)
            else:
                user.set_unusable_password()
            user.save()

            roles_a_attribuer = (
                DIRECTION_ADMIN_ROLES if role_key in DIRECTION_ADMIN_ROLES
                else (role_key,)
            )
            with transaction.atomic():
                for cle_role in roles_a_attribuer:
                    UserRole.objects.create(
                        user=user,
                        role=Role.objects.get(key=cle_role),
                        assigned_by=request.user,
                    )
                enrollment = None
                if role_key == RoleKey.ETUDIANT:
                    group = form.cleaned_data['session']
                    enrollment = Enrollment.objects.create(
                        student=user, session=group,
                        status=Enrollment.Status.ACTIVE,
                        start_date=timezone.localdate(),
                        monthly_tariff_amount=group.effective_monthly_fee,
                        tariff_amount=group.course.fee_amount,
                        net_amount=group.course.fee_amount,
                        registered_by=request.user,
                        notes=_("Inscription créée à la création du compte."),
                    )

            log_audit(
                request, 'USER_CREATE', 'User', str(user.id),
                after={
                    'email': user.email,
                    'role': role_key,
                    'code': user.internal_code
                }
            )
            if enrollment:
                log_audit(
                    request, 'ENROLLMENT_CREATE', 'Enrollment',
                    str(enrollment.id),
                    after={'student': str(user.id),
                           'session': str(enrollment.session_id),
                           'net': enrollment.net_amount,
                           'source': 'création du compte'},  # i18n-exempt: métadonnée d'audit sérialisée en JSON, non destinée à l'écran
                )

            messages.success(request, _("Utilisateur %(nom)s créé avec succès.") % {'nom': user.get_full_name()})
            return redirect('core:dashboard:user-list')

    return render(request, 'dashboard/super_admin/user_form.html', {
        'form': form, 'can_manage_users': True,
    })


def _warn_student_without_enrollment(request, user):
    """Rappel non bloquant : un compte étudiant actif doit être inscrit.

    Les listes « inscrits » des formulaires (encaissement, feuilles de cours)
    sont construites sur les inscriptions : un compte validé sans inscription
    y est donc invisible. Le groupe ne peut pas être deviné ici, l'inscription
    relève du secrétariat.
    """
    if (user.account_status == AccountStatus.ACTIVE
            and user.has_role(RoleKey.ETUDIANT)
            and not user.enrollments.exclude(
                status=Enrollment.Status.CANCELLED).exists()):
        messages.warning(
            request,
            _("Ce compte étudiant est actif sans inscription : le secrétariat doit l'inscrire à un groupe pour qu'il figure dans la liste des inscrits."),
        )


def _is_last_active_super_admin(user):
    """Vrai si ``user`` est le dernier SUPER_ADMIN encore actif.

    Protège la plateforme d'un verrouillage : on refuse de retirer le rôle ou
    de suspendre le dernier super administrateur actif.
    """
    if not user.has_role(RoleKey.SUPER_ADMIN):
        return False
    if user.account_status != AccountStatus.ACTIVE:
        return False
    return not User.objects.filter(
        roles__key=RoleKey.SUPER_ADMIN,
        account_status=AccountStatus.ACTIVE,
    ).exclude(id=user.id).exists()


@role_required('SUPER_ADMIN', 'ADMIN', 'ASSISTANT_ADMIN')
def user_detail(request, user_id):
    user = get_object_or_404(User, id=user_id)
    audit = AuditLog.objects.filter(
        entity_type='User', entity_id=str(user_id)
    )[:20]
    held_keys = list(user.roles.values_list('key', flat=True))
    is_self = request.user.id == user.id
    can_manage = peut_gerer_comptes(request.user) and not is_self

    # Un étudiant peut suivre plusieurs formations : sa fiche les liste et
    # permet d'ouvrir un nouveau dossier sans passer par le secrétariat.
    est_etudiant = user.has_role(RoleKey.ETUDIANT)
    enrollments = (
        user.enrollments.select_related('session__course')
        .order_by('-enrolled_at')
        if est_etudiant else Enrollment.objects.none()
    )
    add_group_form = StudentGroupForm(student=user) if est_etudiant else None

    return render(request, 'dashboard/super_admin/user_detail.html', {
        'profile_user': user,
        'audit_entries': audit,
        'held_role_keys': held_keys,
        'est_etudiant': est_etudiant,
        'enrollments': enrollments,
        'add_group_form': add_group_form,
        'a_des_groupes': (
            add_group_form.fields['session'].queryset.exists()
            if add_group_form else False
        ),
        'available_roles': (
            roles_attribuables_depuis_fiche(request.user)
            .exclude(key__in=held_keys).order_by('label')
            if can_manage else Role.objects.none()
        ),
        'status_choices': AccountStatus.choices,
        'can_manage_access': can_manage,
        'can_manage_users': peut_gerer_comptes(request.user),
        'can_delete_user': (
            request.user.has_role(RoleKey.SUPER_ADMIN)
            and not is_self
            and not _is_last_active_super_admin(user)
        ),
        'avatar_form': AvatarForm(),
        'is_self': is_self,
    })


@user_management_required
def user_edit(request, user_id):
    user = get_object_or_404(User, id=user_id)
    before = {
        'status': user.account_status,
        'email': user.email,
    }

    form = UserEditForm(instance=user)
    if request.method == 'POST':
        form = UserEditForm(request.POST, instance=user)
        if form.is_valid():
            updated_user = form.save(commit=False)
            if updated_user.account_status != AccountStatus.ACTIVE and _is_last_active_super_admin(user):
                messages.error(
                    request,
                    _("Impossible de désactiver ou suspendre le dernier super administrateur actif."),
                )
                return render(request, 'dashboard/super_admin/user_form.html', {
                    'form': form, 'editing': True, 'profile_user': user,
                    'can_manage_users': True,
                })
            if (updated_user.account_status == AccountStatus.SUSPENDED and
                    before['status'] != AccountStatus.SUSPENDED):
                updated_user.disabled_at = timezone.now()
            elif (updated_user.account_status == AccountStatus.DISABLED and
                  before['status'] != AccountStatus.DISABLED):
                updated_user.disabled_at = timezone.now()
            elif (updated_user.account_status == AccountStatus.ACTIVE and
                  updated_user.disabled_at is not None):
                updated_user.disabled_at = None
            updated_user.save()

            log_audit(
                request, 'USER_EDIT', 'User', str(user.id),
                before=before,
                after={
                    'status': updated_user.account_status,
                    'email': updated_user.email,
                }
            )
            messages.success(request, _("Utilisateur modifié."))
            _warn_student_without_enrollment(request, updated_user)
            return redirect('core:dashboard:user-detail', user_id=user.id)

    return render(request, 'dashboard/super_admin/user_form.html', {
        'form': form, 'editing': True, 'profile_user': user,
        'can_manage_users': True,
    })


@user_management_required
def user_avatar(request, user_id):
    """Le gestionnaire du compte pose la photo depuis sa fiche."""
    compte = get_object_or_404(User, id=user_id)
    if request.method == 'POST':
        changer_avatar(request, compte)
    return redirect('core:dashboard:user-detail', user_id=compte.id)


@user_management_required
def user_role_assign(request, user_id):
    redirect_to_detail = redirect(
        'core:dashboard:user-detail', user_id=user_id)
    if request.method != 'POST':
        return redirect_to_detail

    user = get_object_or_404(User, id=user_id)
    if user.id == request.user.id:
        return HttpResponseForbidden(_("Vous ne pouvez pas modifier vos propres rôles."))

    role_key = request.POST.get('role_key')
    action = request.POST.get('action', 'add')
    if action not in {'add', 'remove'}:
        messages.error(request, _("Action sur le rôle inconnue."))
        return redirect_to_detail

    role = Role.objects.filter(key=role_key).first()
    if role is None:
        messages.error(request, _("Rôle inconnu."))
        return redirect_to_detail

    if role.is_privileged and not request.user.has_role('SUPER_ADMIN'):
        return HttpResponseForbidden(_("Impossible d'attribuer un rôle privilégié."))

    if action == 'add' and role_key in ROLES_DISSOUS:
        messages.error(
            request,
            _("Ce poste est dissous : attribuez « Assistant administratif », qui reprend l'accueil, la caisse et le secrétariat."),
        )
        return redirect_to_detail

    if action == 'add':
        link, created = UserRole.objects.get_or_create(
            user=user, role=role, defaults={'assigned_by': request.user}
        )
        if created:
            if not user.internal_code:
                user.generate_internal_code(role_key)
                user.save(update_fields=['internal_code'])
            log_audit(
                request, 'ROLE_ASSIGN', 'User', str(user.id),
                after={'role': role_key}
            )
            messages.success(request, _("Rôle %(role)s ajouté.") % {'role': role.label})
            if role_key == RoleKey.ETUDIANT and not user.enrollments.exists():
                messages.warning(
                    request,
                    _("Ce compte n'a aucune inscription : le secrétariat doit l'inscrire à un groupe pour qu'il figure dans la liste des inscrits."),
                )
        else:
            messages.info(request, _("Le rôle %(role)s est déjà attribué.") % {'role': role.label})
    else:
        if (role.key == RoleKey.SUPER_ADMIN and
                _is_last_active_super_admin(user)):
            messages.error(
                request,
                _("Impossible de retirer le rôle SUPER_ADMIN au dernier super administrateur actif."),
            )
            return redirect_to_detail
        removed, __ = UserRole.objects.filter(user=user, role=role).delete()
        if removed:
            log_audit(
                request, 'ROLE_REMOVE', 'User', str(user.id),
                after={'role': role_key}
            )
            messages.success(request, _("Rôle %(role)s retiré.") % {'role': role.label})
        else:
            messages.info(request, _("Le rôle %(role)s n'était pas attribué.") % {'role': role.label})

    return redirect_to_detail


@user_management_required
def user_status_change(request, user_id):
    """Change le statut d'accès d'un compte depuis sa fiche (POST uniquement)."""
    redirect_to_detail = redirect(
        'core:dashboard:user-detail', user_id=user_id)
    if request.method != 'POST':
        return redirect_to_detail

    user = get_object_or_404(User, id=user_id)
    if user.id == request.user.id:
        return HttpResponseForbidden(_("Vous ne pouvez pas modifier le statut de votre propre compte."))

    status = request.POST.get('account_status')
    valid_statuses = {choice for choice, _ in AccountStatus.choices}
    if status not in valid_statuses:
        messages.error(request, _("Statut de compte invalide."))
        return redirect_to_detail

    before = user.account_status
    if before == status:
        messages.info(request, _("Le compte a déjà ce statut."))
        return redirect_to_detail

    if status != AccountStatus.ACTIVE and _is_last_active_super_admin(user):
        messages.error(
            request,
            _("Impossible de désactiver le dernier super administrateur actif."),
        )
        return redirect_to_detail

    user.account_status = status
    if status == AccountStatus.ACTIVE:
        user.disabled_at = None
    else:
        user.disabled_at = timezone.now()
    user.save(update_fields=['account_status', 'disabled_at'])

    log_audit(
        request, 'USER_STATUS_CHANGE', 'User', str(user.id),
        before={'status': before}, after={'status': status},
    )
    messages.success(
        request,
        _("Statut du compte passé à « %(statut)s ».") % {'statut': user.get_account_status_display()},
    )
    _warn_student_without_enrollment(request, user)
    return redirect_to_detail


@super_admin_required
def user_delete(request, user_id):
    """Supprime définitivement un compte, avec les garde-fous de la plateforme.

    La suppression n'est ouverte qu'au super administrateur, jamais sur son
    propre compte, jamais sur le dernier super administrateur actif. Un compte
    engagé dans l'historique financier (paiement, certificat) est refusé : la
    désactivation reste la voie normale pour préserver les écritures. Chaque
    suppression réussie laisse sa ligne d'audit, écrite dans la même
    transaction que l'effacement.
    """
    redirect_to_detail = redirect(
        'core:dashboard:user-detail', user_id=user_id)
    if request.method != 'POST':
        return redirect_to_detail

    user = get_object_or_404(User, id=user_id)
    if user.id == request.user.id:
        messages.error(
            request, _("Vous ne pouvez pas supprimer votre propre compte."))
        return redirect_to_detail
    if _is_last_active_super_admin(user):
        messages.error(
            request,
            _("Impossible de supprimer le dernier super administrateur actif."),
        )
        return redirect_to_detail

    resume = {
        'email': user.email,
        'internal_code': user.internal_code,
        'nom': user.get_full_name(),
    }
    try:
        with transaction.atomic():
            log_audit(
                request, 'USER_DELETE', 'User', str(user.id), before=resume)
            user.delete()
    except ProtectedError:
        messages.error(
            request,
            _("Ce compte a des paiements ou des certificats : la suppression est refusée pour préserver l'historique. Désactivez-le à la place."),
        )
        return redirect_to_detail

    messages.success(
        request,
        _("Le compte %(email)s a été supprimé.") % {'email': resume['email']},
    )
    return redirect('core:dashboard:user-list')


@super_admin_required
def permission_matrix(request):
    """Matrice postes × permissions, éditée depuis le tableau de bord super admin.

    Les cases décochées ferment une porte, les cases cochées en ouvrent une : la
    matrice est relue à chaque écran d'encaissement. SUPER_ADMIN et ADMIN ne sont
    pas éditables ici — leur accès transversal est écrit dans les garde-fous,
    cocher leurs cases ne produirait aucun effet et tromperait l'éditeur.
    """
    roles = [role for role in Role.objects.order_by('label')
             if role.key not in ROLES_DISSOUS]
    permissions = list(Permission.objects.order_by('key'))
    editables = {str(role.id) for role in roles if role.key not in ELEVATED_ROLES}
    roles_par_id = {str(role.id): role for role in roles}
    permissions_par_id = {str(p.id): p for p in permissions}
    connues = {(str(role_id), str(permission_id))
               for role_id, permission_id in
               RolePermission.objects.values_list('role', 'permission')}

    if request.method == 'POST':
        cochees = set()
        for valeur in request.POST.getlist('grant'):
            role_id, __, permission_id = valeur.partition(':')
            if role_id in editables and permission_id in permissions_par_id:
                cochees.add((role_id, permission_id))

        dans_la_cible = {pair for pair in connues if pair[0] in editables}
        ajoutees = sorted(cochees - dans_la_cible)
        retirees = sorted(dans_la_cible - cochees)

        with transaction.atomic():
            for role_id, permission_id in ajoutees:
                RolePermission.objects.create(
                    role=roles_par_id[role_id],
                    permission=permissions_par_id[permission_id],
                )
            for role_id, permission_id in retirees:
                RolePermission.objects.filter(
                    role_id=role_id, permission_id=permission_id,
                ).delete()

        if ajoutees or retirees:
            log_audit(
                request, 'ROLE_PERMISSIONS_UPDATE', 'Role', 'matrice',
                before={'retirees': [(roles_par_id[r].key, permissions_par_id[p].key)
                                     for r, p in retirees]},
                after={'ajoutees': [(roles_par_id[r].key, permissions_par_id[p].key)
                                    for r, p in ajoutees]},
            )
            messages.success(
                request,
                _("Matrice enregistrée : %(ajoute)s droit(s) accordé(s), %(retire)s retiré(s).") % {
                    'ajoute': len(ajoutees), 'retire': len(retirees)},
            )
        else:
            messages.info(request, _("Rien n'a changé : la matrice est déjà à jour."))
        return redirect('core:dashboard:role-permissions')

    colonnes = []
    for role in roles:
        editable = str(role.id) in editables
        colonnes.append({
            'role': role,
            'id': str(role.id),
            'editable': editable,
            'nombre': sum(1 for pair in connues if pair[0] == str(role.id)),
        })

    lignes = []
    for permission in permissions:
        lignes.append({
            'cle': permission.key,
            'libelle': PERMISSION_LABELS.get(permission.key, permission.description),
            'cases': [
                {
                    'accordee': (colonne['id'], str(permission.id)) in connues,
                    'valeur': f"{colonne['id']}:{permission.id}",
                    'editable': colonne['editable'],
                }
                for colonne in colonnes
            ],
        })

    return render(request, 'dashboard/super_admin/permissions.html', {
        'colonnes': colonnes,
        'lignes': lignes,
        'total_postes': sum(1 for colonne in colonnes if colonne['editable']),
        'total_droits': sum(1 for pair in connues if pair[0] in editables),
    })


@role_required(*ACCESS_REQUEST_REVIEW_ROLES)
def access_requests_list(request):
    status_filter = request.GET.get('statut', 'all')
    if status_filter not in {'all', 'PENDING', 'APPROVED', 'REJECTED'}:
        status_filter = 'all'

    requests_qs = AccessRequest.objects.select_related(
        'user', 'reviewed_by', 'requested_course'
    )
    if (
        not request.user.is_elevated
        and not request.user.has_role('RESP_PEDA')
    ):
        requests_qs = requests_qs.filter(
            requested_role__in=roles_attribuables(request.user)
        )
    if status_filter != 'all':
        requests_qs = requests_qs.filter(status=status_filter)
    requests_qs = requests_qs.annotate(
        pending_first=Case(
            When(status=AccessRequest.Status.PENDING, then=0),
            default=1,
            output_field=IntegerField(),
        )
    ).order_by('pending_first', '-created_at')

    # La liste et le menu de décision suivent le périmètre de chaque rôle.
    attribuables = roles_attribuables(request.user)

    doublons = {}
    for demande in requests_qs.filter(
        status=AccessRequest.Status.PENDING, requested_role=RoleKey.ETUDIANT
    ):
        importe = doublon_importe(demande.user)
        if importe:
            doublons[demande.user_id] = importe

    return render(request, 'dashboard/super_admin/access_requests.html', {
        'requests': requests_qs,
        'doublons': doublons,
        'role_choices': [
            choix for choix in REQUESTABLE_ROLE_CHOICES if choix[0] in attribuables
        ],
        'roles_attribuables': sorted(attribuables),
        'enrollment_sessions': enrollable_sessions(),
        'status_filter': status_filter,
        'pending_count': AccessRequest.objects.filter(
            status=AccessRequest.Status.PENDING
        ).count(),
        'total_count': AccessRequest.objects.count(),
    })


@role_required(*ACCESS_REQUEST_REVIEW_ROLES)
def access_request_review(request, request_id):
    ar = get_object_or_404(
        AccessRequest.objects.select_related('user'), id=request_id
    )

    if request.method != 'POST':
        return redirect('core:dashboard:access-requests')

    decision = request.POST.get('decision')
    role_key = (request.POST.get('role_key') or '').strip()
    note = (request.POST.get('note') or '').strip()

    if ar.status != AccessRequest.Status.PENDING:
        messages.error(request, _("Cette demande a déjà été traitée."))
        return redirect('core:dashboard:access-requests')

    if ar.user_id == request.user.id:
        return HttpResponseForbidden(_("Vous ne pouvez pas traiter votre propre demande d'accès."))

    # Périmètre de l'appelant : un responsable pédagogique statue sur les rôles
    # de son équipe, pas sur la caisse ou le secrétariat. Le contrôle se fait
    # côté serveur — le grisetage de l'écran n'est qu'une indication.
    cible = role_key if decision == 'approve' else ar.requested_role
    if decision in {'approve', 'reject'} and cible not in roles_attribuables(request.user):
        messages.error(
            request,
            _("Rôle hors de votre périmètre : un super administrateur doit statuer."),
        )
        return redirect('core:dashboard:access-requests')

    before = {
        'request_status': ar.status,
        'assigned_role': ar.assigned_role,
        'account_status': ar.user.account_status,
    }
    ar.reviewed_by = request.user
    ar.reviewed_at = timezone.now()
    ar.decision_note = note

    if decision == 'approve':
        # Seuls les rôles demandables sont attribuables ici. Les rôles
        # d'administration passent par l'écran « Utilisateurs ».
        if role_key not in REQUESTABLE_ROLES:
            messages.error(
                request,
                _("Rôle invalide : choisissez le rôle à attribuer dans la liste."),
            )
            return redirect('core:dashboard:access-requests')

        approval_form = AccessApprovalForm(request.POST)
        if not approval_form.is_valid():
            messages.error(
                request, _("Groupe invalide : choisissez-le dans la liste proposée.")
            )
            return redirect('core:dashboard:access-requests')
        group = approval_form.cleaned_data['session']

        # Un élève peut déjà exister sous un compte importé du classeur, porteur
        # des encaissements. Approuver son nouveau compte créerait une inscription
        # vide et le tableau de bord afficherait « payé 0 » : l'approbateur doit
        # cocher le rapprochement, qui transfère les paiements dans ce compte.
        doublon = None
        rapprocher = False
        if role_key == RoleKey.ETUDIANT:
            doublon = doublon_importe(ar.user)
            rapprocher = bool(doublon and approval_form.cleaned_data['rapprocher'])
            if doublon and not rapprocher:
                messages.error(
                    request,
                    _("Un compte importé au même nom existe déjà avec des paiements (%(email)s). Cochez « Rapprocher le compte importé » avant d'approuver, ou rapprochez les deux comptes au secrétariat.")
                    % {'email': doublon.email},
                )
                return redirect('core:dashboard:access-requests')

        # Un compte étudiant est nécessairement inscrit : le groupe est donc
        # exigé à la validation, sauf si l'étudiant a déjà une inscription
        # (le rapprochement en apporte une depuis le compte importé).
        already_enrolled = ar.user.enrollments.exclude(
            status=Enrollment.Status.CANCELLED
        ).exists() or rapprocher
        if role_key == RoleKey.ETUDIANT and group is None and not already_enrolled:
            messages.error(
                request,
                _("Un compte étudiant doit être inscrit à un groupe : choisissez la formation / le groupe avant d'approuver."),
            )
            return redirect('core:dashboard:access-requests')
        if already_enrolled:
            group = None
            messages.info(
                request,
                _("Ce compte a déjà une inscription : la nouvelle inscription se crée au secrétariat."),
            )

        role = get_object_or_404(Role, key=role_key)
        with transaction.atomic():
            if doublon and rapprocher:
                avant_importe = {
                    'email': doublon.email,
                    'account_status': doublon.account_status,
                }
                resume = rapprocher_comptes(ar.user, doublon)
                log_audit(
                    request, 'ACCOUNT_RECONCILE', 'User', str(doublon.id),
                    before=avant_importe,
                    after={
                        'email': doublon.email,
                        'account_status': AccountStatus.DISABLED,
                        'compte_reel': str(ar.user.id),
                        **resume,
                    },
                )
                messages.success(
                    request,
                    _("Compte importé %(email)s rapproché : %(inscriptions)d inscription(s) et %(paiements)d paiement(s) (%(montant)d FCFA) transférés.")
                    % {
                        'email': doublon.email,
                        'inscriptions': (
                            resume['inscriptions_transferees']
                            + resume['inscriptions_annulees']
                        ),
                        'paiements': resume['paiements'],
                        'montant': resume['montant'],
                    },
                )

            ar.status = AccessRequest.Status.APPROVED
            ar.assigned_role = role_key
            ar.user.account_status = AccountStatus.ACTIVE
            if not ar.user.internal_code:
                ar.user.generate_internal_code(role_key)
            ar.user.save()
            for cle_role in (
                    DIRECTION_ADMIN_ROLES if role_key in DIRECTION_ADMIN_ROLES
                    else (role_key,)):
                UserRole.objects.get_or_create(
                    user=ar.user,
                    role=Role.objects.get(key=cle_role),
                    defaults={'assigned_by': request.user},
                )

            enrollment = None
            if role_key == RoleKey.ETUDIANT and group:
                enrollment, created = Enrollment.objects.get_or_create(
                    student=ar.user, session=group,
                    defaults={
                        'status': Enrollment.Status.ACTIVE,
                        'start_date': timezone.localdate(),
                        'monthly_tariff_amount': group.effective_monthly_fee,
                        'tariff_amount': group.course.fee_amount,
                        'net_amount': group.course.fee_amount,
                        'registered_by': request.user,
                        'notes': _("Inscription créée à la validation du compte."),
                    },
                )
                if created:
                    log_audit(
                        request, 'ENROLLMENT_CREATE', 'Enrollment',
                        str(enrollment.id),
                        after={'student': str(ar.user.id),
                               'session': str(group.id),
                               'net': enrollment.net_amount,
                               'source': 'validation du compte'},  # i18n-exempt: métadonnée d'audit sérialisée en JSON, non destinée à l'écran
                    )

        if enrollment:
            message = _("Compte de %(nom)s approuvé. Inscrit à %(cours)s.") % {'nom': ar.user.get_full_name(), 'cours': enrollment.session.course.title}
        else:
            message = _("Compte de %(nom)s approuvé.") % {'nom': ar.user.get_full_name()}

        Notification.objects.create(
            user=ar.user,
            title=_("Compte approuvé"),
            message=_("Votre compte a été approuvé avec le rôle %(role)s. Votre code : %(code)s") % {'role': role.label, 'code': ar.user.internal_code},
            notification_type=Notification.Type.ACCOUNT_APPROVED,
        )

        log_audit(
            request, 'ACCESS_APPROVE', 'AccessRequest', str(ar.id),
            before=before,
            after={
                'request_status': ar.status,
                'requested_role': ar.requested_role,
                'assigned_role': role_key,
                'account_status': ar.user.account_status,
                'reviewed_by': str(request.user.id),
                'enrollment': str(enrollment.id) if enrollment else None,
            },
        )
        messages.success(request, message)

    elif decision == 'reject':
        ar.status = AccessRequest.Status.REJECTED
        ar.assigned_role = ''
        ar.user.account_status = AccountStatus.REJECTED
        ar.user.save()

        Notification.objects.create(
            user=ar.user,
            title=_("Demande refusée"),
            message=_("Votre demande d'accès a été refusée."),
            notification_type=Notification.Type.ACCOUNT_REJECTED,
        )

        log_audit(
            request, 'ACCESS_REJECT', 'AccessRequest', str(ar.id),
            before=before,
            after={
                'request_status': ar.status,
                'assigned_role': '',
                'account_status': ar.user.account_status,
                'reviewed_by': str(request.user.id),
                'note': note,
            },
        )
        messages.info(request, _("Demande refusée."))

    else:
        messages.error(request, _("Décision invalide."))
        return redirect('core:dashboard:access-requests')

    ar.save()
    return redirect('core:dashboard:access-requests')


@role_required('SUPER_ADMIN')
def audit_log_view(request):
    entries = AuditLog.objects.select_related('actor').prefetch_related(
        'actor__roles'
    )
    query = (request.GET.get('q') or '').strip()
    action_filter = request.GET.get('action') or ''
    entity_filter = request.GET.get('entity') or ''
    actor_filter = request.GET.get('actor') or ''
    date_from = request.GET.get('from') or ''
    date_to = request.GET.get('to') or ''

    if query:
        entries = entries.filter(
            Q(action__icontains=query) |
            Q(entity_type__icontains=query) |
            Q(entity_id__icontains=query) |
            Q(actor__email__icontains=query) |
            Q(actor__first_name__icontains=query) |
            Q(actor__last_name__icontains=query)
        )
    if action_filter:
        entries = entries.filter(action=action_filter)
    if entity_filter:
        entries = entries.filter(entity_type=entity_filter)
    if actor_filter:
        entries = entries.filter(actor_id=actor_filter)
    if date_from:
        entries = entries.filter(created_at__date__gte=date_from)
    if date_to:
        entries = entries.filter(created_at__date__lte=date_to)

    paginator = Paginator(entries, 50)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/super_admin/audit_log.html', {
        'page': page,
        'query': query,
        'action_filter': action_filter,
        'entity_filter': entity_filter,
        'actor_filter': actor_filter,
        'date_from': date_from,
        'date_to': date_to,
        'actions': AuditLog.objects.values_list(
            'action', flat=True
        ).distinct().order_by('action'),
        'entities': AuditLog.objects.values_list(
            'entity_type', flat=True
        ).distinct().order_by('entity_type'),
        'actors': User.objects.filter(
            audit_actions__isnull=False
        ).distinct().order_by('last_name', 'first_name'),
    })


@role_required('SUPER_ADMIN', 'ADMIN')
def scholarship_review_list(request):
    apps = ScholarshipApplication.objects.select_related('destination').all()
    status_filter = request.GET.get('status', '')
    if status_filter:
        apps = apps.filter(status=status_filter)
    paginator = Paginator(apps, 20)
    page = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'dashboard/super_admin/scholarship_review.html', {
        'page': page,
        'status_choices': ScholarshipApplication.Status.choices,
    })


@role_required('SUPER_ADMIN', 'ADMIN')
def scholarship_review_detail(request, app_id):
    app = get_object_or_404(
        ScholarshipApplication.objects.select_related('destination'),
        id=app_id
    )
    documents = app.documents.all()

    if request.method == 'POST':
        if not request.user.has_role('SUPER_ADMIN'):
            return HttpResponseForbidden(_("La décision de bourse est réservée au super administrateur."))
        new_status = request.POST.get('status')
        if new_status not in ScholarshipApplication.Status.values:
            messages.error(request, _("Statut de bourse inconnu."))
            return redirect(
                'core:dashboard:scholarship-review-detail', app.id)

        note = request.POST.get('review_note', '')
        statut_precedent = app.status
        before = {'status': statut_precedent}
        app.status = new_status
        app.reviewed_by = request.user
        app.reviewed_at = timezone.now()
        app.review_note = note
        app.save()

        log_audit(
            request, 'SCHOLARSHIP_REVIEW', 'ScholarshipApplication',
            str(app.id), before=before, after={'status': new_status}
        )
        envoye = None
        if statut_precedent != new_status:
            envoye = notifier_changement_statut_bourse(
                app, statut_precedent, request)
        messages.success(request, _("Statut mis à jour : %(statut)s") % {'statut': app.get_status_display()})
        if envoye is False:
            messages.warning(request, _(
                "Le changement est enregistré, mais l'e-mail au candidat n'a pas pu être envoyé."
            ))
        return redirect('core:dashboard:scholarship-review-list')

    return render(request, 'dashboard/super_admin/scholarship_review.html', {
        'app': app,
        'documents': documents,
        'status_choices': ScholarshipApplication.Status.choices,
        'detail': True,
    })


def _caisse_principale():
    """Caisse de référence du « reste du mois » : celle des imports.

    Le nom est une convention de la base (imports, dotation initiale). Si elle
    a été renommée, on retombe sur la première caisse d'espèces active pour ne
    pas afficher un reste trompeur à zéro.
    """
    caisse = CashAccount.objects.filter(name=CAISSE_PRINCIPALE).first()
    if caisse is None:
        caisse = CashAccount.objects.filter(
            kind=CashAccount.Kind.CASH, active=True
        ).order_by('created_at', 'name').first()
    return caisse


def _finance_periode_context(request, today):
    """Période financière des tableaux de bord : mois en cours par défaut.

    L'année et le mois viennent de la query string ; une valeur absurde revient
    à la période courante plutôt que de transformer un tableau de bord en 500.
    Les années proposées incluent celles où une opération existe, même si elle
    est passée, et toujours l'année en cours. Les autres paramètres, notamment
    un intervalle ``from``/``to`` explicite, sont conservés par le partial.
    """
    def entier(valeur, defaut, bornes):
        try:
            nombre = int(valeur)
        except (TypeError, ValueError):
            return defaut
        return nombre if nombre in bornes else defaut

    annee = entier(request.GET.get('annee'), today.year, range(1900, 2201))
    mois = entier(request.GET.get('mois'), today.month, range(1, 13))
    annees = sorted(
        {d.year for d in CashTransaction.objects.dates('occurred_at', 'year')}
        | {today.year, annee},
        reverse=True,
    )
    transactions = CashTransaction.objects.filter(
        status=CashTransaction.Status.VALIDATED,
        occurred_at__year=annee,
        occurred_at__month=mois,
    )
    caisse = _caisse_principale()
    mouvements_caisse = (
        transactions.filter(account=caisse) if caisse is not None
        else transactions.none()
    )
    totaux_caisse = mouvements_caisse.aggregate(
        entrees=Sum('amount', filter=Q(tx_type=CashTransaction.Type.IN)),
        sorties=Sum('amount', filter=Q(tx_type=CashTransaction.Type.OUT)),
    )
    finance_income_principale = totaux_caisse['entrees'] or 0
    finance_expense_principale = totaux_caisse['sorties'] or 0
    return {
        'finance_annee': annee,
        'finance_mois': mois,
        'finance_annees': annees,
        'finance_mois_choices': MOIS,
        'finance_periode': _("%(mois)s %(annee)s") % {
            'mois': dict(MOIS)[mois], 'annee': annee,
        },
        'finance_income': transactions.filter(
            tx_type=CashTransaction.Type.IN
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'finance_expense': transactions.filter(
            tx_type=CashTransaction.Type.OUT
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'finance_caisse_principale': caisse,
        'finance_income_principale': finance_income_principale,
        'finance_expense_principale': finance_expense_principale,
        'finance_net_principale': (
            finance_income_principale - finance_expense_principale
        ),
    }


@role_required('ADMIN')
def admin_dashboard(request):
    today = timezone.localdate()
    month_start = today.replace(day=1)
    from .views_comptabilite import accounts_with_balance

    month_transactions = CashTransaction.objects.filter(
        status=CashTransaction.Status.VALIDATED,
        occurred_at__date__gte=month_start,
    )
    cash_rows = accounts_with_balance()

    context = {
        'active_students': students_count(only_active=True),
        'pending_requests': AccessRequest.objects.filter(
            status=AccessRequest.Status.PENDING
        ).count(),
        'pending_password_resets': PasswordResetRequest.objects.filter(
            status=PasswordResetRequest.Status.PENDING
        ).exclude(user=request.user).count(),
        'pending_access_requests': AccessRequest.objects.select_related(
            'user', 'requested_course'
        ).filter(status=AccessRequest.Status.PENDING)[:5],
        'total_trainers': User.objects.filter(
            roles__key='FORMATEUR', account_status=AccountStatus.ACTIVE
        ).count(),
        'active_courses': Course.objects.filter(active=True).count(),
        'recent_users': User.objects.prefetch_related('roles').order_by(
            '-date_joined'
        )[:6],
        'month_income': month_transactions.filter(
            tx_type=CashTransaction.Type.IN
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'month_expense': month_transactions.filter(
            tx_type=CashTransaction.Type.OUT
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'cash_rows': cash_rows,
        'cash_total': sum(row['balance'] for row in cash_rows),
        'outstanding_amount': outstanding_receivables(),
        'new_enrollments': Enrollment.objects.filter(
            enrolled_at__date__gte=month_start
        ).count(),
    }
    finance = _finance_periode_context(request, today)
    finance['finance_net'] = finance['finance_income'] - finance['finance_expense']
    context.update(finance)
    return render(request, 'dashboard/admin/index.html', context)


@role_required('DIRECTION')
def direction_dashboard(request):
    today = timezone.localdate()
    month_start = today.replace(day=1)
    period = request.GET.get('period') or 'month'
    date_from = request.GET.get('from') or ''
    date_to = request.GET.get('to') or ''

    payments = Payment.objects.filter(status=Payment.Status.COMPLETED)
    transactions = CashTransaction.objects.filter(
        status=CashTransaction.Status.VALIDATED
    )
    if period == 'day':
        payments = payments.filter(paid_at__date=today)
        transactions = transactions.filter(occurred_at__date=today)
    elif period == 'week':
        from datetime import timedelta
        start = today - timedelta(days=7)
        payments = payments.filter(paid_at__date__gte=start)
        transactions = transactions.filter(occurred_at__date__gte=start)
    elif period == 'year':
        payments = payments.filter(paid_at__year=today.year)
        transactions = transactions.filter(occurred_at__year=today.year)
    elif period == 'custom' and date_from and date_to:
        payments = payments.filter(paid_at__date__gte=date_from,
                                   paid_at__date__lte=date_to)
        transactions = transactions.filter(
            occurred_at__date__gte=date_from,
            occurred_at__date__lte=date_to,
        )
    else:
        payments = payments.filter(paid_at__date__gte=month_start)
        transactions = transactions.filter(occurred_at__date__gte=month_start)

    from .views_comptabilite import accounts_with_balance

    context = {
        'period': period,
        'date_from': date_from,
        'date_to': date_to,
        'total_revenue': transactions.filter(
            tx_type=CashTransaction.Type.IN
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'active_students': students_count(only_active=True),
        'active_sessions': CourseSession.objects.filter(
            status=CourseSession.Status.ACTIVE
        ).count(),
        'new_enrollments': Enrollment.objects.filter(
            enrolled_at__date__gte=month_start
        ).count(),
        'recent_payments': payments.select_related(
            'enrollment__student'
        ).order_by('-paid_at')[:8],
        'visits_count': Visit.objects.filter(
            arrival_at__date__gte=month_start
        ).count(),
        'prospects_count': Prospect.objects.count(),
        'converted_count': Prospect.objects.filter(
            converted_student__isnull=False
        ).count(),
        'total_expenses': transactions.filter(
            tx_type=CashTransaction.Type.OUT
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'cash_rows': accounts_with_balance(),
        'recent_transactions': transactions.select_related(
            'account', 'category'
        ).order_by('-occurred_at')[:8],
        'students_by_session': CourseSession.objects.filter(
            status=CourseSession.Status.ACTIVE
        ).annotate(effectif=Count('enrollments')).select_related('course')[:8],
        'attendance_stats': Attendance.objects.filter(
            date__gte=month_start
        ).aggregate(
            total=Count('id'),
            presents=Count('id', filter=Q(status='PRESENT')),
            absents=Count('id', filter=Q(status='ABSENT')),
        ),
        # Inscriptions ouvertes au guichet : elles attendent une validation
        # avant de pouvoir être encaissées.
        'enrollments_to_validate': enrollments_waiting_validation(),
        'graphiques': pour_direction(),
    }
    return render(request, 'dashboard/direction/index.html', context)


@role_required('ASSISTANT_ADMIN', 'DIRECTION')
def secretaire_dashboard(request):
    finance = _finance_periode_context(request, timezone.localdate())
    finance['finance_net'] = finance['finance_income'] - finance['finance_expense']
    context = {
        **finance,
        'pending_enrollments': Enrollment.objects.filter(
            status=Enrollment.Status.PENDING
        ).count(),
        'recent_enrollments': Enrollment.objects.select_related(
            'student', 'session__course'
        ).order_by('-enrolled_at')[:10],
        'total_enrollments': Enrollment.objects.count(),
        'documents_count': StudentDocument.objects.count(),
        'converted_prospects': Prospect.objects.filter(
            converted_student__isnull=False
        ).count(),
        'awaiting_prospects': Prospect.objects.filter(
            status__in=[
                Prospect.Status.NEW, Prospect.Status.TO_CONTACT,
                Prospect.Status.FOLLOW_UP, Prospect.Status.INTERESTED,
            ]
        ).count(),
    }
    return render(request, 'dashboard/secretaire/index.html', context)


@role_required('ASSISTANT_ADMIN', 'DIRECTION')
def comptabilite_dashboard(request):
    today = timezone.localdate()
    from .views_comptabilite import accounts_with_balance

    validated = CashTransaction.objects.filter(
        status=CashTransaction.Status.VALIDATED
    )
    finance = _finance_periode_context(request, today)
    finance['finance_net'] = finance['finance_income'] - finance['finance_expense']
    cash_rows = accounts_with_balance()
    context = {
        **finance,
        'total_revenue_month': finance['finance_income'],
        'recent_payments': Payment.objects.select_related(
            'enrollment__student', 'recorded_by'
        ).order_by('-paid_at')[:10],
        'total_expenses_month': finance['finance_expense'],
        'today_in': validated.filter(
            tx_type=CashTransaction.Type.IN,
            occurred_at__date=today,
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'today_out': validated.filter(
            tx_type=CashTransaction.Type.OUT,
            occurred_at__date=today,
        ).aggregate(total=Sum('amount'))['total'] or 0,
        'pending_transactions': CashTransaction.objects.filter(
            status=CashTransaction.Status.DRAFT
        ).count(),
        'cash_rows': cash_rows,
        'recent_transactions': CashTransaction.objects.select_related(
            'account', 'category'
        ).order_by('-occurred_at')[:10],
        'closure_today': CashClosure.objects.filter(date=today).count(),
        'total_balance': sum(row['balance'] for row in cash_rows),
        'enrollments_to_validate': enrollments_waiting_validation(),
        'graphiques': pour_comptabilite(),
    }
    context['net_month'] = (
        context['total_revenue_month'] - context['total_expenses_month']
    )
    return render(request, 'dashboard/comptabilite/index.html', context)


@role_required('RESP_PEDA')
def responsable_pedagogique_dashboard(request):
    """Vue d'ensemble : catalogue, groupes actifs et assiduité récente."""
    context = {
        'courses': Course.objects.filter(active=True),
        'active_sessions': CourseSession.objects.filter(
            status=CourseSession.Status.ACTIVE
        ).select_related('course').prefetch_related('formateurs'),
        'modules_count': Module.objects.count(),
        'lessons_count': Lesson.objects.count(),
        'sessions_count': CourseSession.objects.count(),
        'attendance_totals': Attendance.objects.aggregate(
            total=Count('id'),
            presents=Count('id', filter=Q(status='PRESENT')),
            absents=Count('id', filter=Q(status='ABSENT')),
            late=Count('id', filter=Q(status='LATE')),
        ),
        'published_resources': Resource.objects.filter(
            status=Resource.Status.PUBLISHED
        ).count(),
        'enrollments_to_validate': enrollments_waiting_validation(),
        'graphiques': pour_pedagogie(),
    }
    return render(request, 'dashboard/responsable_pedagogique/index.html', context)


@role_required('FORMATEUR')
def formateur_dashboard(request):
    """Groupes animés par le formateur, avec accès direct au chat et aux présences."""
    sessions = CourseSession.objects.filter(
        formateurs=request.user,
        status__in=[CourseSession.Status.ACTIVE, CourseSession.Status.PLANNED]
    ).select_related('course').prefetch_related('formateurs')
    student_count = Enrollment.objects.filter(
        session__in=sessions,
        status=Enrollment.Status.ACTIVE,
    ).count()

    recent_absences = Attendance.objects.filter(
        enrollment__session__in=sessions,
        status__in=[Attendance.Status.ABSENT, Attendance.Status.LATE],
    ).select_related(
        'enrollment__student', 'enrollment__session__course'
    ).order_by('-date')[:10]

    return render(request, 'dashboard/formateur/index.html', {
        'sessions': sessions,
        'student_count': student_count,
        'recent_absences': recent_absences,
        'published_resources': Resource.objects.filter(
            author=request.user,
            status=Resource.Status.PUBLISHED,
        ).count(),
        'salaire': calculer_salaire_formateur(request.user),
        'solde': solde_formateur(request.user),
        'today': timezone.localdate(),
    })


@role_required('DIRECTION', 'ASSISTANT_ADMIN', 'COMPTABLE')
def salaires_formateurs(request):
    """Part estimée par formateur et salaires réellement sortis de la caisse."""
    salaires = calculer_salaires_formateurs()

    recherche = (request.GET.get('q') or '').strip()
    categorie = request.GET.get('categorie') or ''
    if categorie not in CATEGORIES_SALAIRES:
        categorie = ''
    date_from = _date_filtre(request.GET.get('from') or '')
    date_to = _date_filtre(request.GET.get('to') or '')

    payes = CashTransaction.objects.filter(
        tx_type=CashTransaction.Type.OUT,
        status=CashTransaction.Status.VALIDATED,
        category__name__in=([categorie] if categorie else CATEGORIES_SALAIRES),
    ).select_related('category', 'account')
    if recherche:
        payes = payes.filter(
            Q(label__icontains=recherche) |
            Q(counterparty__icontains=recherche) |
            Q(description__icontains=recherche)
        )
    if date_from:
        payes = payes.filter(occurred_at__date__gte=date_from)
    if date_to:
        payes = payes.filter(occurred_at__date__lte=date_to)
    payes = payes.order_by('-occurred_at')

    return render(request, 'dashboard/comptabilite/salaires_formateurs.html', {
        'salaires': salaires,
        'total_salaire': sum(ligne['salary'] for ligne in salaires),
        'total_paiements': sum(ligne['payments_total'] for ligne in salaires),
        'salaires_payes': payes,
        'total_salaires_payes': payes.aggregate(total=Sum('amount'))['total'] or 0,
        'nb_salaires_payes': payes.count(),
        'categories_salaires': CATEGORIES_SALAIRES,
        'recherche': recherche,
        'categorie_filtre': categorie,
        'date_from': date_from,
        'date_to': date_to,
    })


@role_required('ETUDIANT')
def etudiant_dashboard(request):
    today = timezone.localdate()
    enrollments = Enrollment.objects.filter(
        student=request.user
    ).select_related('session__course')

    payments = Payment.objects.filter(
        enrollment__student=request.user
    ).order_by('-paid_at')

    attendances = Attendance.objects.filter(
        enrollment__student=request.user
    ).order_by('-date')[:20]
    course_ids = [e.session.course_id for e in enrollments]
    resources = Resource.objects.filter(
        status=Resource.Status.PUBLISHED,
        course_id__in=course_ids,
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
    ).distinct().select_related('course', 'module', 'author').order_by(
        '-published_at'
    )[:10]

    paiements_mensuels = Payment.objects.filter(
        enrollment__in=enrollments,
        status=Payment.Status.COMPLETED,
        motif=Payment.Motif.MONTHLY,
    ).values(
        'enrollment_id', 'period_year', 'period_month',
    ).annotate(total=Sum('amount'))
    paye_par_mois = {
        (ligne['enrollment_id'], ligne['period_year'], ligne['period_month']):
            ligne['total']
        for ligne in paiements_mensuels
    }
    situation_mensuelle = []
    balance = 0
    for enrollment in enrollments:
        # Seules les inscriptions actives font l'objet d'un reste à payer affiché.
        if enrollment.status != Enrollment.Status.ACTIVE:
            continue
        for year, month in enrollment.billing_periods():
            # Seuls les mois déjà exigibles entrent dans le reste à payer.
            if not enrollment.mois_exigible(year, month, today):
                continue
            due = enrollment.monthly_amount_due(year, month)
            if due <= 0:
                continue
            paid = paye_par_mois.get((enrollment.pk, year, month), 0)
            remaining = max(due - paid, 0)
            situation_mensuelle.append({
                'course': enrollment.session.course.title,
                'year': year,
                'month': dict(MOIS)[month],
                'due': due,
                'paid': paid,
                'remaining': remaining,
            })
            balance += remaining

    total_due = sum(e.total_due for e in enrollments)
    total_paid = sum(
        p.amount for p in payments if p.status == Payment.Status.COMPLETED
    )
    # Chaque groupe de l'apprenant ouvre son chat d'ensemble, creer a la vollee.
    groupes = []
    for enrollment in enrollments:
        if enrollment.status not in (
            Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED,
        ):
            continue
        conversation, _cree = Conversation.pour_groupe(enrollment.session)
        groupes.append({
            'enrollment': enrollment,
            'session': enrollment.session,
            'conversation': conversation,
        })
    return render(request, 'dashboard/etudiant/index.html', {
        'enrollments': enrollments,
        'payments': payments,
        'attendances': attendances,
        'resources': resources,
        'today': today,
        'attendance_totals': Attendance.objects.filter(
            enrollment__student=request.user
        ).aggregate(
            total=Count('id'),
            presents=Count('id', filter=Q(status='PRESENT')),
            absents=Count('id', filter=Q(status='ABSENT')),
            late=Count('id', filter=Q(status='LATE')),
        ),
        'total_due': total_due,
        'total_paid': total_paid,
        'balance': balance,
        'monthly_situation': situation_mensuelle,
        'groupes': groupes,
    })


@role_required('ASSISTANT_ADMIN')
def accueil_dashboard(request):
    form = AccessEventForm()
    if request.method == 'POST':
        if request.user.is_elevated:
            return HttpResponseForbidden(_("Consultation seule : cette action relève du rôle métier."))
        form = AccessEventForm(request.POST)
        if form.is_valid():
            event = form.save(commit=False)
            event.recorded_by = request.user
            event.save()
            log_audit(
                request, 'ACCESS_EVENT', 'AccessEvent', str(event.id),
                after={'type': event.event_type}
            )
            messages.success(request, _("Événement enregistré."))
            form = AccessEventForm()

    recent_events = AccessEvent.objects.select_related(
        'person', 'recorded_by'
    )[:20]

    today = timezone.localdate()
    visits_today = Visit.objects.filter(
        arrival_at__date=today
    ).select_related('contact', 'reason', 'agent')
    return render(request, 'dashboard/accueil/index.html', {
        'form': form,
        'recent_events': recent_events,
        'entries_today': AccessEvent.objects.filter(
            event_type=AccessEvent.EventType.ENTRY,
            occurred_at__date=today,
        ).count(),
        'exits_today': AccessEvent.objects.filter(
            event_type=AccessEvent.EventType.EXIT,
            occurred_at__date=today,
        ).count(),
        'visits_today': visits_today,
        'visits_today_count': visits_today.count(),
        'present_count': Visit.objects.filter(
            status=Visit.Status.IN_PROGRESS, departure_at__isnull=True
        ).count(),
        'open_prospects': Prospect.objects.filter(
            status__in=[
                Prospect.Status.NEW, Prospect.Status.TO_CONTACT,
                Prospect.Status.CONTACTED, Prospect.Status.INFO_GIVEN,
                Prospect.Status.FOLLOW_UP, Prospect.Status.INTERESTED,
                Prospect.Status.ENROLLING,
            ]
        ).count(),
        'follow_ups_today': Prospect.objects.filter(
            next_follow_up__lte=today
        ).exclude(
            status__in=[Prospect.Status.ENROLLED,
                        Prospect.Status.NOT_INTERESTED,
                        Prospect.Status.ARCHIVED]
        ).select_related('contact', 'course')[:8],
        'recent_prospects': Prospect.objects.select_related(
            'contact', 'course', 'agent'
        )[:8],
    })


@login_required
def serve_private_file(request, doc_id):
    doc = get_object_or_404(ScholarshipDocument, id=doc_id)
    app = doc.application

    is_owner = (
        request.user.is_authenticated and
        app.applicant_user_id == request.user.id
    )
    is_admin = request.user.has_any_role('SUPER_ADMIN', 'ADMIN')

    if not is_owner and not is_admin:
        log_audit(
            request, 'UNAUTHORIZED_FILE_ACCESS', 'ScholarshipDocument',
            str(doc.id)
        )
        raise Http404

    log_audit(
        request, 'FILE_ACCESS', 'ScholarshipDocument', str(doc.id),
        after={'document_type': doc.document_type}
    )

    try:
        return FileResponse(
            doc.file.open('rb'),
            content_type=doc.mime_type,
            as_attachment=True,
            filename=doc.original_name
        )
    except Exception:
        raise Http404
