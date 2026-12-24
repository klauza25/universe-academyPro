"""Mot de passe oublié : une demande vérifiée par l'administration.

Les adresses e-mail du centre sont internes : envoyer directement un lien au
demandeur ne prouve pas qu'il est le titulaire du compte. Le parcours s'arrête
donc d'abord chez un administrateur, qui examine la fiche du demandeur, vérifie
son identité puis autorise — ou refuse — la réinitialisation. Une autorisation
produit un lien signé (jeton Django, usage unique, trois jours) que
l'administration remet à la personne concernée.

La réponse publique est toujours la même, que l'adresse existe ou non : on ne
révèle jamais qui possède un compte.
"""
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, views as auth_views
from django.contrib.auth.forms import PasswordResetForm, SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.translation import gettext_lazy as _

from . import parametres
from .decorators import role_required
from .forms import INPUT_CLASS
from .models import (
    AccountStatus, ELEVATED_ROLES, Notification, PasswordResetRequest, User,
)
from .utils import log_audit


class MotDePasseOublieForm(PasswordResetForm):
    """L'adresse du compte et les précisions utiles à la vérification."""

    note = forms.CharField(
        label=_("Précisions pour l'administration"),
        required=False,
        widget=forms.Textarea(attrs={
            'class': INPUT_CLASS,
            'rows': 3,
            'placeholder': _(
                "Votre nom, votre code étudiant ou votre téléphone si cela peut aider à vous identifier."
            ),
        }),
        help_text=_(
            "Facultatif. Ces informations ne servent qu'à vérifier votre identité avant d'autoriser le changement."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['email'].label = _("Adresse e-mail")
        self.fields['email'].widget.attrs.update({
            'class': INPUT_CLASS,
            'autocomplete': 'email',
            'autofocus': True,
        })


class NouveauMotDePasseForm(SetPasswordForm):
    """Les deux champs du nouveau mot de passe, au même style."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for nom in ('new_password1', 'new_password2'):
            self.fields[nom].widget.attrs.update({
                'class': INPUT_CLASS,
                'autocomplete': 'new-password',
            })


def lien_de_reinitialisation(utilisateur):
    """Le lien signé remis par l'administration, jamais envoyé automatiquement."""
    return reverse('core:password-reset-confirm', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(utilisateur.pk)),
        'token': default_token_generator.make_token(utilisateur),
    })


def _adresse_ip(request):
    forwardee = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwardee:
        return forwardee.split(',')[0].strip() or None
    return request.META.get('REMOTE_ADDR') or None


def _notifier_administrateurs(demande):
    """Prévient les administrateurs actifs, sans jamais notifier le demandeur."""
    destinataires = User.objects.filter(
        roles__key__in=(*ELEVATED_ROLES, 'ASSISTANT_ADMIN'),
        account_status=AccountStatus.ACTIVE,
        is_active=True,
    ).exclude(pk=demande.user_id).distinct()
    lien = reverse(
        'core:dashboard:password-reset-detail', args=[demande.id])
    message = _(
        "%(nom)s (%(email)s, code %(code)s, demande %(ref)s) demande la réinitialisation de son mot de passe. Vérifiez son identité avant d'autoriser le changement."
    ) % {
        'nom': demande.user.display_label,
        'email': demande.email,
        'code': demande.user.internal_code or '—',
        'ref': demande.reference,
    }
    for administrateur in destinataires:
        Notification.objects.create(
            user=administrateur,
            email=administrateur.email,
            title=str(_("Demande de réinitialisation de mot de passe")),
            message=message,
            link=lien,
            notification_type=Notification.Type.PASSWORD_RESET,
        )
    return len(destinataires)


