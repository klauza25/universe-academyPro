"""Tests de la pédagogie : programmes, groupes, présences et ressources."""
from datetime import time as dt_time, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.admin import FormuleGroupeAdmin
from core.forms import EnrollmentForm, NewEnrollmentForm, enrollable_sessions
from core.models import (
    Attendance, Conversation, Course, CourseSession, Enrollment, Lesson, Module,
    Resource, MOIS, Payment, ResourceFeedback, RoleKey, SessionRecord,
)

from .base import BusinessTestBase


class PedagogyTestBase(BusinessTestBase):
    def setUp(self):
        self.trainer_client = self.client_for(self.formateur)
        self.manager_client = self.client_for(self.peda)

    def make_resource(self, **kwargs):
        defaults = {
            'title': 'Support de cours',
            'course': self.course,
            'kind': Resource.Kind.COURSE,
            'status': Resource.Status.PUBLISHED,
            'author': self.formateur,
            'html_content': '<p>Contenu</p>',
        }
        defaults.update(kwargs)
        return Resource.objects.create(**defaults)


class ProgramTests(PedagogyTestBase):
    def test_manager_can_add_a_course_from_the_program_page(self):
        response = self.manager_client.post(
            reverse('core:dashboard:course-create'),
            {
                'title': 'Anglais',
                'domain': 'Langues',
                'description': 'Anglais général',
                'duration_months': 6,
                'fee_amount': 120000,
                'monthly_fee_amount': 20000,
                'certificate_eligible': True,
            },
        )
        course = Course.objects.get(title='Anglais')
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}#formation-{course.pk}',
            fetch_redirect_response=False,
        )
        self.assertEqual(course.domain, 'Langues')
        self.assertTrue(course.active)
        self.assert_audited('COURSE_CREATE', course.pk)

    def test_manager_can_edit_a_course_without_changing_existing_tariffs(self):
        response = self.manager_client.post(
            reverse('core:dashboard:course-edit', args=[self.course.pk]),
            {
                'title': 'Informatique générale',
                'domain': 'Informatique',
                'description': 'Bureautique et bases',
                'duration_months': 4,
                'fee_amount': 160000,
                'monthly_fee_amount': 40000,
                'certificate_eligible': False,
            },
        )
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}#formation-{self.course.pk}',
            fetch_redirect_response=False,
        )
        self.course.refresh_from_db()
        self.enrollment.refresh_from_db()
        self.assertEqual(self.course.title, 'Informatique générale')
        self.assertEqual(self.course.monthly_fee_amount, 40000)
        self.assertEqual(self.enrollment.tariff_amount, 100000)
        self.assert_audited('COURSE_EDIT', self.course.pk)

    def test_manager_archives_and_restores_course_without_deleting_history(self):
        archive_url = reverse(
            'core:dashboard:course-archive', args=[self.course.pk])
        restore_url = reverse(
            'core:dashboard:course-restore', args=[self.course.pk])
        response = self.manager_client.post(archive_url)
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}?archives=1'
            f'#formation-{self.course.pk}',
            fetch_redirect_response=False,
        )
        self.course.refresh_from_db()
        self.assertFalse(self.course.active)
        self.assertTrue(CourseSession.objects.filter(pk=self.session.pk).exists())
        self.assertTrue(Enrollment.objects.filter(pk=self.enrollment.pk).exists())
        self.assertNotIn(
            self.session.pk,
            enrollable_sessions().values_list('pk', flat=True),
        )
        self.assertNotIn(
            self.session.pk,
            EnrollmentForm().fields['session'].queryset.values_list(
                'pk', flat=True),
        )
        self.assertNotIn(
            self.session.pk,
            NewEnrollmentForm().fields['session'].queryset.values_list(
                'pk', flat=True),
        )
        self.assertIn(
            self.session.pk,
            EnrollmentForm(instance=self.enrollment).fields[
                'session'
            ].queryset.values_list('pk', flat=True),
        )
        self.assertNotContains(
            self.manager_client.get(reverse('core:dashboard:programs')),
            'Développement Web',
        )
        self.assertContains(
            self.manager_client.get(
                reverse('core:dashboard:programs'), {'archives': '1'}),
            'Développement Web',
        )
        self.assert_audited('COURSE_ARCHIVE', self.course.pk)

        response = self.manager_client.post(restore_url)
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}#formation-{self.course.pk}',
            fetch_redirect_response=False,
        )
        self.course.refresh_from_db()
        self.assertTrue(self.course.active)
        self.assert_audited('COURSE_RESTORE', self.course.pk)

    def test_only_academic_managers_can_manage_courses(self):
        self.assertEqual(
            self.trainer_client.get(
                reverse('core:dashboard:course-create')).status_code,
            403,
        )
        # L'assistant administratif fait partie des gestionnaires pédagogiques.
        self.assertEqual(
            self.client_for(self.secretaire).get(
                reverse('core:dashboard:course-edit', args=[self.course.pk]),
            ).status_code,
            200,
        )
        self.assertEqual(
            self.manager_client.get(
                reverse('core:dashboard:course-archive',
                        args=[self.course.pk])).status_code,
            405,
        )

    def test_program_page_shows_course_management_actions_to_managers(self):
        response = self.manager_client.get(
            reverse('core:dashboard:programs'))
        self.assertContains(
            response, reverse('core:dashboard:course-create'))
        self.assertContains(
            response,
            reverse('core:dashboard:course-edit', args=[self.course.pk]),
        )
        self.assertContains(
            response,
            reverse('core:dashboard:course-archive', args=[self.course.pk]),
        )
        self.assertEqual(
            self.manager_client.get(
                reverse('core:dashboard:course-create')).status_code,
            200,
        )

    def test_manager_can_create_module_and_lesson(self):
        response = self.manager_client.post(
            reverse('core:dashboard:module-create'),
            {
                'course': self.course.pk,
                'title': 'Module CSS',
                'description': 'Mise en forme',
                'order': 2,
                'planned_hours': 15,
            },
        )
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}#formation-{self.course.pk}',
            fetch_redirect_response=False,
        )
        module = Module.objects.get(title='Module CSS')
        self.assert_audited('MODULE_CREATE', module.pk)

        response = self.manager_client.post(
            reverse('core:dashboard:lesson-create'),
            {
                'module': module.pk,
                'title': 'Sélecteurs CSS',
                'objectives': 'Savoir cibler les éléments',
                'order': 1,
                'planned_hours': 3,
            },
        )
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}#module-{module.pk}',
            fetch_redirect_response=False,
        )
        lesson = Lesson.objects.get(title='Sélecteurs CSS')
        self.assert_audited('LESSON_CREATE', lesson.pk)

    def test_trainer_can_create_module(self):
        response = self.trainer_client.post(
            reverse('core:dashboard:module-create'),
            {
                'course': self.course.pk,
                'title': 'Module JavaScript',
                'description': 'Interactivité côté client',
                'order': 3,
                'planned_hours': 12,
            },
        )
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}#formation-{self.course.pk}',
            fetch_redirect_response=False,
        )
        module = Module.objects.get(title='Module JavaScript')
        self.assertEqual(module.course, self.course)
        self.assert_audited('MODULE_CREATE', module.pk)

    def test_trainer_can_edit_module(self):
        module = Module.objects.create(
            course=self.course, title='Module v1', order=1, planned_hours=10,
        )
        response = self.trainer_client.post(
            reverse('core:dashboard:module-edit', args=[module.pk]),
            {
                'course': self.course.pk,
                'title': 'Module v2',
                'description': '',
            },
        )
        self.assertRedirects(
            response,
            f'{reverse("core:dashboard:programs")}#formation-{self.course.pk}',
            fetch_redirect_response=False,
        )
        module.refresh_from_db()
        self.assertEqual(module.title, 'Module v2')
        # Les heures historiques restent en base mais ne sont plus éditées.
        self.assertEqual(module.planned_hours, 10)
        self.assert_audited('MODULE_EDIT', module.pk)

    def test_trainer_sees_manage_buttons_on_programs(self):
        response = self.trainer_client.get(reverse('core:dashboard:programs'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, reverse('core:dashboard:module-create'))

    def test_formulaires_de_creation_sont_sur_la_page_programmes(self):
        """Le responsable pédagogique crée module et leçon sans quitter la page."""
        response = self.manager_client.get(reverse('core:dashboard:programs'))
        self.assertContains(
            response, f'action="{reverse("core:dashboard:module-create")}"')
        self.assertContains(
            response, f'action="{reverse("core:dashboard:lesson-create")}"')

    def test_formulaire_module_preselectionne_la_formation(self):
        response = self.manager_client.get(
            reverse('core:dashboard:module-create'),
            {'course': self.course.pk},
        )
        self.assertEqual(
            str(response.context['form']['course'].value()),
            str(self.course.pk),
        )

    def test_module_cree_sans_ordre_prend_la_suite(self):
        response = self.manager_client.post(
            reverse('core:dashboard:module-create'),
            {
                'course': self.course.pk,
                'title': 'Module sans ordre',
                'description': '',
                'order': '',
                'planned_hours': '',
            },
        )
        self.assertEqual(response.status_code, 302)
        module = Module.objects.get(title='Module sans ordre')
        self.assertEqual(module.order, self.module.order + 1)
        self.assertEqual(module.planned_hours, 0)
        self.assertEqual(
            response['Location'],
            f'{reverse("core:dashboard:programs")}#formation-{self.course.pk}',
        )

    def test_lecon_creee_sans_ordre_prend_la_suite(self):
        response = self.manager_client.post(
            reverse('core:dashboard:lesson-create'),
            {
                'module': self.module.pk,
                'title': 'Leçon sans ordre',
                'objectives': '',
                'order': '',
                'planned_hours': '',
            },
        )
        self.assertEqual(response.status_code, 302)
        lesson = Lesson.objects.get(title='Leçon sans ordre')
        self.assertEqual(lesson.order, self.lesson.order + 1)
        self.assertEqual(lesson.planned_hours, 0)
        self.assertIn(f'#module-{self.module.pk}', response['Location'])


class AttendanceTests(PedagogyTestBase):
    def attendance_url(self, session=None):
        return reverse(
            'core:dashboard:group-attendance',
            args=[(session or self.session).pk],
        )

    def test_trainer_records_presence_for_his_group(self):
        response = self.trainer_client.post(
            self.attendance_url(),
            {
                'date': self.local_date(),
                f'status_{self.enrollment.pk}': Attendance.Status.LATE,
                f'note_{self.enrollment.pk}': 'Retard de transport',
            },
        )
        self.assertRedirects(
            response,
            f'{self.attendance_url()}?date={self.local_date()}',
            fetch_redirect_response=False,
        )
        attendance = Attendance.objects.get(enrollment=self.enrollment)
        self.assertEqual(attendance.status, Attendance.Status.LATE)
        self.assertEqual(attendance.note, 'Retard de transport')
        self.assertIsNone(attendance.session_record)
        self.assertEqual(attendance.recorded_by, self.formateur)
        self.assert_audited('ATTENDANCE_RECORD', self.session.pk)

    def test_invalid_status_is_ignored(self):
        self.trainer_client.post(
            self.attendance_url(),
            {
                'date': self.local_date(),
                f'status_{self.enrollment.pk}': 'INVENTE',
            },
        )
        self.assertFalse(Attendance.objects.exists())

    def test_other_trainer_cannot_take_attendance(self):
        other = self.make_user(RoleKey.FORMATEUR, 'formateur2@test.local')
        response = self.client_for(other).post(
            self.attendance_url(),
            {
                'date': self.local_date(),
                f'status_{self.enrollment.pk}': Attendance.Status.PRESENT,
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Attendance.objects.exists())

    def test_secretary_can_read_but_not_edit_attendance(self):
        secretary_client = self.client_for(self.secretaire)
        response = secretary_client.get(self.attendance_url())
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="ua-attendance-all"')
        response = secretary_client.post(
            self.attendance_url(),
            {
                'date': self.local_date(),
                f'status_{self.enrollment.pk}': Attendance.Status.PRESENT,
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Attendance.objects.exists())

    def test_attendance_sheet_proposes_bulk_present(self):
        response = self.trainer_client.get(self.attendance_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ua-attendance-all"')
        self.assertContains(response, 'id="ua-attendance-count"')
        self.assertContains(response, 'data-label-clear="Tout décocher"')
        self.assertContains(response, 'ua-attendance-table')
        self.assertContains(response, 'Tout cocher')
        self.assertContains(response, 'Tout décocher')

    def test_attendance_sheet_proposes_bulk_absent(self):
        response = self.trainer_client.get(self.attendance_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ua-attendance-all-absent"')
        self.assertContains(response, 'Tout cocher absent')
        self.assertContains(response, 'data-absent="ABSENT"')

    def make_extra_group(self, name, trainer=None):
        session = CourseSession.objects.create(
            course=self.course,
            name=name,
            starts_at=self.today,
            ends_at=self.today + timedelta(days=30),
            schedule='Lun-Ven 18h-20h',
            status=CourseSession.Status.ACTIVE,
        )
        if trainer is not None:
            session.formateurs.add(trainer)
        return session

    def test_quick_attendance_opens_the_only_group(self):
        response = self.trainer_client.get(
            reverse('core:dashboard:attendance-take'))
        self.assertRedirects(
            response,
            f'{self.attendance_url()}?date={self.local_date()}',
            fetch_redirect_response=False,
        )

    def test_quick_attendance_lists_all_groups_of_the_trainer(self):
        second = self.make_extra_group('Groupe du soir', self.formateur)
        response = self.trainer_client.get(
            reverse('core:dashboard:attendance-take'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.session.display_name)
        self.assertContains(response, second.display_name)

    def test_quick_attendance_lists_only_the_trainers_groups(self):
        second = self.make_extra_group('Groupe du soir', self.formateur)
        other = self.make_user(RoleKey.FORMATEUR, 'formateur4@test.local')
        foreign = self.make_extra_group('Groupe étranger', other)
        response = self.trainer_client.get(
            reverse('core:dashboard:attendance-take'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, second.display_name)
        self.assertNotContains(response, foreign.display_name)

    def test_quick_attendance_is_reserved_to_business_roles(self):
        for user in (self.super_admin, self.admin, self.secretaire):
            with self.subTest(role=user.primary_role):
                response = self.client_for(user).get(
                    reverse('core:dashboard:attendance-take'))
                self.assertEqual(response.status_code, 403)

    def test_quick_attendance_button_is_visible_for_trainers(self):
        response = self.trainer_client.get(
            reverse('core:dashboard:formateur-dashboard'))
        self.assertContains(
            response, reverse('core:dashboard:attendance-take'))

    def test_quick_attendance_button_is_hidden_for_elevated_roles(self):
        response = self.client_for(self.super_admin).get(
            reverse('core:dashboard:super-admin-dashboard'))
        self.assertNotContains(
            response, reverse('core:dashboard:attendance-take'))

    def test_quick_attendance_button_is_visible_for_direction(self):
        response = self.client_for(self.direction).get(
            reverse('core:dashboard:direction-dashboard'))
        self.assertContains(
            response, reverse('core:dashboard:attendance-take'))

    def test_attendance_history_filters_without_session_record(self):
        Attendance.objects.create(
            enrollment=self.enrollment, date=self.today,
            status=Attendance.Status.ABSENT,
            note='Maladie', recorded_by=self.formateur,
        )
        response = self.manager_client.get(
            reverse('core:dashboard:attendance-history'),
            {'status': Attendance.Status.ABSENT, 'q': 'Utilisateur'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['totals']['total'], 1)
        self.assertEqual(response.context['totals']['absents'], 1)
        self.assertContains(
            response, reverse('core:dashboard:attendance-take'))

    def test_student_attendance_lists_only_his_records(self):
        Attendance.objects.create(
            enrollment=self.enrollment, date=self.today,
            status=Attendance.Status.PRESENT, recorded_by=self.formateur,
        )
        other_student = self.make_user(
            RoleKey.ETUDIANT, 'etudiant5@test.local')
        other_enrollment = Enrollment.objects.create(
            student=other_student, session=self.session,
            status=Enrollment.Status.ACTIVE, net_amount=50000,
        )
        Attendance.objects.create(
            enrollment=other_enrollment, date=self.today,
            status=Attendance.Status.ABSENT, recorded_by=self.formateur,
        )
        response = self.client_for(self.etudiant).get(
            reverse('core:dashboard:student-attendance'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [a.enrollment_id for a in response.context['page'].object_list],
            [self.enrollment.pk],
        )
        self.assertEqual(response.context['totals']['total'], 1)


class TextbookTests(PedagogyTestBase):
    """Cahier de texte : accès depuis la sidebar, saisie et impression."""

    def make_record(self, *, session=None, session_date=None, start=None,
                    **overrides):
        defaults = {
            'session': session or self.session,
            'date': session_date or self.today,
            'planned_start': start or dt_time(8, 0),
            'planned_end': dt_time(10, 0),
            'content_covered': 'Les balises HTML',
            'attendee_count': 12,
            'status': SessionRecord.Status.COMPLETED,
            'recorded_by': self.formateur,
        }
        defaults.update(overrides)
        return SessionRecord.objects.create(**defaults)

    def test_textbook_link_is_visible_in_the_sidebar(self):
        for user, dashboard in (
            (self.formateur, 'formateur-dashboard'),
            (self.peda, 'resp-peda-dashboard'),
            (self.direction, 'direction-dashboard'),
            (self.admin, 'admin-dashboard'),
            (self.assistant, 'comptabilite-dashboard'),
        ):
            with self.subTest(role=user.primary_role):
                response = self.client_for(user).get(
                    reverse(f'core:dashboard:{dashboard}'))
                self.assertContains(response, reverse('core:dashboard:textbook'))

    def test_trainer_opens_the_textbook_of_his_group(self):
        response = self.trainer_client.get(
            reverse('core:dashboard:textbook-session', args=[self.session.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Cahier de texte')
        self.assertContains(response, self.loaded_group_name)

    def test_trainer_adds_a_textbook_entry(self):
        response = self.trainer_client.post(
            reverse('core:dashboard:textbook-create', args=[self.session.id]),
            {
                'date': self.local_date(),
                'planned_start': '08:00',
                'planned_end': '10:00',
                'content_covered': 'Les balises HTML',
                'attendee_count': 12,
                'notes': 'Bonne séance.',
                'status': SessionRecord.Status.COMPLETED,
            },
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:textbook-session', args=[self.session.id]),
            fetch_redirect_response=False,
        )
        record = SessionRecord.objects.get(session=self.session)
        self.assertEqual(record.content_covered, 'Les balises HTML')
        self.assertEqual(record.topic, 'Les balises HTML')
        self.assertEqual(record.attendee_count, 12)
        self.assertEqual(record.recorded_by, self.formateur)
        self.assert_audited('SESSION_CREATE', record.pk)

    def test_trainer_edits_a_textbook_entry(self):
        record = self.make_record()
        edit_url = reverse('core:dashboard:textbook-edit', args=[record.id])
        form_response = self.trainer_client.get(edit_url)
        self.assertEqual(form_response.status_code, 200)
        self.assertContains(form_response, 'Modifier la séance')
        response = self.trainer_client.post(
            edit_url,
            {
                'date': self.local_date(),
                'planned_start': '08:00',
                'planned_end': '11:00',
                'content_covered': 'Les formulaires HTML',
                'attendee_count': 10,
                'notes': 'Séance allongée.',
                'status': SessionRecord.Status.COMPLETED,
            },
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:textbook-session', args=[self.session.id]),
            fetch_redirect_response=False,
        )
        record.refresh_from_db()
        self.assertEqual(record.content_covered, 'Les formulaires HTML')
        self.assertEqual(record.planned_end, dt_time(11, 0))
        self.assertEqual(record.attendee_count, 10)
        self.assert_audited('SESSION_UPDATE', record.pk)

    def test_textbook_refuses_a_duplicate_line(self):
        self.make_record()
        response = self.trainer_client.post(
            reverse('core:dashboard:textbook-create', args=[self.session.id]),
            {
                'date': self.local_date(),
                'planned_start': '08:00',
                'planned_end': '10:00',
                'content_covered': 'Doublon',
                'attendee_count': 12,
                'status': SessionRecord.Status.COMPLETED,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            SessionRecord.objects.filter(session=self.session).count(), 1)

    def test_other_trainer_cannot_open_or_fill_the_textbook(self):
        other = self.make_user(RoleKey.FORMATEUR, 'formateur-textbook@test.local')
        foreign_group = CourseSession.objects.create(
            course=self.course,
            name='Groupe étranger',
            starts_at=self.today,
            ends_at=self.today + timedelta(days=30),
            status=CourseSession.Status.ACTIVE,
        )
        foreign_group.formateurs.add(other)
        client = self.client_for(other)
        session_url = reverse(
            'core:dashboard:textbook-session', args=[foreign_group.id])
        self.assertEqual(
            self.trainer_client.get(session_url).status_code, 403)
        response = self.trainer_client.post(
            reverse('core:dashboard:textbook-create',
                    args=[foreign_group.id]),
            {
                'date': self.local_date(),
                'planned_start': '08:00',
                'planned_end': '10:00',
                'content_covered': 'Intrusion',
                'status': SessionRecord.Status.COMPLETED,
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SessionRecord.objects.exists())
        self.assertEqual(client.get(session_url).status_code, 200)

    def test_textbook_is_read_only_for_transversal_and_assistant_roles(self):
        for user in (self.super_admin, self.admin, self.assistant):
            with self.subTest(role=user.primary_role):
                client = self.client_for(user)
                self.assertEqual(
                    client.get(reverse('core:dashboard:textbook')).status_code,
                    200,
                )
                response = client.post(
                    reverse('core:dashboard:textbook-create',
                            args=[self.session.id]),
                    {
                        'date': self.local_date(),
                        'planned_start': '08:00',
                        'planned_end': '10:00',
                        'content_covered': 'Écriture interdite',
                        'status': SessionRecord.Status.COMPLETED,
                    },
                )
                self.assertEqual(response.status_code, 403)
        self.assertFalse(SessionRecord.objects.exists())

    def test_textbook_index_only_lists_my_groups(self):
        other_course = Course.objects.create(
            title='Anglais',
            domain='Langues',
            duration_months=3,
            fee_amount=80000,
        )
        other_group = CourseSession.objects.create(
            course=other_course,
            name='Anglais du soir',
            starts_at=self.today,
            ends_at=self.today + timedelta(days=30),
            status=CourseSession.Status.ACTIVE,
        )
        other_group.formateurs.add(
            self.make_user(RoleKey.FORMATEUR, 'formateur-anglais@test.local'))
        response = self.trainer_client.get(reverse('core:dashboard:textbook'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.loaded_group_name)
        self.assertNotContains(response, 'Anglais du soir')

    def test_trainer_prints_the_textbook(self):
        self.make_record()
        response = self.trainer_client.get(
            reverse('core:dashboard:textbook-print', args=[self.session.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Cahier de texte')
        self.assertContains(response, '2 h 00')

    @property
    def loaded_group_name(self):
        self.session.refresh_from_db()
        return self.session.display_name


class ResourceTests(PedagogyTestBase):
    def test_published_resource_sets_publication_date(self):
        response = self.manager_client.post(
            reverse('core:dashboard:resource-create'),
            {
                'title': 'Introduction HTML',
                'description': 'Support du premier cours',
                'course': self.course.pk,
                'module': self.module.pk,
                'lesson': self.lesson.pk,
                'session': '',
                'kind': Resource.Kind.COURSE,
                'html_content': '<h1>Bonjour</h1>',
                'due_date': '',
                'status': Resource.Status.PUBLISHED,
            },
        )
        self.assertRedirects(
            response, reverse('core:dashboard:resources'),
            fetch_redirect_response=False,
        )
        resource = Resource.objects.get(title='Introduction HTML')
        self.assertEqual(resource.author, self.peda)
        self.assertIsNotNone(resource.published_at)
        self.assert_audited('RESOURCE_CREATE', resource.pk)

    def test_resource_requires_file_or_html(self):
        response = self.manager_client.post(
            reverse('core:dashboard:resource-create'),
            {
                'title': 'Ressource vide',
                'description': '',
                'course': self.course.pk,
                'module': '',
                'lesson': '',
                'session': '',
                'kind': Resource.Kind.COURSE,
                'html_content': '',
                'due_date': '',
                'status': Resource.Status.DRAFT,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Resource.objects.filter(title='Ressource vide').exists())

    def test_student_sees_only_published_resources_of_his_course(self):
        published = self.make_resource(title='Publié')
        self.make_resource(title='Brouillon', status=Resource.Status.DRAFT)
        other_course = Course.objects.create(
            title='Anglais', domain='Langues', fee_amount=50000,
        )
        self.make_resource(title='Autre cours', course=other_course)

        student_client = self.client_for(self.etudiant)
        response = student_client.get(reverse('core:dashboard:student-resources'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [r.pk for r in response.context['page'].object_list],
            [published.pk],
        )

    def test_student_parti_garde_les_anciennes_ressources_pas_les_nouvelles(self):
        date_depart = self.today - timedelta(days=1)
        self.enrollment.status = Enrollment.Status.COMPLETED
        self.enrollment.ended_at = date_depart
        self.enrollment.save(update_fields=['status', 'ended_at'])
        ancienne = self.make_resource(
            title='Publié avant le départ',
            session=self.session,
            published_at=timezone.now() - timedelta(days=2),
        )
        nouvelle = self.make_resource(
            title='Publié après le départ',
            session=self.session,
            published_at=timezone.now(),
        )

        client = self.client_for(self.etudiant)
        page = client.get(reverse('core:dashboard:student-resources'))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            [resource.pk for resource in page.context['page'].object_list],
            [ancienne.pk],
        )
        self.assertEqual(
            client.get(reverse(
                'core:dashboard:resource-view', args=[ancienne.pk]
            )).status_code,
            200,
        )
        self.assertEqual(
            client.get(reverse(
                'core:dashboard:resource-view', args=[nouvelle.pk]
            )).status_code,
            404,
        )

    def test_student_can_download_published_resource(self):
        resource = self.make_resource(
            title='Support PDF',
            file=SimpleUploadedFile('support.pdf', b'%PDF-1.4 contenu'),
        )
        student_client = self.client_for(self.etudiant)
        response = student_client.get(
            reverse('core:dashboard:resource-download', args=[resource.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            b''.join(response.streaming_content), b'%PDF-1.4 contenu')
        self.assert_audited('FILE_ACCESS', resource.pk)

    def test_student_cannot_download_draft_resource(self):
        resource = self.make_resource(
            title='Brouillon privé',
            status=Resource.Status.DRAFT,
            file=SimpleUploadedFile('brouillon.pdf', b'secret'),
        )
        student_client = self.client_for(self.etudiant)
        response = student_client.get(
            reverse('core:dashboard:resource-download', args=[resource.pk]))
        self.assertEqual(response.status_code, 404)

    def test_student_cannot_view_draft_resource(self):
        resource = self.make_resource(
            title='Brouillon HTML', status=Resource.Status.DRAFT)
        student_client = self.client_for(self.etudiant)
        response = student_client.get(
            reverse('core:dashboard:resource-view', args=[resource.pk]))
        self.assertEqual(response.status_code, 404)
        published = self.make_resource(title='Publié HTML')
        response = student_client.get(
            reverse('core:dashboard:resource-view', args=[published.pk]))
        self.assertEqual(response.status_code, 200)

    def test_trainer_only_sees_his_own_or_session_resources(self):
        own = self.make_resource(title='Mon support', author=self.formateur)
        self.make_resource(title='Support du responsable', author=self.peda)
        response = self.trainer_client.get(reverse('core:dashboard:resources'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [r.pk for r in response.context['page'].object_list], [own.pk]
        )

    def test_other_trainer_cannot_edit_resource(self):
        resource = self.make_resource(title='Protégé', author=self.formateur)
        other = self.make_user(RoleKey.FORMATEUR, 'formateur3@test.local')
        other_client = self.client_for(other)
        response = other_client.get(
            reverse('core:dashboard:resource-edit', args=[resource.pk]))
        self.assertEqual(response.status_code, 403)

class StudentDashboardTests(PedagogyTestBase):
    def test_dashboard_affiche_le_reste_par_mensualite(self):
        Payment.objects.create(
            enrollment=self.enrollment,
            amount=10000,
            method=Payment.Method.CASH,
            motif=Payment.Motif.MONTHLY,
            period_year=self.today.year,
            period_month=self.today.month,
            status=Payment.Status.COMPLETED,
            recorded_by=self.assistant,
        )

        response = self.client_for(self.etudiant).get(
            reverse('core:dashboard:etudiant-dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_due'], self.enrollment.total_due)
        ligne = next(
            ligne for ligne in response.context['monthly_situation']
            if ligne['year'] == self.today.year
            and ligne['month'] == dict(MOIS)[self.today.month]
        )
        self.assertEqual(ligne['due'], 30000)
        self.assertEqual(ligne['paid'], 10000)
        self.assertEqual(ligne['remaining'], 20000)

    def test_dashboard_non_actif_sans_reste(self):
        self.enrollment.status = Enrollment.Status.SUSPENDED
        self.enrollment.save(update_fields=['status'])

        response = self.client_for(self.etudiant).get(
            reverse('core:dashboard:etudiant-dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['monthly_situation'], [])
        self.assertEqual(response.context['balance'], 0)

    def test_dashboard_mois_avant_anniversaire_sans_reste(self):
        # Inscrit un jour situe dans le futur par rapport a aujourd'hui : le
        # mois courant n'est pas encore exigible (l'anniversaire n'est pas arrive).
        jour_inscription = min(self.today.day + 1, 28)
        self.enrollment.start_date = self.today.replace(day=jour_inscription)
        self.enrollment.save(update_fields=['start_date'])

        response = self.client_for(self.etudiant).get(
            reverse('core:dashboard:etudiant-dashboard'))

        self.assertEqual(response.status_code, 200)
        lignes_courantes = [
            ligne for ligne in response.context['monthly_situation']
            if ligne['year'] == self.today.year
            and ligne['month'] == dict(MOIS)[self.today.month]
        ]
        self.assertEqual(lignes_courantes, [])
        # Le mois courant est exclu ; les mois futurs demeurent exigibles.


class CourseSessionGroupTests(PedagogyTestBase):
    """Écran Groupes : création, édition et périmètre de lecture."""

    def group_payload(self, **overrides):
        payload = {
            'name': 'Groupe Web du matin',
            'course': self.course.id,
            'starts_at': self.local_date(1),
            'ends_at': self.local_date(30),
            'schedule': 'Lun-Ven 13h-15h',
            'capacity': 25,
            'status': CourseSession.Status.PLANNED,
            'formateurs': [self.formateur.id],
        }
        payload.update(overrides)
        return payload

    def test_duree_de_la_formation_modifiable_depuis_le_groupe(self):
        self.assertEqual(self.course.duration_months, 3)
        url = reverse(
            'core:dashboard:course-session-edit', args=[self.session.id])
        client = self.client_for(self.direction)
        self.assertContains(client.get(url), 'Durée de la formation (mois)')

        response = client.post(url, self.group_payload(duration_months=8))
        self.assertRedirects(
            response, reverse('core:dashboard:course-sessions'),
            fetch_redirect_response=False,
        )
        self.course.refresh_from_db()
        self.assertEqual(self.course.duration_months, 8)
        self.assert_audited('COURSE_EDIT', self.course.pk)
        self.assertContains(client.get(url), 'value="8"')

    def test_changer_de_formation_sans_toucher_a_la_duree_conserve_celle_ci(self):
        autre = Course.objects.create(
            title='Bureautique avancée', domain='Informatique',
            description='Autre formation', duration_months=6,
            fee_amount=120000,
        )
        url = reverse(
            'core:dashboard:course-session-edit', args=[self.session.id])
        # La durée envoyée reste celle de la formation d'origine : on ne
        # doit pas écraser la durée de la nouvelle formation.
        self.client_for(self.direction).post(
            url, self.group_payload(course=autre.id,
                                    duration_months=self.course.duration_months))
        autre.refresh_from_db()
        self.assertEqual(autre.duration_months, 6)

    def test_creation_de_groupe_peut_fixer_la_duree_de_la_formation(self):
        response = self.client_for(self.direction).post(
            reverse('core:dashboard:course-session-create'),
            self.group_payload(name='Groupe durée 12', duration_months=12),
        )
        self.assertRedirects(
            response, reverse('core:dashboard:course-sessions'),
            fetch_redirect_response=False,
        )
        self.course.refresh_from_db()
        self.assertEqual(self.course.duration_months, 12)

    def test_assistant_peut_renseigner_le_montant_mensuel_du_groupe(self):
        from core.models import Enrollment
        dossier, _ = Enrollment.objects.get_or_create(
            student=self.etudiant, session=self.session,
            defaults={'status': Enrollment.Status.ACTIVE,
                      'start_date': self.today},
        )
        response = self.client_for(self.secretaire).post(
            reverse('core:dashboard:course-session-tarif',
                    args=[self.session.id]),
            {'monthly_fee_amount': '20000'},
        )
        self.assertEqual(response.status_code, 302)
        self.session.refresh_from_db()
        dossier.refresh_from_db()
        self.assertEqual(self.session.monthly_fee_amount, 20000)
        self.assertEqual(dossier.monthly_tariff_amount, 20000)
        self.assertEqual(dossier.net_amount, 20000 * self.course.duration_months)

    def test_resp_peda_and_direction_can_create_group(self):
        for user in (self.peda, self.direction):
            with self.subTest(role=user.primary_role):
                client = self.client_for(user)
                before = CourseSession.objects.count()
                response = client.post(
                    reverse('core:dashboard:course-session-create'),
                    self.group_payload(schedule='Mar-Jeu 09h-11h'),
                )
                self.assertRedirects(
                    response,
                    reverse('core:dashboard:course-sessions'),
                    fetch_redirect_response=False,
                )
                self.assertEqual(CourseSession.objects.count(), before + 1)
                group = CourseSession.objects.get(schedule='Mar-Jeu 09h-11h')
                self.assertEqual(group.capacity, 25)
                self.assertIn(self.formateur, group.formateurs.all())
                self.assert_audited('COURSE_SESSION_CREATE', group.pk)
                group.delete()

    def test_formateur_cannot_create_group(self):
        response = self.trainer_client.get(
            reverse('core:dashboard:course-session-create'))
        self.assertEqual(response.status_code, 403)

    def test_admin_roles_can_create_group(self):
        for user in (self.super_admin, self.admin):
            with self.subTest(role=user.primary_role):
                client = self.client_for(user)
                response = client.post(
                    reverse('core:dashboard:course-session-create'),
                    self.group_payload(name=f"Groupe {user.primary_role}"),
                )
                self.assertRedirects(
                    response,
                    reverse('core:dashboard:course-sessions'),
                    fetch_redirect_response=False,
                )
                group = CourseSession.objects.get(
                    name=f"Groupe {user.primary_role}")
                self.assertIn(self.formateur, group.formateurs.all())

    def test_assistant_admin_can_create_group(self):
        """L'assistant administratif gère les groupes de formation."""
        client = self.client_for(self.assistant)
        before = CourseSession.objects.count()
        response = client.post(
            reverse('core:dashboard:course-session-create'),
            self.group_payload(name='Groupe Anglais A1'),
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:course-sessions'),
            fetch_redirect_response=False,
        )
        self.assertEqual(CourseSession.objects.count(), before + 1)
        group = CourseSession.objects.get(name='Groupe Anglais A1')
        self.assertIn(self.formateur, group.formateurs.all())
        self.assert_audited('COURSE_SESSION_CREATE', group.pk)

    def test_assistant_admin_can_edit_group(self):
        url = reverse(
            'core:dashboard:course-session-edit', args=[self.session.id])
        response = self.client_for(self.assistant).post(url, self.group_payload(
            capacity=12,
            status=CourseSession.Status.ACTIVE,
            formateurs=[self.formateur.id],
        ))
        self.assertRedirects(
            response,
            reverse('core:dashboard:course-sessions'),
            fetch_redirect_response=False,
        )
        self.session.refresh_from_db()
        self.assertEqual(self.session.capacity, 12)
        self.assertEqual(
            self.session.status, CourseSession.Status.ACTIVE)
        self.assert_audited('COURSE_SESSION_EDIT', self.session.pk)

    def test_assistant_admin_opens_groups_screens(self):
        """La liste et la fiche du groupe sont ouvertes avec le bouton CRUD."""
        client = self.client_for(self.assistant)
        liste = client.get(reverse('core:dashboard:course-sessions'))
        self.assertEqual(liste.status_code, 200)
        self.assertTrue(liste.context['can_manage'])
        self.assertContains(liste, reverse('core:dashboard:course-session-create'))
        fiche = client.get(
            reverse('core:dashboard:course-session-detail', args=[self.session.id]))
        self.assertEqual(fiche.status_code, 200)
        self.assertTrue(fiche.context['can_manage'])
        self.assertContains(fiche, reverse(
            'core:dashboard:course-session-edit', args=[self.session.id]))

    def test_end_before_start_is_rejected(self):
        before = CourseSession.objects.count()
        response = self.manager_client.post(
            reverse('core:dashboard:course-session-create'),
            self.group_payload(
                starts_at=self.local_date(30), ends_at=self.local_date(1)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(CourseSession.objects.count(), before)
        self.assertContains(response, "date de fin doit suivre")

    def test_authorized_roles_can_list_groups(self):
        for user in (
            self.super_admin, self.admin, self.peda, self.direction,
            self.formateur, self.secretaire,
        ):
            with self.subTest(role=user.primary_role):
                client = self.client_for(user)
                self.assertEqual(
                    client.get(
                        reverse('core:dashboard:course-sessions')
                    ).status_code,
                    200,
                )

    def test_student_cannot_list_groups(self):
        self.assertEqual(
            self.client_for(self.etudiant).get(
                reverse('core:dashboard:course-sessions')).status_code,
            403,
        )

    def test_formateur_sees_only_own_groups(self):
        other = CourseSession.objects.create(
            course=self.course,
            starts_at=self.today + timedelta(days=5),
            ends_at=self.today + timedelta(days=40),
            schedule='Sam 08h-12h',
            capacity=10,
            status=CourseSession.Status.PLANNED,
        )
        response = self.trainer_client.get(
            reverse('core:dashboard:course-sessions'))
        listed = [s.id for s in response.context['page']]
        self.assertIn(self.session.id, listed)
        self.assertNotIn(other.id, listed)

    def test_trainer_opens_his_group_detail(self):
        response = self.trainer_client.get(
            reverse('core:dashboard:course-session-detail',
                    args=[self.session.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.session.display_name)
        self.assertContains(response, self.etudiant.display_label)
        self.assertContains(
            response,
            reverse('core:dashboard:group-attendance', args=[self.session.id]),
        )
        self.assertContains(
            response,
            reverse('core:dashboard:group-conversation', args=[self.session.id]),
        )

    def test_other_trainer_cannot_open_group_detail(self):
        other = self.make_user(RoleKey.FORMATEUR, 'formateur7@test.local')
        response = self.client_for(other).get(
            reverse('core:dashboard:course-session-detail',
                    args=[self.session.id]))
        self.assertEqual(response.status_code, 403)

    def test_student_groups_page_lists_groups_and_chat(self):
        response = self.client_for(self.etudiant).get(
            reverse('core:dashboard:student-groups'))
        self.assertEqual(response.status_code, 200)
        conversation = Conversation.objects.get(group=self.session)
        self.assertContains(response, self.session.display_name)
        self.assertContains(
            response,
            reverse('core:dashboard:messagerie-detail',
                    args=[conversation.id]),
        )

    def test_resp_peda_can_edit_group(self):
        url = reverse(
            'core:dashboard:course-session-edit', args=[self.session.id])
        response = self.manager_client.post(url, self.group_payload(
            schedule='Lun-Ven 08h-10h',
            capacity=42,
            status=CourseSession.Status.ACTIVE,
            formateurs=[self.formateur.id],
        ))
        self.assertRedirects(
            response,
            reverse('core:dashboard:course-sessions'),
            fetch_redirect_response=False,
        )
        self.session.refresh_from_db()
        self.assertEqual(self.session.capacity, 42)
        self.assertEqual(self.session.status, CourseSession.Status.ACTIVE)
        self.assert_audited('COURSE_SESSION_EDIT', self.session.pk)

    def test_resp_peda_dashboard_exposes_course_and_group_actions(self):
        response = self.manager_client.get(
            reverse('core:dashboard:resp-peda-dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, reverse('core:dashboard:course-create'))
        self.assertContains(
            response,
            reverse('core:dashboard:course-edit', args=[self.course.pk]),
        )
        self.assertContains(
            response,
            f'{reverse("core:dashboard:course-session-create")}?course={self.course.pk}',
        )
        self.assertContains(
            response,
            reverse('core:dashboard:course-session-edit', args=[self.session.pk]),
        )
        self.assertContains(
            response,
            reverse('core:dashboard:course-session-archive', args=[self.session.pk]),
        )

    def test_group_create_preselects_the_formation(self):
        response = self.manager_client.get(
            reverse('core:dashboard:course-session-create'),
            {'course': self.course.pk},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            str(response.context['form']['course'].value()),
            str(self.course.pk),
        )

    def test_resp_peda_can_archive_group_without_deleting_history(self):
        url = reverse(
            'core:dashboard:course-session-archive', args=[self.session.pk])
        response = self.manager_client.post(url)
        self.assertRedirects(
            response,
            reverse('core:dashboard:course-sessions'),
            fetch_redirect_response=False,
        )
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, CourseSession.Status.CANCELLED)
        self.assertTrue(Enrollment.objects.filter(pk=self.enrollment.pk).exists())
        self.assert_audited('COURSE_SESSION_ARCHIVE', self.session.pk)

    def test_group_archive_is_post_only_and_reserved_to_managers(self):
        url = reverse(
            'core:dashboard:course-session-archive', args=[self.session.pk])
        self.assertEqual(self.manager_client.get(url).status_code, 405)
        self.assertEqual(self.trainer_client.post(url).status_code, 403)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, CourseSession.Status.ACTIVE)

    def test_group_without_trainer_is_refused(self):
        """Un groupe qui va enseigner sans formateur ne se crée pas."""
        before = CourseSession.objects.count()
        response = self.manager_client.post(
            reverse('core:dashboard:course-session-create'),
            self.group_payload(formateurs=[]),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(CourseSession.objects.count(), before)
        self.assertContains(response, "au moins un formateur")

    def test_removing_the_last_trainer_is_refused(self):
        """Retirer le seul formateur d'un groupe en cours est le même vide."""
        url = reverse(
            'core:dashboard:course-session-edit', args=[self.session.id])
        response = self.manager_client.post(url, self.group_payload(
            status=CourseSession.Status.ACTIVE, formateurs=[],
        ))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "au moins un formateur")
        self.session.refresh_from_db()
        self.assertIn(self.formateur, self.session.formateurs.all())

    def test_completed_group_may_stay_without_trainer(self):
        """Une archive reprise des classeurs reste modifiable sans affectation."""
        url = reverse(
            'core:dashboard:course-session-edit', args=[self.session.id])
        response = self.manager_client.post(url, self.group_payload(
            status=CourseSession.Status.COMPLETED, formateurs=[],
        ))
        self.assertRedirects(
            response,
            reverse('core:dashboard:course-sessions'),
            fetch_redirect_response=False,
        )
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, CourseSession.Status.COMPLETED)
        self.assertEqual(self.session.formateurs.count(), 0)

    def test_admin_form_applies_the_same_rule(self):
        """La porte Django Admin ne crée pas ce que l'écran Groupes refuse."""
        form = FormuleGroupeAdmin(data={
            'name': 'Groupe sans formateur',
            'course': self.course.pk,
            'starts_at': self.local_date(1),
            'ends_at': self.local_date(30),
            'schedule': 'Lun-Ven 13h-15h',
            'capacity': 25,
            'status': CourseSession.Status.PLANNED,
            'formateurs': [],
        })
        self.assertFalse(form.is_valid())
        self.assertIn('formateurs', form.errors)


class ResourceFeedbackTests(PedagogyTestBase):
    """Retour de l'étudiant sur une ressource publiée."""

    def setUp(self):
        super().setUp()
        self.resource = self.make_resource()
        self.feedback_url = reverse(
            'core:dashboard:resource-feedback', args=[self.resource.pk])
        self.view_url = reverse(
            'core:dashboard:resource-view', args=[self.resource.pk])
        self.student_client = self.client_for(self.etudiant)

    def feedback_payload(self, **overrides):
        payload = {'rating': '4', 'comment': 'Très clair, merci.'}
        payload.update(overrides)
        return payload

    def test_student_can_post_feedback(self):
        response = self.student_client.post(
            self.feedback_url, self.feedback_payload())
        self.assertRedirects(
            response, self.view_url, fetch_redirect_response=False)
        feedback = ResourceFeedback.objects.get(
            resource=self.resource, student=self.etudiant)
        self.assertEqual(feedback.rating, 4)
        self.assertEqual(feedback.comment, 'Très clair, merci.')
        self.assert_audited('RESOURCE_FEEDBACK', self.resource.pk)

    def test_student_updates_own_feedback_instead_of_duplicating(self):
        self.student_client.post(self.feedback_url, self.feedback_payload())
        self.student_client.post(self.feedback_url, self.feedback_payload(
            rating='5', comment='Finalement excellent.'))
        rows = ResourceFeedback.objects.filter(
            resource=self.resource, student=self.etudiant)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.get().rating, 5)
        self.assertEqual(rows.get().comment, 'Finalement excellent.')

    def test_feedback_requires_rating_or_comment(self):
        response = self.student_client.post(
            self.feedback_url, {'rating': '', 'comment': ''})
        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response, "Donnez une note", status_code=400)
        self.assertFalse(ResourceFeedback.objects.exists())

    def test_trainer_sees_student_feedback(self):
        self.student_client.post(self.feedback_url, self.feedback_payload())
        response = self.trainer_client.get(self.view_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Très clair, merci.')
        self.assertContains(response, '4 / 5')

    def test_admin_and_super_admin_see_feedback_readonly(self):
        self.student_client.post(self.feedback_url, self.feedback_payload())
        for user in (self.admin, self.super_admin):
            with self.subTest(role=user.primary_role):
                client = self.client_for(user)
                response = client.get(self.view_url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'Très clair, merci.')
                self.assertEqual(
                    client.post(
                        self.feedback_url, self.feedback_payload()).status_code,
                    403,
                )

    def test_trainer_cannot_post_feedback(self):
        response = self.trainer_client.post(
            self.feedback_url, self.feedback_payload())
        self.assertEqual(response.status_code, 403)
        self.assertFalse(ResourceFeedback.objects.exists())

    def test_student_cannot_feedback_on_foreign_resource(self):
        other_course = Course.objects.create(
            title='Espagnol', domain='Langues', fee_amount=50000,
        )
        foreign = self.make_resource(title='Cours espagnol', course=other_course)
        url = reverse('core:dashboard:resource-feedback', args=[foreign.pk])
        response = self.student_client.post(url, self.feedback_payload())
        self.assertEqual(response.status_code, 404)
        self.assertFalse(ResourceFeedback.objects.exists())
