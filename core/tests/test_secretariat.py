"""Tests du dashboard Secrétariat : étudiants, inscriptions et documents."""
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import (
    Contact, CourseSession, Enrollment, Payment, Prospect, RoleKey,
    StudentDocument, User,
)

from .base import BusinessTestBase


class SecretariatTestBase(BusinessTestBase):
    def setUp(self):
        self.client = self.client_for(self.secretaire)

    def student_payload(self, **overrides):
        payload = {
            'first_name': 'Nouveau',
            'last_name': 'Étudiant',
            'email': 'nouveau@test.local',
            'phone': '+242060000501',
            'address': 'Brazzaville',
            'birth_date': '2000-01-01',
            'password': 'NouveauPass123!',
            'session': self.session.pk,
            'status': Enrollment.Status.ACTIVE,
            'start_date': self.local_date(),
            'tariff_amount': '100000',
            'discount_amount': '10000',
            'payment_plan': '2 versements',
            'notes': '',
        }
        payload.update(overrides)
        return payload

    def make_second_session(self):
        return CourseSession.objects.create(
            course=self.course,
            starts_at=self.today + timedelta(days=10),
            ends_at=self.today + timedelta(days=100),
            status=CourseSession.Status.PLANNED,
        )


class StudentManagementTests(SecretariatTestBase):
    def test_student_list_renders_and_filters(self):
        response = self.client.get(reverse('core:dashboard:student-list'))
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            self.etudiant,
            list(response.context['page'].object_list),
        )

        response = self.client.get(
            reverse('core:dashboard:student-list'),
            {'q': self.etudiant.internal_code},
        )
        self.assertEqual(
            [u.pk for u in response.context['page'].object_list],
            [self.etudiant.pk],
        )

        response = self.client.get(
            reverse('core:dashboard:student-list'), {'q': 'inexistant-xyz'})
        self.assertEqual(len(response.context['page'].object_list), 0)

    def test_total_etudiants_affiche_quels_que_soient_les_filtres(self):
        url = reverse('core:dashboard:student-list')
        total = User.objects.filter(roles__key=RoleKey.ETUDIANT).distinct().count()
        for params in (
            {},
            {'q': 'inexistant-xyz'},
            {'status': 'all'},
            {'status': 'ACTIVE'},
            {'course': str(self.session.course_id)},
            {'paiement_vue': '1'},
            {'paiement': 'non_paye'},
            {'q': 'zzzz', 'status': 'ACTIVE', 'paiement': 'paye',
             'paiement_vue': '1'},
        ):
            response = self.client.get(url, params)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context['total_etudiants'], total)
            self.assertContains(response, f'{total} étudiant')
            self.assertContains(response, 'tous filtres confondus')

    def test_student_create_persists_account_and_enrollment(self):
        response = self.client.post(
            reverse('core:dashboard:student-create'),
            self.student_payload(),
        )
        student = User.objects.get(email='nouveau@test.local')
        self.assertRedirects(
            response,
            reverse('core:dashboard:student-detail', args=[student.pk]),
            fetch_redirect_response=False,
        )
        self.assertTrue(student.check_password('NouveauPass123!'))
        self.assertTrue(student.has_role(RoleKey.ETUDIANT))
        self.assertTrue(student.internal_code.startswith('UA-ETU'))
        enrollment = Enrollment.objects.get(student=student)
        self.assertEqual(enrollment.tariff_amount, 100000)
        self.assertEqual(enrollment.discount_amount, 10000)
        self.assertEqual(enrollment.net_amount, 90000)
        self.assertEqual(enrollment.registered_by, self.secretaire)
        self.assert_audited('STUDENT_CREATE', student.pk)

    def test_student_create_without_password_creates_invitation(self):
        self.client.post(
            reverse('core:dashboard:student-create'),
            self.student_payload(email='invite@test.local', password=''),
        )
        student = User.objects.get(email='invite@test.local')
        self.assertFalse(student.has_usable_password())

    def test_student_create_rejects_duplicate_email(self):
        response = self.client.post(
            reverse('core:dashboard:student-create'),
            self.student_payload(email=self.etudiant.email),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            User.objects.filter(email__iexact=self.etudiant.email).count(), 1
        )
        self.assertEqual(Enrollment.objects.count(), 1)

    def test_student_create_from_prospect_marks_it_converted(self):
        contact = Contact.objects.create(
            first_name='Prosper', last_name='Mavoungou',
            phone='+242060000777', email='prosper@test.local',
        )
        prospect = Prospect.objects.create(
            contact=contact,
            source=Prospect.Source.VISIT,
            first_contact_at=self.today,
            agent=self.assistant,
            status=Prospect.Status.INTERESTED,
        )
        url = reverse('core:dashboard:student-create') + f'?prospect={prospect.pk}'
        payload = self.student_payload(
            first_name=contact.first_name,
            last_name=contact.last_name,
            email=contact.email,
            phone=contact.phone,
        )
        response = self.client.post(url, payload)
        student = User.objects.get(email=contact.email)
        self.assertRedirects(
            response,
            reverse('core:dashboard:student-detail', args=[student.pk]),
            fetch_redirect_response=False,
        )
        prospect.refresh_from_db()
        self.assertEqual(prospect.converted_student, student)
        self.assertIsNotNone(prospect.converted_at)
        self.assertEqual(prospect.status, Prospect.Status.ENROLLED)

    def test_student_edit_persists_and_is_audited(self):
        response = self.client.post(
            reverse('core:dashboard:student-edit', args=[self.etudiant.pk]),
            {
                'first_name': 'Alicia',
                'last_name': 'Mabiala',
                'phone': '+242060000888',
                'address': 'Pointe-Noire',
                'birth_date': '1999-05-04',
            },
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]),
            fetch_redirect_response=False,
        )
        self.etudiant.refresh_from_db()
        self.assertEqual(self.etudiant.first_name, 'Alicia')
        self.assertEqual(self.etudiant.phone, '+242060000888')
        self.assert_audited('STUDENT_EDIT', self.etudiant.pk)

    def test_student_detail_offers_group_quick_add(self):
        second_session = self.make_second_session()
        response = self.client.get(
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]))
        self.assertEqual(response.status_code, 200)
        form = response.context['add_group_form']
        self.assertIsNotNone(form)
        groupes = form.fields['session'].queryset
        self.assertIn(second_session, groupes)
        self.assertNotIn(self.session, groupes)
        self.assertContains(response, "Ajouter un groupe")

    def test_quick_add_creates_active_enrollment_at_catalogue_price(self):
        second_session = self.make_second_session()
        response = self.client.post(
            reverse('core:dashboard:student-add-group',
                    args=[self.etudiant.pk]),
            {'session': second_session.pk},
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]),
            fetch_redirect_response=False,
        )
        enrollment = Enrollment.objects.get(
            student=self.etudiant, session=second_session)
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)
        self.assertEqual(enrollment.tariff_amount, self.course.fee_amount)
        self.assertEqual(enrollment.discount_amount, 0)
        self.assertEqual(enrollment.net_amount, self.course.fee_amount)
        self.assertEqual(
            enrollment.monthly_tariff_amount,
            self.course.monthly_fee_amount,
        )
        self.assertEqual(enrollment.registered_by, self.secretaire)
        self.assert_audited('ENROLLMENT_CREATE', enrollment.pk)

    def test_elevated_roles_can_quick_add_a_group(self):
        """SUPER_ADMIN et ADMIN gèrent les groupes : l'ajout leur est ouvert."""
        for user in (self.super_admin, self.admin):
            with self.subTest(role=user.primary_role):
                student = self.make_user(
                    RoleKey.ETUDIANT,
                    f'groupe-{user.primary_role.lower()}@test.local',
                )
                second_session = self.make_second_session()
                response = self.client_for(user).post(
                    reverse('core:dashboard:student-add-group',
                            args=[student.pk]),
                    {'session': second_session.pk},
                )
                self.assertRedirects(
                    response,
                    reverse('core:dashboard:student-detail',
                            args=[student.pk]),
                    fetch_redirect_response=False,
                )
                enrollment = Enrollment.objects.get(
                    student=student, session=second_session)
                self.assertEqual(enrollment.registered_by, user)
                self.assert_audited('ENROLLMENT_CREATE', enrollment.pk)

    def test_quick_add_refuses_a_group_already_followed(self):
        response = self.client.post(
            reverse('core:dashboard:student-add-group',
                    args=[self.etudiant.pk]),
            {'session': self.session.pk},
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            Enrollment.objects.filter(
                student=self.etudiant, session=self.session).count(),
            1,
        )

    def test_mise_en_pause_et_reprise_des_paiements(self):
        from core.models import PaymentPause
        self.client_assistant = self.client_for(self.secretaire)
        url_pause = reverse('core:dashboard:payment-pause',
                            args=[self.enrollment.pk])
        url_reprise = reverse('core:dashboard:payment-resume',
                              args=[self.enrollment.pk])
        avant = self.enrollment.monthly_amount_due(
            self.today.year, self.today.month)
        self.assertGreater(avant, 0)

        response = self.client_assistant.post(
            url_pause, {'reason': PaymentPause.Motif.MALADIE,
                        'note': 'Absence maladie'})
        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.assertTrue(self.enrollment.en_pause)
        self.assertEqual(self.enrollment.monthly_amount_due(
            self.today.year, self.today.month), 0)
        self.assertTrue(self.client_assistant.get(
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk])
        ).context['pause_par_dossier'][self.enrollment.pk])

        response = self.client_assistant.post(url_reprise)
        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.assertFalse(self.enrollment.en_pause)
        self.assertEqual(self.enrollment.monthly_amount_due(
            self.today.year, self.today.month), avant)

    def test_liste_etudiants_actifs_par_defaut(self):
        from core.models import AccountStatus
        self.etudiant.account_status = AccountStatus.SUSPENDED
        self.etudiant.save(update_fields=['account_status'])
        url = reverse('core:dashboard:student-list')
        defaut = self.client.get(url)
        self.assertEqual(defaut.context['status_filter'], AccountStatus.ACTIVE)
        self.assertNotIn(
            self.etudiant.pk,
            [s.pk for s in defaut.context['page'].object_list],
        )
        tous = self.client.get(f'{url}?status=all')
        self.assertIn(
            self.etudiant.pk,
            [s.pk for s in tous.context['page'].object_list],
        )

    def test_bouton_paiement_liste_actifs_et_statut_du_mois(self):
        from django.utils import timezone
        aujourd_hui = timezone.localdate()
        Payment.objects.create(
            enrollment=self.enrollment, amount=30000,
            method=Payment.Method.CASH, status=Payment.Status.COMPLETED,
            motif=Payment.Motif.MONTHLY,
            period_year=aujourd_hui.year, period_month=aujourd_hui.month,
            recorded_by=self.assistant,
        )
        url = reverse('core:dashboard:student-list')
        page = self.client.get(f'{url}?paiement_vue=1')
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context['paiement_vue'])
        self.assertContains(page, 'name="paiement_vue"')
        info = page.context['paiement_mois'].get(self.etudiant.pk)
        self.assertIsNotNone(info)
        self.assertEqual(info['statut'], 'paye')

    def test_student_list_filters_by_payment(self):
        from core.models import Payment
        url = reverse('core:dashboard:student-list')
        avant = list(self.client.get(
            url + '?paiement=non_paye').context['page'].object_list)
        self.assertIn(self.etudiant, avant)
        Payment.objects.create(
            enrollment=self.enrollment, amount=30000,
            method=Payment.Method.CASH, status=Payment.Status.COMPLETED,
            recorded_by=self.assistant,
        )
        payes = list(self.client.get(
            url + '?paiement=paye').context['page'].object_list)
        non_payes = list(self.client.get(
            url + '?paiement=non_paye').context['page'].object_list)
        self.assertIn(self.etudiant, payes)
        self.assertNotIn(self.etudiant, non_payes)

    def test_student_detail_computes_totals(self):
        Payment.objects.create(
            enrollment=self.enrollment,
            amount=30000,
            method=Payment.Method.CASH,
            recorded_by=self.assistant,
        )
        response = self.client.get(
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_due'], 90000)
        self.assertEqual(response.context['total_paid'], 30000)
        # Le solde affiché ne retient que les mois déjà exigibles : les mois
        # en cours avant le jour anniversaire et les mois à venir sont exclus.
        self.assertEqual(
            response.context['balance'],
            sum(row['remaining']
                for row in response.context['monthly_tracking']),
        )
        self.assertFalse(any(
            row['state'] == 'avenir' and row['remaining'] > 0
            for row in response.context['monthly_tracking']
        ))

    def test_solde_restant_ignore_mois_en_cours_non_entiere(self):
        # Inscription dont le jour anniversaire tombe après aujourd'hui :
        # aucun mois n'est encore exigible, donc solde 0 et aucune ligne « Impayé ».
        self.enrollment.start_date = self.today.replace(
            day=min(self.today.day + 1, 28))
        self.enrollment.save(update_fields=['start_date'])
        response = self.client.get(
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]))
        self.assertEqual(response.context['balance'], 0)
        self.assertFalse(any(
            row['state'] in ('unpaid', 'partial')
            for row in response.context['monthly_tracking']
        ))

    def test_student_detail_shows_monthly_amount_paid_and_remaining(self):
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
        response = self.client.get(
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]))
        row = next(
            line for line in response.context['monthly_tracking']
            if line['enrollment'].pk == self.enrollment.pk
            and line['number'] == self.today.month
        )
        self.assertEqual(row['expected'], 30000)
        self.assertEqual(row['paid'], 10000)
        self.assertEqual(row['remaining'], 20000)