class MotDePasseOublieView(auth_views.PasswordResetView):
    """Enregistre une demande ; l'e-mail du demandeur n'est jamais contacté."""

    template_name = 'public/password_reset_form.html'
    form_class = MotDePasseOublieForm
    success_url = reverse_lazy('core:password-reset-done')

    def form_valid(self, form):
        email = form.cleaned_data['email'].strip()
        note = form.cleaned_data.get('note', '')
        utilisateur = User.objects.filter(
            email__iexact=email, is_active=True
        ).first()

        if utilisateur is not None and utilisateur.has_usable_password():
            demande = PasswordResetRequest.objects.filter(
                user=utilisateur,
                status=PasswordResetRequest.Status.PENDING,
            ).order_by('-requested_at').first()
            creee = demande is None
            if creee:
                demande = PasswordResetRequest(
                    user=utilisateur,
                    status=PasswordResetRequest.Status.PENDING,
                )
            demande.email = email
            demande.note = note
            demande.ip_address = _adresse_ip(self.request)
            demande.user_agent = (self.request.META.get(
                'HTTP_USER_AGENT', '') or '')[:300]
            demande.save()
            if creee:
                _notifier_administrateurs(demande)
            # La référence est affichée à l'utilisateur dans tous les modes :
            # il peut la communiquer à l'administration pour retrouver sa
            # demande, sans révéler l'existence du compte à un tiers.
            self.request.session['demande_reinitialisation_ref'] = str(demande.pk)
            if settings.DEBUG:
                # Le lien de test pointe vers l'écran d'administration : il ne
                # contourne jamais l'autorisation.
                self.request.session['demande_reinitialisation_dev'] = str(
                    demande.pk)

        return redirect(self.get_success_url())


class MotDePasseOublieEnvoyeView(auth_views.PasswordResetDoneView):
    template_name = 'public/password_reset_done.html'

    def get_context_data(self, **kwargs):
        contexte = super().get_context_data(**kwargs)
        demande_id = self.request.session.pop(
            'demande_reinitialisation_dev', None)
        contexte['demande_dev'] = (
            PasswordResetRequest.objects.select_related('user').filter(
                pk=demande_id).first()
            if demande_id else None
        )
        ref_id = self.request.session.pop(
            'demande_reinitialisation_ref', None)
        demande = (
            PasswordResetRequest.objects.filter(pk=ref_id).first()
            if ref_id else None
        )
        contexte['reference_demande'] = demande.reference if demande else ''
        contexte['mode_developpement'] = settings.DEBUG
        return contexte


class MotDePasseReinitialiserView(auth_views.PasswordResetConfirmView):
    """Le changement n'est ouvert qu'après une autorisation de l'administration."""

    template_name = 'public/password_reset_confirm.html'
    form_class = NouveauMotDePasseForm
    success_url = reverse_lazy('core:password-reset-complete')

    def dispatch(self, request, *args, **kwargs):
        self.demande = None
        uidb64 = kwargs.get('uidb64')
        token = kwargs.get('token')
        utilisateur = self.get_user(uidb64) if uidb64 else None
        if utilisateur is not None:
            jeton_valide = (
                token == 'set-password'
                or default_token_generator.check_token(utilisateur, token)
            )
            if jeton_valide:
                self.user = utilisateur
                self.demande = PasswordResetRequest.objects.filter(
                    user=utilisateur,
                    status=PasswordResetRequest.Status.APPROVED,
                    used_at__isnull=True,
                    expires_at__gt=timezone.now(),
                ).order_by('-reviewed_at').first()
                if self.demande is None:
                    # Le jeton est valide, mais aucune autorisation active
                    # n'existe : l'écran explique qu'il faut passer par l'admin.
                    self.validlink = False
                    return self.render_to_response(self.get_context_data(
                        validlink=False, motif='non_autorisee'))
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        reponse = super().form_valid(form)
        if self.demande is not None:
            maintenant = timezone.now()
            with transaction.atomic():
                self.demande.status = PasswordResetRequest.Status.USED
                self.demande.used_at = maintenant
                self.demande.save(update_fields=['status', 'used_at'])
                # Les demandes encore en attente pour ce compte n'ont plus
                # d'objet : le mot de passe vient d'être choisi.
                PasswordResetRequest.objects.filter(
                    user=self.demande.user,
                    status=PasswordResetRequest.Status.PENDING,
                ).update(
                    status=PasswordResetRequest.Status.REJECTED,
                    reviewed_at=maintenant,
                    decision_note=str(_(
                        "Mot de passe déjà choisi avec une autorisation précédente."
                    )),
                )
            log_audit(
                self.request, 'PASSWORD_RESET_COMPLETE', 'User',
                str(self.demande.user_id),
            )
        return reponse


class MotDePasseReinitialiseView(auth_views.PasswordResetCompleteView):
    template_name = 'public/password_reset_complete.html'


# -- Administration : examen des demandes -----------------------------------

@role_required('SUPER_ADMIN', 'ADMIN', 'ASSISTANT_ADMIN')
def password_reset_request_list(request):
    statut = request.GET.get('statut', PasswordResetRequest.Status.PENDING)
    statuts_valides = {valeur for valeur, _label in
                       PasswordResetRequest.Status.choices}
    if statut != 'all' and statut not in statuts_valides:
        statut = PasswordResetRequest.Status.PENDING

    demandes = PasswordResetRequest.objects.select_related(
        'user', 'reviewed_by'
    ).prefetch_related('user__roles')
    if statut != 'all':
        demandes = demandes.filter(status=statut)
    demandes = demandes.order_by(
        'requested_at' if statut == PasswordResetRequest.Status.PENDING
        else '-requested_at'
    )

    compteurs = {
        valeur: PasswordResetRequest.objects.filter(status=valeur).count()
        for valeur in statuts_valides
    }
    # Une demande personnelle ne peut pas être instruite par son auteur : le
    # compteur « à vérifier » ne retient donc que celles qu'il peut traiter.
    a_verifier = PasswordResetRequest.objects.filter(
        status=PasswordResetRequest.Status.PENDING,
    ).exclude(user=request.user).count()
    return render(request, 'dashboard/admin/password_reset_requests.html', {
        'demandes': demandes,
        'status_filter': statut,
        'status_choices': PasswordResetRequest.Status.choices,
        'compteurs': compteurs,
        'pending_count': a_verifier,
    })