class EnrollmentManagementTests(SecretariatTestBase):
    def test_enrollment_detail_shows_twelve_months_and_partial_payment(self):
        response = self.client.get(
            reverse('core:dashboard:enrollment-detail',
                    args=[self.enrollment.pk]),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['monthly_rows']), 12)

        payload = {
            'action': 'monthly-payment',
            'month': str(self.today.month),
            'year': str(self.today.year),
            'amount': '10000',
            'method': Payment.Method.CASH,
            'account': self.cash.pk,
            'paid_at': self.local_datetime(),
            'submission_key': 'enrollment-detail-partial-payment',
        }
        response = self.client_for(self.assistant).post(
            reverse('core:dashboard:enrollment-detail',
                    args=[self.enrollment.pk]),
            payload,
        )
        payment = Payment.objects.get(enrollment=self.enrollment)
        self.assertRedirects(
            response,
            reverse('core:dashboard:payment-receipt', args=[payment.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(payment.amount, 10000)
        self.assertEqual(payment.motif, Payment.Motif.MONTHLY)
        self.assertEqual(self.enrollment.balance_due, 80000)

    def test_enrollment_create_computes_net_amount(self):
        student = self.make_user(RoleKey.ETUDIANT, 'etudiant3@test.local')
        response = self.client.post(
            reverse('core:dashboard:enrollment-create'),
            {
                'student': student.pk,
                'session': self.session.pk,
                'status': Enrollment.Status.ACTIVE,
                'start_date': self.local_date(),
                'tariff_amount': '120000',
                'discount_amount': '20000',
                'payment_plan': '',
                'notes': '',
            },
        )
        enrollment = Enrollment.objects.get(student=student)
        self.assertRedirects(
            response,
            reverse('core:dashboard:enrollment-detail',
                    args=[enrollment.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(enrollment.net_amount, 100000)
        self.assertEqual(enrollment.registered_by, self.secretaire)
        self.assert_audited('ENROLLMENT_CREATE', enrollment.pk)

    def test_enrollment_rejects_discount_above_tariff(self):
        student = self.make_user(RoleKey.ETUDIANT, 'etudiant4@test.local')
        response = self.client.post(
            reverse('core:dashboard:enrollment-create'),
            {
                'student': student.pk,
                'session': self.session.pk,
                'status': Enrollment.Status.ACTIVE,
                'start_date': self.local_date(),
                'tariff_amount': '50000',
                'discount_amount': '60000',
                'payment_plan': '',
                'notes': '',
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Enrollment.objects.filter(student=student).exists())

    def test_enrollment_rejects_duplicate_student_session(self):
        response = self.client.post(
            reverse('core:dashboard:enrollment-create'),
            {
                'student': self.etudiant.pk,
                'session': self.session.pk,
                'status': Enrollment.Status.ACTIVE,
                'start_date': self.local_date(),
                'tariff_amount': '100000',
                'discount_amount': '0',
                'payment_plan': '',
                'notes': '',
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Enrollment.objects.filter(
                student=self.etudiant, session=self.session).count(),
            1,
        )

    def test_enrollment_edit_updates_status_and_amount(self):
        response = self.client.post(
            reverse('core:dashboard:enrollment-edit',
                    args=[self.enrollment.pk]),
            {
                'student': self.etudiant.pk,
                'session': self.session.pk,
                'status': Enrollment.Status.COMPLETED,
                'start_date': self.local_date(),
                'tariff_amount': '120000',
                'discount_amount': '20000',
                'payment_plan': 'Soldé',
                'notes': 'Dossier clos',
            },
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:enrollment-detail',
                    args=[self.enrollment.pk]),
            fetch_redirect_response=False,
        )
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, Enrollment.Status.COMPLETED)
        self.assertEqual(self.enrollment.net_amount, 100000)
        self.assertEqual(self.enrollment.notes, 'Dossier clos')
        self.assert_audited('ENROLLMENT_EDIT', self.enrollment.pk)

    def test_enrollment_detail_lists_payments(self):
        payment = Payment.objects.create(
            enrollment=self.enrollment, amount=25000,
            method=Payment.Method.CASH, recorded_by=self.assistant,
        )
        response = self.client.get(
            reverse('core:dashboard:enrollment-detail',
                    args=[self.enrollment.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertIn(payment, list(response.context['payments']))


class StudentDocumentTests(SecretariatTestBase):
    def test_document_upload_persists_metadata(self):
        upload = SimpleUploadedFile(
            'piece-identite.pdf', b'%PDF-1.4 contenu de test',
            content_type='application/pdf',
        )
        response = self.client.post(
            reverse('core:dashboard:student-document-upload',
                    args=[self.etudiant.pk]),
            {
                'doc_type': StudentDocument.DocType.IDENTITY,
                'file': upload,
                'enrollment': self.enrollment.pk,
            },
        )
        self.assertRedirects(
            response,
            reverse('core:dashboard:student-detail', args=[self.etudiant.pk]),
            fetch_redirect_response=False,
        )
        document = StudentDocument.objects.get(student=self.etudiant)
        self.assertEqual(document.original_name, 'piece-identite.pdf')
        self.assertEqual(document.doc_type, StudentDocument.DocType.IDENTITY)
        self.assertEqual(document.enrollment, self.enrollment)
        self.assertEqual(document.size_bytes, upload.size)
        self.assertEqual(document.uploaded_by, self.secretaire)
        self.assertTrue(document.file.storage.exists(document.file.name))
        self.assert_audited('STUDENT_DOCUMENT_UPLOAD', document.pk)

    def test_document_is_downloadable_by_owner_and_staff(self):
        document = StudentDocument.objects.create(
            student=self.etudiant,
            doc_type=StudentDocument.DocType.IDENTITY,
            file=SimpleUploadedFile('piece.pdf', b'contenu'),
            original_name='piece.pdf',
            mime_type='application/pdf',
            size_bytes=7,
            uploaded_by=self.secretaire,
        )
        url = reverse('core:dashboard:student-document-download',
                      args=[document.pk])

        owner_client = self.client_for(self.etudiant)
        response = owner_client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'contenu')

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_document_is_not_downloadable_by_another_student(self):
        document = StudentDocument.objects.create(
            student=self.etudiant,
            doc_type=StudentDocument.DocType.IDENTITY,
            file=SimpleUploadedFile('prive.pdf', b'secret'),
            original_name='prive.pdf',
            mime_type='application/pdf',
            size_bytes=6,
            uploaded_by=self.secretaire,
        )
        other = self.make_user(RoleKey.ETUDIANT, 'autre@test.local')
        client = self.client_for(other)
        response = client.get(
            reverse('core:dashboard:student-document-download',
                    args=[document.pk]))
        self.assertEqual(response.status_code, 404)