@role_required('SUPER_ADMIN', 'ADMIN', 'ASSISTANT_ADMIN')
def password_reset_request_detail(request, request_id):
    demande = get_object_or_404(
        PasswordResetRequest.objects.select_related(
            'user', 'reviewed_by'
        ).prefetch_related(
            'user__roles', 'user__enrollments__session__course'
        ),
        id=request_id,
    )

    if request.method == 'POST':
        decision = request.POST.get('decision')
        note = (request.POST.get('note') or '').strip()
        maintenant = timezone.now()

        if demande.status == PasswordResetRequest.Status.USED:
            messages.error(request, _("Cette demande a déjà été utilisée."))
            return redirect(
                'core:dashboard:password-reset-detail', request_id=demande.id)

        if demande.user_id == request.user.id:
            messages.error(
                request,
                _("Vous ne pouvez pas vérifier votre propre demande : un autre administrateur doit l'examiner."),
            )
            return redirect(
                'core:dashboard:password-reset-detail', request_id=demande.id)

        if decision == 'approve':
            if demande.status not in (
                PasswordResetRequest.Status.PENDING,
                PasswordResetRequest.Status.APPROVED,
            ):
                messages.error(
                    request, _("Cette demande a déjà été traitée."))
                return redirect(
                    'core:dashboard:password-reset-detail',
                    request_id=demande.id)

            duree = int(getattr(
                settings, 'PASSWORD_RESET_TIMEOUT', 3 * 24 * 60 * 60))
            with transaction.atomic():
                # Une seule autorisation active par compte : les autres
                # demandes en attente ou déjà autorisées sont remplacées.
                PasswordResetRequest.objects.filter(
                    user=demande.user,
                    status__in=[
                        PasswordResetRequest.Status.PENDING,
                        PasswordResetRequest.Status.APPROVED,
                    ],
                ).exclude(pk=demande.pk).update(
                    status=PasswordResetRequest.Status.REJECTED,
                    reviewed_by=request.user,
                    reviewed_at=maintenant,
                    decision_note=str(_(
                        "Remplacée par une autorisation plus récente."
                    )),
                    expires_at=None,
                )
                demande.status = PasswordResetRequest.Status.APPROVED
                demande.reviewed_by = request.user
                demande.reviewed_at = maintenant
                demande.expires_at = maintenant + timedelta(seconds=duree)
                demande.used_at = None
                demande.decision_note = note
                demande.save()

            log_audit(
                request, 'PASSWORD_RESET_APPROVE', 'PasswordResetRequest',
                str(demande.id),
                after={
                    'user': str(demande.user_id),
                    'expires_at': demande.expires_at.isoformat(),
                },
            )
            messages.success(
                request,
                _("Réinitialisation autorisée. Remettez le lien au demandeur après avoir vérifié son identité."),
            )
        elif decision == 'reject':
            if demande.status not in (
                PasswordResetRequest.Status.PENDING,
                PasswordResetRequest.Status.APPROVED,
            ):
                messages.error(
                    request, _("Cette demande a déjà été traitée."))
                return redirect(
                    'core:dashboard:password-reset-detail',
                    request_id=demande.id)

            demande.status = PasswordResetRequest.Status.REJECTED
            demande.reviewed_by = request.user
            demande.reviewed_at = maintenant
            demande.decision_note = note
            demande.expires_at = None
            demande.save()

            log_audit(
                request, 'PASSWORD_RESET_REJECT', 'PasswordResetRequest',
                str(demande.id),
                after={'user': str(demande.user_id)},
            )
            messages.success(request, _("Demande de réinitialisation refusée."))
        else:
            messages.error(request, _("Décision invalide."))

        return redirect(
            'core:dashboard:password-reset-detail', request_id=demande.id)

    lien = (
        request.build_absolute_uri(lien_de_reinitialisation(demande.user))
        if demande.est_active else ''
    )
    return render(
        request, 'dashboard/admin/password_reset_request_detail.html', {
            'demande': demande,
            'lien_reset': lien,
            'est_propre_demande': demande.user_id == request.user.id,
        })


def lien_activation_compte(utilisateur, request=None):
    """Lien signé à usage unique permettant de choisir le mot de passe initial.

    Le jeton Django dépend du hash du mot de passe : il devient invalide dès
    que l'étudiant a activé son compte.
    """
    chemin = reverse('core:activation-compte', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(utilisateur.pk)),
        'token': default_token_generator.make_token(utilisateur),
    })
    return request.build_absolute_uri(chemin) if request is not None else chemin


def activation_compte(request, uidb64, token):
    """Première connexion : l'étudiant inscrit choisit son mot de passe."""
    utilisateur = None
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        utilisateur = get_user_model().objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, get_user_model().DoesNotExist):
        utilisateur = None

    valide = (
        utilisateur is not None
        and not utilisateur.has_usable_password()
        and default_token_generator.check_token(utilisateur, token)
    )
    if not valide:
        return render(request, 'public/activation_compte.html', {
            'valide': False,
        }, status=400)

    if request.method == 'POST':
        form = NouveauMotDePasseForm(utilisateur, request.POST)
        if form.is_valid():
            form.save()
            if utilisateur.account_status == AccountStatus.PENDING_APPROVAL:
                utilisateur.account_status = AccountStatus.ACTIVE
                utilisateur.save(update_fields=['account_status'])
            log_audit(
                request, 'ACCOUNT_ACTIVATED', 'User', str(utilisateur.pk),
                after={'email': utilisateur.email},
            )
            messages.success(
                request,
                _("Votre compte est activé. Vous pouvez maintenant vous connecter."),
            )
            return redirect('core:login')
    else:
        form = NouveauMotDePasseForm(utilisateur)
    return render(request, 'public/activation_compte.html', {
        'valide': True,
        'form': form,
        'utilisateur': utilisateur,
    })
