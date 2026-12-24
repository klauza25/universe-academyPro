import uuid
import os
from django.db import models, transaction
from django.db.models import Q
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.core.validators import (
    FileExtensionValidator, MaxValueValidator, MinValueValidator, RegexValidator
)
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.periodes import DEBUT_FACTURATION


class AccountStatus(models.TextChoices):
    PENDING_APPROVAL = 'PENDING_APPROVAL', _("En attente d'approbation")
    ACTIVE = 'ACTIVE', _("Actif")
    SUSPENDED = 'SUSPENDED', _("Suspendu")
    DISABLED = 'DISABLED', _("Désactivé")
    REJECTED = 'REJECTED', _("Refusé")


class RoleKey(models.TextChoices):
    SUPER_ADMIN = 'SUPER_ADMIN', _("Super Administrateur")
    ADMIN = 'ADMIN', _("Administrateur")
    DIRECTION = 'DIRECTION', _("Direction")
    ASSISTANT_ADMIN = 'ASSISTANT_ADMIN', _("Assistant administratif")
    SECRETAIRE = 'SECRETAIRE', _("Secrétaire")
    COMPTABLE = 'COMPTABLE', _("Comptable")
    RESPONSABLE_PEDAGOGIQUE = 'RESP_PEDA', _("Responsable pédagogique")
    FORMATEUR = 'FORMATEUR', _("Formateur")
    ETUDIANT = 'ETUDIANT', _("Étudiant")
    ACCUEIL = 'ACCUEIL', _("Accueil / Contrôle")


# Le directeur administratif et l'assistant administratif exercent les mêmes
# attributions : les comptes reçoivent les deux rôles par défaut, sans fusion
# des lignes de rôles (l'historique reste lisible).
DIRECTION_ADMIN_ROLES = ('ASSISTANT_ADMIN', 'DIRECTION')

# Postes fusionnés dans ASSISTANT_ADMIN. Les lignes restent en base pour que
# l'historique (audit, paiements encaissés, demandes d'accès passées) garde son
# sens ; ils ne sont plus attribuables nulle part et n'ont plus de menu.
ROLES_DISSOUS = ('COMPTABLE', 'ACCUEIL', 'SECRETAIRE')

# Membres du canal de discussion de l'équipe : tous les postes encore en
# service, étudiants et postes dissous exclus.
STAFF_CHAT_ROLES = tuple(
    cle for cle in RoleKey.values
    if cle != RoleKey.ETUDIANT and cle not in ROLES_DISSOUS
)

ROLE_DASHBOARD_ROUTES = {
    'SUPER_ADMIN': 'core:dashboard:super-admin-dashboard',
    'ADMIN': 'core:dashboard:admin-dashboard',
    'DIRECTION': 'core:dashboard:direction-dashboard',
    'ASSISTANT_ADMIN': 'core:dashboard:comptabilite-dashboard',
    'SECRETAIRE': 'core:dashboard:comptabilite-dashboard',
    'COMPTABLE': 'core:dashboard:comptabilite-dashboard',
    'RESP_PEDA': 'core:dashboard:resp-peda-dashboard',
    'FORMATEUR': 'core:dashboard:formateur-dashboard',
    'ETUDIANT': 'core:dashboard:etudiant-dashboard',
    'ACCUEIL': 'core:dashboard:accueil-dashboard',
}

PRIVILEGED_ROLES = {'SUPER_ADMIN', 'ADMIN', 'DIRECTION'}

# Rôles disposant d'un accès transversal en lecture à l'ensemble des modules.
# Les opérations les plus sensibles (création de comptes, attribution de rôles,
# validation des demandes d'accès) restent réservées au SUPER_ADMIN.
ELEVATED_ROLES = ('SUPER_ADMIN', 'ADMIN')

# Rôles qu'un demandeur peut solliciter et qu'un SUPER_ADMIN peut attribuer
# lors de l'approbation d'une demande d'accès. Les rôles d'administration
# (SUPER_ADMIN, ADMIN) et la direction restent attribués depuis l'écran
# « Utilisateurs » par un SUPER_ADMIN, jamais par un formulaire public.
REQUESTABLE_ROLES = (
    'ETUDIANT', 'FORMATEUR', 'ASSISTANT_ADMIN', 'RESP_PEDA',
)
REQUESTABLE_ROLE_CHOICES = [
    (key, RoleKey(key).label) for key in REQUESTABLE_ROLES
]

# Les droits fins que l'éditeur « Permissions » case par case. Une seule liste :
# la commande de seed la lit pour créer les lignes, l'éditeur pour les nommer.
PERMISSIONS = [
    ('users.read', _("Lire les utilisateurs")),
    ('users.create', _("Créer des utilisateurs")),
    ('users.edit', _("Modifier des utilisateurs")),
    ('roles.manage', _("Gérer les rôles")),
    ('access_requests.review', _("Examiner les demandes d'accès")),
    ('students.read', _("Lire les dossiers étudiants")),
    ('students.write', _("Modifier les dossiers étudiants")),
    ('formations.read', _("Lire les formations")),
    ('formations.write', _("Modifier les formations")),
    ('attendance.read', _("Lire les présences")),
    ('attendance.write', _("Saisir les présences")),
    ('finance.read', _("Lire les données financières")),
    ('finance.write', _("Saisir des paiements")),
    ('scholarship.read', _("Lire les candidatures bourse")),
    ('scholarship.review', _("Examiner les candidatures bourse")),
    ('access_events.read', _("Lire le journal des entrées/sorties")),
    ('access_events.write', _("Enregistrer les entrées/sorties")),
    ('audit.read', _("Lire le journal d'audit")),
    ('certificates.issue', _("Délivrer des certificats")),
]
PERMISSION_LABELS = dict(PERMISSIONS)

INTERNAL_CODE_PREFIXES = {
    'SUPER_ADMIN': 'UA-ADM',
    'ADMIN': 'UA-ADM',
    'DIRECTION': 'UA-DIR',
    'ASSISTANT_ADMIN': 'UA-ASY',
    'SECRETAIRE': 'UA-SEC',
    'RESP_PEDA': 'UA-RPD',
    'FORMATEUR': 'UA-FRM',
    'ETUDIANT': 'UA-ETU',
    # repris des postes dissous : les codes déjà distribués gardent leur racine
    'COMPTABLE': 'UA-CPT',
    'ACCUEIL': 'UA-ACC',
}


def avatar_path(instance, filename):
    ext = filename.rsplit('.', 1)[-1].lower()
    return f"avatars/{instance.id}/{uuid.uuid4().hex}.{ext}"


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError(_("L'email est obligatoire"))
        email = self.normalize_email(email)
        extra_fields.setdefault('username', email)
        user = self.model(email=email, **extra_fields)
        if password:
            user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('account_status', AccountStatus.ACTIVE)
        user = self.create_user(email, password, **extra_fields)
        role, _role_cree = Role.objects.using(self._db).get_or_create(
            key=RoleKey.SUPER_ADMIN,
            defaults={
                'label': RoleKey.SUPER_ADMIN.label,
                'is_privileged': True,
            },
        )
        UserRole.objects.using(self._db).get_or_create(user=user, role=role)
        return user


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    internal_code = models.CharField(
        max_length=20, unique=True, null=True, blank=True,
        db_index=True,
        help_text=_("Code interne ex: UA-ETU-0001")
    )
    account_status = models.CharField(
        max_length=20,
        choices=AccountStatus.choices,
        default=AccountStatus.PENDING_APPROVAL,
        db_index=True,
    )
    # Conservé pour compatibilité avec la base de production : l'ancienne
    # migration 0028 a créé une colonne NOT NULL. Le champ reste à False et
    # aucun écran n'impose plus de changement de mot de passe.
    password_must_change = models.BooleanField(
        default=False,
        verbose_name=_("Doit changer son mot de passe à la connexion"),
    )
    phone = models.CharField(max_length=20, blank=True)
    address = models.TextField(blank=True)
    birth_date = models.DateField(null=True, blank=True)
    disabled_at = models.DateTimeField(null=True, blank=True)
    display_name = models.CharField(
        max_length=150, blank=True,
        help_text=_("Nom affiché dans l'interface (facultatif)")
    )
    avatar = models.ImageField(
        upload_to=avatar_path, null=True, blank=True,
        validators=[FileExtensionValidator(['jpg', 'jpeg', 'png', 'webp'])],
        help_text=_("Photo de profil (JPG, PNG ou WebP, 2 Mo max)")
    )

    roles = models.ManyToManyField(
        'Role', through='UserRole', through_fields=('user', 'role'),
        related_name='users', blank=True
    )

    objects = UserManager()

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['first_name', 'last_name']

    class Meta:
        db_table = 'users'
        ordering = ['-date_joined']

    def __str__(self):
        return f"{self.get_full_name()} ({self.internal_code or self.email})"  # i18n-exempt: interpolation de données seule, aucun texte à traduire

    @property
    def is_active_account(self):
        return self.account_status == AccountStatus.ACTIVE

    @property
    def display_label(self):
        """Nom à afficher dans l'interface."""
        return (self.display_name or self.get_full_name() or self.email).strip()

    @property
    def initials(self):
        first = (self.first_name or '').strip()
        last = (self.last_name or '').strip()
        if first or last:
            return f"{first[:1]}{last[:1]}".upper() or '?'
        return (self.email or '?')[:2].upper()

    def poser_avatar(self, image):
        """Change la photo de profil et retire du disque celle qu'elle remplace.

        Sans ce nettoyage, chaque changement laisserait un fichier orphelin : la
        fiche ne montre que la photo en cours, l'ancienne n'est plus référencée
        nulle part.
        """
        ancienne = self.avatar.name if self.avatar else ''
        stockage = self.avatar.storage
        self.avatar = image
        self.save(update_fields=['avatar'])
        if ancienne:
            stockage.delete(ancienne)

    def retirer_avatar(self):
        """Rend la vignette aux initiales et débarrasse le fichier en cours."""
        if not self.avatar:
            return False
        self.avatar.delete(save=False)
        self.avatar = None
        self.save(update_fields=['avatar'])
        return True

    @property
    def primary_role(self):
        role_priority = list(RoleKey.values)
        user_roles = self.roles.all()
        for rk in role_priority:
            if user_roles.filter(key=rk).exists():
                return rk
        return None

    @property
    def dashboard_route(self):
        role = self.primary_role
        return ROLE_DASHBOARD_ROUTES.get(role, 'core:home')

    def has_role(self, role_key):
        return self.roles.filter(key=role_key).exists()

    def has_any_role(self, *role_keys):
        return self.roles.filter(key__in=role_keys).exists()

    def has_perm_key(self, perm_key):
        return Permission.objects.filter(
            rolepermission__role__userrole__user=self,
            key=perm_key
        ).exists()

    @property
    def is_elevated(self):
        """Vrai pour les rôles à accès transversal (super admin, admin)."""
        return self.roles.filter(key__in=ELEVATED_ROLES).exists()

    @property
    def pending_access_request(self):
        """Dernière demande d'accès encore en attente, s'il y en a une."""
        return self.access_requests.filter(
            status=AccessRequest.Status.PENDING
        ).order_by('-created_at').first()

    @property
    def needs_access_request(self):
        """Compte en attente qui doit encore choisir son rôle demandé."""
        if self.account_status != AccountStatus.PENDING_APPROVAL:
            return False
        pending = self.pending_access_request
        return pending is None or not pending.requested_role

    def generate_internal_code(self, role_key=None):
        if self.internal_code:
            return self.internal_code
        prefix = INTERNAL_CODE_PREFIXES.get(role_key, 'UA-USR')
        last = User.objects.filter(
            internal_code__startswith=prefix
        ).order_by('-internal_code').first()
        if last and last.internal_code:
            try:
                num = int(last.internal_code.split('-')[-1]) + 1
            except (ValueError, IndexError):
                num = 1
        else:
            num = 1
        self.internal_code = f"{prefix}-{num:04d}"
        return self.internal_code


class Role(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    key = models.CharField(max_length=20, unique=True, choices=RoleKey.choices)
    label = models.CharField(max_length=50)
    description = models.TextField(blank=True)
    is_privileged = models.BooleanField(default=False)

    class Meta:
        db_table = 'roles'

    def __str__(self):
        return self.label


class Permission(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    key = models.CharField(max_length=50, unique=True)
    description = models.CharField(max_length=200)

    class Meta:
        db_table = 'permissions'

    def __str__(self):
        return self.key


class UserRole(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    role = models.ForeignKey(Role, on_delete=models.CASCADE)
    assigned_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name='assigned_roles'
    )
    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'user_roles'
        unique_together = ('user', 'role')


class RolePermission(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    role = models.ForeignKey(Role, on_delete=models.CASCADE)
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE)

    class Meta:
        db_table = 'role_permissions'
        unique_together = ('role', 'permission')


class AccessRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', _("En attente")
        APPROVED = 'APPROVED', _("Approuvée")
        REJECTED = 'REJECTED', _("Refusée")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='access_requests')
    requested_role = models.CharField(max_length=20, choices=RoleKey.choices, blank=True)
    requested_course = models.ForeignKey(
        'Course', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='access_requests',
        verbose_name=_("Option et formation demandées"),
        help_text=_("Formation choisie par l'étudiant ; son domaine est l'option."),
    )
    assigned_role = models.CharField(
        max_length=20, choices=RoleKey.choices, blank=True,
        help_text=_("Rôle effectif attribué lors de l'approbation"),
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_requests'
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'access_requests'
        ordering = ['-created_at']


class PasswordResetRequest(models.Model):
    """Une demande de réinitialisation soumise à la vérification de l'admin.

    Les adresses e-mail du centre sont internes : un lien envoyé directement ne
    prouve pas que le demandeur est bien le titulaire du compte. La demande est
    donc d'abord examinée par un administrateur, qui vérifie l'identité du
    demandeur avant de lui remettre un lien signé, valable trois jours.
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', _("En attente")
        APPROVED = 'APPROVED', _("Autorisée")
        REJECTED = 'REJECTED', _("Refusée")
        USED = 'USED', _("Utilisée")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='password_reset_requests'
    )
    email = models.EmailField(_("Adresse e-mail saisie"))
    note = models.TextField(
        _("Précisions du demandeur"), blank=True,
        help_text=_("Nom, téléphone ou tout indice utile à la vérification."),
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING,
        db_index=True,
    )
    requested_at = models.DateTimeField(auto_now_add=True, db_index=True)
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reviewed_password_reset_requests',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(_("Motif de la décision"), blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = 'password_reset_requests'
        ordering = ['-requested_at']
        verbose_name = _("Demande de réinitialisation")
        verbose_name_plural = _("Demandes de réinitialisation")

    def __str__(self):
        return f"{self.user} — {self.get_status_display()}"  # i18n-exempt: données et libellé déjà traduit

    @property
    def reference(self):
        """Référence courte à communiquer à l'administration."""
        annee = self.requested_at.year if self.requested_at else timezone.localdate().year
        return f"PRD-{annee}-{str(self.id)[:8].upper()}"

    @property
    def est_active(self):
        """Autorisation encore utilisable pour changer le mot de passe."""
        return (
            self.status == self.Status.APPROVED
            and self.used_at is None
            and self.expires_at is not None
            and self.expires_at > timezone.now()
        )

    @property
    def est_expiree(self):
        return (
            self.status == self.Status.APPROVED
            and self.used_at is None
            and self.expires_at is not None
            and self.expires_at <= timezone.now()
        )


class SourceClasseur(models.Model):
    """Une source de données pour la synchronisation : fichier déposé ou URL
    d'un Google Sheet à récupérer automatiquement.
    """

    class Genre(models.TextChoices):
        URL = 'URL', _("URL d'un Google Sheet")
        FICHIER = 'FICHIER', _("Fichier .xlsx déposé")

    label = models.CharField(max_length=150, blank=True)
    genre = models.CharField(
        max_length=10, choices=Genre.choices, default=Genre.URL
    )
    url = models.URLField(max_length=1000, blank=True)
    fichier = models.FileField(
        upload_to='sources_classeurs/', blank=True,
        validators=[FileExtensionValidator(['xlsx'])],
    )
    actif = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_sources_classeurs',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_sync_note = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = 'sources_classeurs'
        ordering = ['genre', 'label', 'id']

    def __str__(self):
        return self.label or self.url or self.fichier.name or f'Source #{self.pk}'

    @property
    def identifiant_google(self):
        """Extrait l'ID du classeur depuis une URL Google Sheets ou un ID nu."""
        import re

        valeur = (self.url or '').strip()
        if not valeur:
            return ''
        correspondance = re.search(r'/spreadsheets/d/([a-zA-Z0-9_-]+)', valeur)
        if correspondance:
            return correspondance.group(1)
        if re.fullmatch(r'[a-zA-Z0-9_-]{30,}', valeur):
            return valeur
        return ''


class AcademicYear(models.Model):
    """Une année académique, posée par la direction.

    L'application n'avait aucune notion d'année : elle ne vivait que dans les
    dates des groupes. Cette table donne un repère unique aux filtres « année en
    cours ». Tant qu'elle reste vide, les listes affichent toutes les années.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    label = models.CharField(
        max_length=30, unique=True,
        verbose_name=_("Libellé"),
        help_text=_("Ex : 2026-2027"),
    )
    start_date = models.DateField(verbose_name=_("Premier jour"))
    end_date = models.DateField(verbose_name=_("Dernier jour"))
    is_current = models.BooleanField(
        default=False,
        verbose_name=_("Année en cours"),
        help_text=_("Une seule année est en cours à la fois."),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'academic_years'
        ordering = ['-start_date']
        verbose_name = _("Année académique")
        verbose_name_plural = _("Années académiques")
        constraints = [
            models.CheckConstraint(
                name='academic_year_dates_coherentes',
                check=models.Q(end_date__gt=models.F('start_date')),
            ),
            models.UniqueConstraint(
                fields=['is_current'],
                condition=models.Q(is_current=True),
                name='une_seule_annee_en_cours',
            ),
        ]

    def __str__(self):
        return self.label

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.end_date <= self.start_date:
            raise ValidationError({
                'end_date': _("Le dernier jour doit suivre le premier jour."),
            })

    def save(self, *args, **kwargs):
        """Poser « en cours » ici décoche les autres, dans la même écriture.

        Le désordre des deux gestes n'est pas un détail : l'index unique partiel
        refuse une seconde année en cours dès l'insertion, la place doit donc être
        libérée avant que la ligne ne soit écrite.
        """
        with transaction.atomic():
            if self.is_current:
                AcademicYear.objects.exclude(pk=self.pk).filter(
                    is_current=True
                ).update(is_current=False)
            super().save(*args, **kwargs)

    def couvre(self, date):
        return date is not None and self.start_date <= date <= self.end_date

    def validate_constraints(self, exclude=None):
        """La garde « une seule année en cours » se tient à l'écriture.

        `save()` décoche les autres dans le même élan : refuser devant
        l'enregistrement la seconde année cochée reviendrait à interdire le
        geste que l'écran demande. Le refus réel reste celui de la base, index
        unique à l'appui — un `update()` qui ferait deux places cocher se
        brise dessus.
        """
        exclude = set(exclude or ())
        exclude.add('is_current')
        super().validate_constraints(exclude)


class PlatformSetting(models.Model):
    """Les réglages de l'établissement, posés par la direction.

    Le nom, les coordonnées et les deux gardes monétaires vivaient en dur dans
    soixante gabarits et dans le service de caisse. Trois orthographes du nom et
    deux numéros de téléphone pouvaient ainsi se contredire sur deux documents
    officiels. Cette table est la seule source de ces mots ; l'écran des réglages
    en est la seule main qui écrit.
    """

    SEUIL_DEFAUT = 80  # part du disponible consommée par une sortie qui prévient, en %

    id = models.BigAutoField(primary_key=True)
    nom = models.CharField(
        max_length=120, default='Universe Academy',
        verbose_name=_("Nom de l'établissement"),
        help_text=_("Le mot qui signe les écrans, les reçus et les documents imprimés."),
    )
    signature = models.CharField(
        max_length=160, blank=True,
        default='Centre de Formation en Langues — Brazzaville',  # i18n-exempt: valeur semée en base, choisie par la direction
        verbose_name=_("Signature"),
        help_text=_("La ligne sous le nom, sur les portails et les en-têtes."),
    )
    adresse = models.CharField(
        max_length=200, blank=True,
        default='Immeuble Monte Cristo, Rond-point la Gare — Brazzaville',  # i18n-exempt: adresse semée en base, choisie par la direction
        verbose_name=_("Adresse"),
    )
    telephone = models.CharField(
        max_length=40, blank=True, default='+242-06-851-7179',
        verbose_name=_("Téléphone"),
    )
    email = models.EmailField(
        blank=True, default='universacademy70@gmail.com',
        verbose_name=_("E-mail de contact"),
        help_text=_("La boîte affichée sur les documents et dans les messages envoyés."),
    )
    rccm = models.CharField(
        max_length=40, blank=True, default='CG-BZV-01-2025-A10-02201',
        verbose_name="RCCM",
    )
    niu = models.CharField(
        max_length=40, blank=True, default='P23000000257459H',
        verbose_name="NIU",
    )
    cnss = models.CharField(
        max_length=40, blank=True, default='12052348/65',
        verbose_name="CNSS",
    )
    devise = models.CharField(
        max_length=8, default='FCFA',
        verbose_name=_("Libellé de devise"),
        help_text=_("Le mot écrit à côté des montants. Les montants déjà enregistrés gardent la devise où ils sont entrés."),
    )
    seuil_alerte = models.PositiveSmallIntegerField(
        default=SEUIL_DEFAUT,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        verbose_name=_("Seuil d'alerte de caisse (%)"),
        help_text=_("Une sortie qui consomme au moins cette part du solde disponible demande une confirmation."),
    )
    mise_a_jour_le = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'platform_settings'
        ordering = ['id']
        verbose_name = _("Paramètres généraux")
        verbose_name_plural = _("Paramètres généraux")
        constraints = [
            models.CheckConstraint(
                name='parametres_generaux_ligne_unique',
                check=models.Q(id=1),
                violation_error_message=_("Les réglages de l'établissement tiennent sur une seule ligne."),
            ),
        ]

    def __str__(self):
        return self.nom

    def clean(self):
        super().clean()
        self.nom = (self.nom or '').strip()
        if not self.nom:
            raise ValidationError({'nom': _("Le nom de l'établissement est obligatoire.")})

    def bloc_legal(self):
        """Les identifiants officiels, dans l'ordre d'impression, vides sautés."""
        return [f'{nom} : {valeur}' for nom, valeur in (
            ('RCCM', self.rccm), ('NIU', self.niu), ('CNSS', self.cnss),
        ) if valeur]

    def contacts(self):
        """Le bloc de coordonnées tel qu'il s'imprime, ligne par ligne."""
        return [valeur for valeur in (
            self.adresse, self.telephone, self.email
        ) if valeur]


class Course(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200)
    domain = models.CharField(max_length=100, db_index=True)
    description = models.TextField(blank=True)
    duration_months = models.PositiveIntegerField(default=3)
    fee_amount = models.PositiveIntegerField(
        help_text=_("Montant exprimé dans la devise de l'établissement"),
        validators=[MinValueValidator(0)]
    )
    monthly_fee_amount = models.PositiveIntegerField(
        null=True, blank=True,
        help_text=_("Tarif mensuel de référence; le tarif des inscriptions existantes reste figé."),
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField(max_length=5, default='XAF')
    certificate_eligible = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'courses'
        ordering = ['domain', 'title']

    def __str__(self):
        return f"{self.title} ({self.domain})"


class CourseSession(models.Model):
    class Status(models.TextChoices):
        PLANNED = 'PLANNED', _("Planifiée")
        ACTIVE = 'ACTIVE', _("En cours")
        COMPLETED = 'COMPLETED', _("Terminée")
        CANCELLED = 'CANCELLED', _("Annulée")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, blank=True)
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='sessions')
    starts_at = models.DateField()
    ends_at = models.DateField()
    schedule = models.CharField(
        max_length=100, blank=True,
        help_text=_("Ex: Lun-Ven 13h-15h")
    )
    capacity = models.PositiveIntegerField(default=30)
    monthly_fee_amount = models.PositiveIntegerField(
        null=True, blank=True,
        verbose_name=_("Montant à payer par mois (FCFA)"),
        help_text=_("Mensualité propre à ce groupe ; peut varier d'une formation à l'autre."),
        validators=[MinValueValidator(0)],
    )
    weekdays = models.CharField(
        max_length=20, blank=True,
        verbose_name=_("Jours de cours"),
        help_text=_("Indices 0=Lundi à 6=Dimanche, séparés par des virgules (ex. 0,2,4)."),
    )
    start_time = models.TimeField(null=True, blank=True, verbose_name=_("Heure de début"))
    end_time = models.TimeField(null=True, blank=True, verbose_name=_("Heure de fin"))
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PLANNED
    )
    formateurs = models.ManyToManyField(
        User, related_name='sessions_taught', blank=True,
        limit_choices_to={'roles__key': 'FORMATEUR'}
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'course_sessions'
        ordering = ['-starts_at']
        indexes = [
            models.Index(fields=['starts_at'], name='idx_sessions_date_debut'),
        ]

    def __str__(self):
        return f"{self.display_name} — {self.starts_at}"

    @property
    def display_name(self):
        return self.name or self.course.title

    @property
    def effective_monthly_fee(self):
        """Mensualité du groupe, sinon celle du catalogue de la formation."""
        if self.monthly_fee_amount is not None:
            return self.monthly_fee_amount
        return self.course.monthly_fee_amount

    @property
    def jours_semaine(self):
        """Liste des indices de jours (0=Lundi … 6=Dimanche)."""
        try:
            return sorted({
                int(part.strip()) for part in (self.weekdays or '').split(',')
                if part.strip().isdigit() and 0 <= int(part.strip()) <= 6
            })
        except ValueError:
            return []

    @property
    def libelle_jours(self):
        noms = ('Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim')
        return ', '.join(noms[j] for j in self.jours_semaine)

    def cours_ce_jour(self, date):
        return date.weekday() in self.jours_semaine

    def heure_debut_ce_jour(self, date):
        """Heure de début prévue à une date donnée, ou None."""
        if self.start_time and self.cours_ce_jour(date):
            return self.start_time
        return None

    def billing_periods(self, starts_at=None, ends_at=None):
        # L'import garde les paiements déjà encaissés avant novembre 2026, mais
        # ces mois-là ne sont pas facturés : la borne s'applique à toutes les
        # échéances calculées par l'application, quel que soit le début du groupe.
        start = max(starts_at or self.starts_at, self.starts_at, DEBUT_FACTURATION)
        end = min(ends_at or self.ends_at, self.ends_at)
        if end < start:
            return []

        periods = []
        year, month = start.year, start.month
        while (year, month) <= (end.year, end.month):
            periods.append((year, month))
            if month == 12:
                year, month = year + 1, 1
            else:
                month += 1
        return periods

    @property
    def enrolled_count(self):
        return self.enrollments.filter(
            status__in=['ACTIVE', 'COMPLETED']
        ).count()

    @property
    def is_full(self):
        return self.enrolled_count >= self.capacity


class Enrollment(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', _("En attente")
        ACTIVE = 'ACTIVE', _("Active")
        COMPLETED = 'COMPLETED', _("Terminée")
        CANCELLED = 'CANCELLED', _("Annulée")
        SUSPENDED = 'SUSPENDED', _("Suspendue")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='enrollments',
        limit_choices_to={'roles__key': 'ETUDIANT'}
    )
    session = models.ForeignKey(
        CourseSession, on_delete=models.PROTECT, related_name='enrollments'
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    enrolled_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    # --- Dossier administratif et financier (secrétariat) -------------------
    start_date = models.DateField(null=True, blank=True)
    ended_at = models.DateField(
        null=True, blank=True,
        help_text=_("Dernier jour d'accès et de facturation de cette inscription."),
    )
    monthly_tariff_amount = models.PositiveIntegerField(
        null=True, blank=True,
        help_text=_("Tarif mensuel figé au moment de l'inscription."),
        validators=[MinValueValidator(0)],
    )
    tariff_amount = models.PositiveIntegerField(
        default=0, help_text=_("Tarif catalogue appliqué")
    )
    discount_amount = models.PositiveIntegerField(
        default=0, help_text=_("Remise autorisée")
    )
    net_amount = models.PositiveIntegerField(
        default=0, help_text=_("Montant net dû")
    )
    payment_plan = models.CharField(
        max_length=200, blank=True,
        help_text=_("Ex: 2 versements — 50 % à l'inscription")
    )
    registered_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='registered_enrollments'
    )
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'enrollments'
        unique_together = ('student', 'session')
        indexes = [
            models.Index(fields=['status'], name='idx_inscriptions_statut'),
        ]

    def __str__(self):
        return f"{self.student} → {self.session}"

    def billing_periods(self):
        """Mois civils couverts par l'inscription, bornés par le groupe."""
        return self.session.billing_periods(
            starts_at=self.start_date,
            ends_at=self.ended_at,
        )

    def pause_active(self, date=None):
        """Mise en pause en cours à une date donnée (maladie, absence…)."""
        date = date or timezone.localdate()
        # ended_at est la date de reprise (borne exclusive).
        return self.payment_pauses.filter(
            started_at__lte=date
        ).filter(
            Q(ended_at__isnull=True) | Q(ended_at__gt=date)
        ).order_by('-started_at').first()

    @property
    def en_pause(self):
        return self.pause_active() is not None

    def est_en_pause(self, year, month):
        """Vrai si une pause couvre encore le mois demandé (même commencée
        en cours de mois, ou encore ouverte). Une pause reprise avant la fin
        du mois rend le mois exigible à nouveau.
        """
        import calendar

        aujourd_hui = timezone.localdate()
        annee, numero = int(year), int(month)
        debut = aujourd_hui.replace(year=annee, month=numero, day=1)
        fin = debut.replace(day=calendar.monthrange(annee, numero)[1])
        jour = min(fin, aujourd_hui)
        if jour < debut:
            return False
        return self.pause_active(jour) is not None

    def mois_exigible(self, year, month, aujourd_hui=None):
        """Un mois n'est exigible qu'une fois commencé (et passé le jour
        anniversaire pour le mois en cours), hors période de pause.
        """
        aujourd_hui = aujourd_hui or timezone.localdate()
        cle = (int(year), int(month))
        courant = (aujourd_hui.year, aujourd_hui.month)
        if cle > courant:
            return False
        if cle == courant:
            if not self.start_date or aujourd_hui.day < self.start_date.day:
                return False
        return not self.est_en_pause(year, month)

    def monthly_amount_due(self, year, month):
        """Échéance d'un mois, avec remise répartie sur les mois concernés."""
        if self.est_en_pause(year, month):
            return 0
        periods = self.billing_periods()
        period = (int(year), int(month))
        if period not in periods:
            return 0
        if self.monthly_tariff_amount is None:
            if self.net_amount <= 0:
                return 0
            duration = max(self.session.course.duration_months or 0, 1)
            return round(self.net_amount / duration)

        discount = min(
            self.discount_amount or 0,
            self.monthly_tariff_amount * len(periods),
        )
        base_discount, remainder = divmod(discount, len(periods))
        index = periods.index(period)
        return max(
            self.monthly_tariff_amount - base_discount
            - (1 if index < remainder else 0),
            0,
        )

    @property
    def total_due(self):
        if self.monthly_tariff_amount is None:
            return self.net_amount
        return sum(
            self.monthly_amount_due(year, month)
            for year, month in self.billing_periods()
        )

    @property
    def total_paid(self):
        return self.payments.filter(
            status=Payment.Status.COMPLETED,
        ).aggregate(total=models.Sum('amount'))['total'] or 0

    @property
    def balance_due(self):
        return max(self.total_due - self.total_paid, 0)

    @property
    def payment_state(self):
        if self.total_due <= 0:
            return 'NON_DEFINI'
        if self.total_paid <= 0:
            return 'IMPAYE'
        if self.total_paid >= self.total_due:
            return 'SOLDE'
        return 'PARTIEL'

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        previous_status = None
        if self.pk:
            previous_status = type(self).objects.filter(
                pk=self.pk
            ).values_list('status', flat=True).first()

        changed_fields = set(update_fields or ())
        if self.status == self.Status.ACTIVE:
            if previous_status and previous_status != self.Status.ACTIVE:
                self.ended_at = None
                changed_fields.add('ended_at')
        elif (
            previous_status == self.Status.ACTIVE
            or self.status not in (self.Status.PENDING,)
        ) and not self.ended_at:
            self.ended_at = timezone.localdate()
            changed_fields.add('ended_at')

        if self.status == self.Status.COMPLETED and not self.completed_at:
            self.completed_at = timezone.now()
            changed_fields.add('completed_at')

        if update_fields is not None and changed_fields:
            kwargs['update_fields'] = changed_fields
        super().save(*args, **kwargs)


class PaymentPause(models.Model):
    """Suspension temporaire des échéances d'un dossier (maladie, absence…).

    Aucun paiement déjà encaissé n'est effacé : seules les échéances des mois
    couverts par la pause sont mises en pose, puis reprises à la demande.
    """

    class Motif(models.TextChoices):
        MALADIE = 'MALADIE', _("Maladie")
        ABSENCE = 'ABSENCE', _("Absence prolongée")
        CONGE = 'CONGE', _("Congé")
        AUTRE = 'AUTRE', _("Autre motif")

    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.CASCADE, related_name='payment_pauses'
    )
    started_at = models.DateField(default=timezone.localdate)
    ended_at = models.DateField(null=True, blank=True)
    reason = models.CharField(
        max_length=20, choices=Motif.choices, default=Motif.MALADIE
    )
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_payment_pauses',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    resumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'payment_pauses'
        ordering = ['-started_at']

    def __str__(self):
        return f'{self.enrollment} — {self.get_reason_display()}'


class Attendance(models.Model):
    class Status(models.TextChoices):
        PRESENT = 'PRESENT', _("Présent")
        ABSENT = 'ABSENT', _("Absent")
        LATE = 'LATE', _("En retard")
        EXCUSED = 'EXCUSED', _("Excusé")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.CASCADE, related_name='attendances'
    )
    session_record = models.ForeignKey(
        'SessionRecord', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='attendances'
    )
    date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices)
    arrival_time = models.TimeField(null=True, blank=True)
    absence_reason = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name='recorded_attendances'
    )
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'attendances'
        unique_together = ('enrollment', 'date')
        ordering = ['-date']


class TrainerCheckIn(models.Model):
    """Présence quotidienne d'un formateur, validée avant ses cours.

    Le formateur s'identifie avec son nom et son code interne depuis le poste
    de la direction ou de l'assistant administratif. Une seule présence est
    gardée par jour : un second passage rappelle l'heure déjà enregistrée.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    trainer = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='trainer_check_ins',
        verbose_name=_("Formateur"),
    )
    date = models.DateField(
        _("Date du pointage"), default=timezone.localdate, db_index=True,
    )
    checked_in_at = models.DateTimeField(_("Pointé à"), auto_now_add=True)
    arrival_time = models.TimeField(
        _("Heure d'arrivée"), null=True, blank=True,
        help_text=_("Heure réelle d'arrivée du formateur, saisie au pointage."),
    )
    scheduled_start = models.TimeField(
        _("Heure de début prévue"), null=True, blank=True,
    )
    retard_minutes = models.PositiveIntegerField(default=0)
    penalite = models.PositiveIntegerField(
        default=0, verbose_name=_("Pénalité de retard (FCFA)"),
    )

    class Meta:
        db_table = 'trainer_check_ins'
        ordering = ['-date', '-checked_in_at']
        constraints = [
            models.UniqueConstraint(
                fields=['trainer', 'date'],
                name='uniq_pointage_formateur_par_jour',
            ),
        ]

    def __str__(self):
        return f"{self.trainer.display_label} — {self.date:%d/%m/%Y}"  # i18n-exempt: données seules


class StudentSessionNote(models.Model):
    """Fiche de cours remplie par l'apprenant après chaque séance.

    Reprend les colonnes de la fiche papier remise aux étudiants : notions
    retenues, difficultés rencontrées et observations.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.CASCADE, related_name='session_notes'
    )
    session_record = models.ForeignKey(
        'SessionRecord', on_delete=models.CASCADE, related_name='student_notes'
    )
    notions_learned = models.TextField(
        _("Notions retenues"),
        help_text=_("Ce que j'ai appris pendant cette séance"),
    )
    difficulties = models.TextField(_("Difficultés"), blank=True)
    observations = models.TextField(_("Observations"), blank=True)
    attended = models.BooleanField(
        _("J'étais présent à cette séance"), default=True,
    )
    followed_start = models.TimeField(
        _("Heure de début suivie"), null=True, blank=True,
    )
    followed_end = models.TimeField(
        _("Heure de fin suivie"), null=True, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'student_session_notes'
        unique_together = ('enrollment', 'session_record')
        ordering = ['-session_record__date', '-created_at']  # i18n-exempt: lookup ORM

    def __str__(self):
        return f"{self.enrollment.student} — {self.session_record.date}"  # i18n-exempt: interpolation de données seule, aucun texte à traduire

    @property
    def student(self):
        return self.enrollment.student


MOIS = (
    (1, _('janvier')), (2, _('février')), (3, _('mars')), (4, _('avril')),
    (5, _('mai')), (6, _('juin')), (7, _('juillet')), (8, _('août')),
    (9, _('septembre')), (10, _('octobre')), (11, _('novembre')),
    (12, _('décembre')),
)


class Payment(models.Model):
    class Method(models.TextChoices):
        CASH = 'CASH', _("Espèces")
        MOBILE_MONEY = 'MOBILE_MONEY', _("Mobile Money")
        BANK_TRANSFER = 'BANK_TRANSFER', _("Virement bancaire")
        OTHER = 'OTHER', _("Autre")

    class Status(models.TextChoices):
        COMPLETED = 'COMPLETED', _("Effectué")
        PENDING = 'PENDING', _("En attente")
        CANCELLED = 'CANCELLED', _("Annulé")
        REFUNDED = 'REFUNDED', _("Remboursé")

    class Motif(models.TextChoices):
        MONTHLY = 'MONTHLY', _("Mensualité")
        ENROLLMENT = 'ENROLLMENT', _("Frais d'inscription")
        OTHER = 'OTHER', _("Autre paiement")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.PROTECT, related_name='payments'
    )
    amount = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    currency = models.CharField(max_length=5, default='XAF')
    method = models.CharField(max_length=20, choices=Method.choices)
    submission_key = models.CharField(
        max_length=100, unique=True, null=True, blank=True,
    )
    reference = models.CharField(max_length=50, unique=True, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.COMPLETED
    )
    motif = models.CharField(
        max_length=20, choices=Motif.choices, default=Motif.OTHER,
        verbose_name=_("Motif du paiement"),
    )
    # Le mois que ce règlement solde, distinct de la date d'encaissement :
    # l'assistant encaisse en février une mensualité de janvier.
    period_year = models.PositiveIntegerField(
        null=True, blank=True, verbose_name=_("Année du mois réglé"))
    period_month = models.PositiveIntegerField(
        null=True, blank=True, choices=MOIS, verbose_name=_("Mois réglé"))
    paid_at = models.DateTimeField(default=timezone.now)
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name='recorded_payments'
    )
    note = models.TextField(blank=True)
    transaction = models.OneToOneField(
        'CashTransaction', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='student_payment'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'payments'
        ordering = ['-paid_at']
        indexes = [
            models.Index(fields=['status', 'paid_at'],
                         name='idx_paiements_valides_par_date'),
            models.Index(
                fields=('enrollment', 'period_year', 'period_month'),
                name='idx_payment_enrollment_period',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self.reference:
            self.reference = f"PAY-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    @property
    def period_label(self):
        if not self.period_month:
            return ''
        return dict(MOIS)[self.period_month]


class Expense(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    category = models.CharField(max_length=100)
    amount = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    currency = models.CharField(max_length=5, default='XAF')
    occurred_at = models.DateField()
    description = models.TextField()
    receipt = models.FileField(
        upload_to='private/expenses/', blank=True,
        validators=[FileExtensionValidator(['pdf', 'jpg', 'jpeg', 'png'])]
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name='created_expenses'
    )
    status = models.CharField(max_length=20, default='ACTIVE')
    transaction = models.OneToOneField(
        'CashTransaction', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='expense_record'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'expenses'
        ordering = ['-occurred_at']


class Destination(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = 'destinations'
        ordering = ['name']

    def __str__(self):
        return self.name


class ScholarshipApplication(models.Model):
    class Status(models.TextChoices):
        SUBMITTED = 'SUBMITTED', _("Soumise")
        UNDER_REVIEW = 'UNDER_REVIEW', _("En cours d'examen")
        DOCUMENTS_REQUESTED = 'DOCS_REQUESTED', _("Documents demandés")
        APPROVED = 'APPROVED', _("Approuvée")
        REJECTED = 'REJECTED', _("Rejetée")
        WITHDRAWN = 'WITHDRAWN', _("Retirée")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=30, unique=True, db_index=True)
    applicant_user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='scholarship_applications'
    )
    last_name = models.CharField(max_length=100)
    first_name = models.CharField(max_length=100)
    email = models.EmailField()
    phone = models.CharField(max_length=20)
    destination = models.ForeignKey(
        Destination, on_delete=models.PROTECT, related_name='applications'
    )
    program = models.CharField(max_length=200, help_text=_("Ex: Licence, Master"))
    study_domain = models.CharField(max_length=200, help_text=_("Ex: Informatique, Médecine"))
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.SUBMITTED
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reviewed_applications'
    )
    review_note = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    tracking_token = models.UUIDField(default=uuid.uuid4, unique=True)

    class Meta:
        db_table = 'scholarship_applications'
        ordering = ['-submitted_at']

    def save(self, *args, **kwargs):
        if not self.reference:
            year = timezone.now().year
            count = ScholarshipApplication.objects.filter(
                submitted_at__year=year
            ).count() + 1
            self.reference = f"BRS-{year}-{count:04d}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference} — {self.last_name} {self.first_name}"


def scholarship_doc_path(instance, filename):
    ext = filename.split('.')[-1]
    safe_name = f"{uuid.uuid4().hex}.{ext}"
    return f"private/scholarships/{instance.application.reference}/{safe_name}"


class ScholarshipDocument(models.Model):
    class DocType(models.TextChoices):
        IDENTITY = 'IDENTITY', _("Pièce d'identité")
        DIPLOMA = 'DIPLOMA', _("Diplômes")
        TRANSCRIPT = 'TRANSCRIPT', _("Relevés de notes")
        PHOTO = 'PHOTO', _("Photo d'identité")
        MOTIVATION = 'MOTIVATION', _("Lettre de motivation")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        ScholarshipApplication, on_delete=models.CASCADE, related_name='documents'
    )
    document_type = models.CharField(max_length=20, choices=DocType.choices)
    file = models.FileField(
        upload_to=scholarship_doc_path,
        validators=[FileExtensionValidator(
            ['pdf', 'jpg', 'jpeg', 'png', 'doc', 'docx']
        )]
    )
    original_name = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=100)
    size_bytes = models.PositiveIntegerField()
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'scholarship_documents'

    def __str__(self):
        return f"{self.get_document_type_display()} — {self.application.reference}"


class AccessEvent(models.Model):
    class EventType(models.TextChoices):
        ENTRY = 'ENTRY', _("Entrée")
        EXIT = 'EXIT', _("Sortie")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    person = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='access_events'
    )
    visitor_label = models.CharField(max_length=200, blank=True)
    event_type = models.CharField(max_length=10, choices=EventType.choices)
    occurred_at = models.DateTimeField(default=timezone.now)
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name='recorded_access_events'
    )
    reason = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = 'access_events'
        ordering = ['-occurred_at']


class Notification(models.Model):
    class Type(models.TextChoices):
        ACCOUNT_APPROVED = 'ACCOUNT_APPROVED', _("Compte approuvé")
        ACCOUNT_REJECTED = 'ACCOUNT_REJECTED', _("Compte refusé")
        SCHOLARSHIP_STATUS = 'SCHOLARSHIP_STATUS', _("Statut bourse")
        PAYMENT_RECEIVED = 'PAYMENT_RECEIVED', _("Paiement reçu")
        PASSWORD_RESET = 'PASSWORD_RESET', _("Réinitialisation du mot de passe")
        ALERT_SEUIL = 'ALERT_SEUIL', _("Alerte de seuil")
        GENERAL = 'GENERAL', _("Général")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, null=True, blank=True,
        related_name='notifications'
    )
    email = models.EmailField(blank=True)
    title = models.CharField(max_length=200)
    message = models.TextField()
    link = models.CharField(max_length=300, blank=True)
    notification_type = models.CharField(max_length=30, choices=Type.choices)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'notifications'
        ordering = ['-created_at']


class AlertThreshold(models.Model):
    """Seuil configurable déclenchant une notification aux responsables.

    La valeur courante est comparée au seuil : au-delà, une alerte naît et
    pousse une notification (cloche + Web Push) aux rôles habilités.
    """

    class Unite(models.TextChoices):
        NOMBRE = 'NOMBRE', _("Nombre")
        MONTANT = 'MONTANT', _("Montant (FCFA)")

    key = models.CharField(max_length=60, unique=True)
    label = models.CharField(max_length=200)
    seuil = models.PositiveIntegerField(default=0)
    unite = models.CharField(
        max_length=20, choices=Unite.choices, default=Unite.NOMBRE)
    active = models.BooleanField(default=True)
    link_name = models.CharField(max_length=120, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'alert_thresholds'
        ordering = ['label']
        verbose_name = _("Seuil d'alerte")

    def __str__(self):
        return f"{self.label} (> {self.seuil})"


class AlertState(models.Model):
    """État persistant d'une alerte, pour ne pas répéter la même notification."""

    threshold = models.OneToOneField(
        AlertThreshold, on_delete=models.CASCADE, related_name='etat')
    en_alerte = models.BooleanField(default=False)
    valeur = models.PositiveIntegerField(default=0)
    depuis = models.DateTimeField(null=True, blank=True)
    derniere_notification = models.DateTimeField(null=True, blank=True)
    resolue_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'alert_states'


class SubscriptionGate(models.Model):
    """Verrou global d'accès, piloté uniquement par le propriétaire de l'App.

    Lorsqu'il est désactivé (abonnement non renouvelé), tous les comptes sauf
    le propriétaire sont redirigés vers une page d'information.
    """

    active = models.BooleanField(default=True)
    reason = models.CharField(max_length=300, blank=True)
    updated_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='updated_subscription_gates',
    )
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'subscription_gate'
        verbose_name = _("Verrou d'abonnement")

    @classmethod
    def courant(cls):
        objet, _ = cls.objects.get_or_create(pk=1)
        return objet


class TrainerPayoutRequest(models.Model):
    """Demande de paiement du solde accumulé par un formateur (30 % encaissés)."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', _("En attente")
        APPROVED = 'APPROVED', _("Approuvée")
        PAID = 'PAID', _("Payée")
        REJECTED = 'REJECTED', _("Refusée")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    trainer = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name='payout_requests')
    amount = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        verbose_name=_("Montant demandé (FCFA)"),
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING)
    estimate_at_request = models.PositiveIntegerField(default=0)
    note = models.TextField(blank=True)
    review_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reviewed_payout_requests')
    paid_at = models.DateTimeField(null=True, blank=True)
    transaction = models.OneToOneField(
        'CashTransaction', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='trainer_payout')

    class Meta:
        db_table = 'trainer_payout_requests'
        ordering = ['-created_at']
        verbose_name = _("Demande de paiement de salaire")

    def __str__(self):
        return f"{self.trainer.display_label} — {self.amount} FCFA ({self.status})"  # i18n-exempt: données seules


class PushSubscription(models.Model):
    """Abonnement Web Push d'un appareil (navigateur / PWA) pour un compte."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='push_subscriptions'
    )
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=300)
    auth = models.CharField(max_length=300)
    sound_enabled = models.BooleanField(default=True)
    device_label = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'push_subscriptions'
        ordering = ['-last_seen_at']

    def __str__(self):
        return f'{self.user.email} — {self.device_label or self.endpoint[:40]}'


class Conversation(models.Model):
    """Fil privé entre deux comptes ou conversation d'un groupe de formation.

    La clé de paire range les deux identifiants par ordre alphabétique. Deux
    personnes qui ouvrent simultanément une discussion tombent donc sur le même
    fil, sans doublon ni course entre deux écritures.

    Un chat de groupe utilise une clé déterministe ``group:<uuid>`` et un lien
    OneToOne vers le groupe. Les participants sont recalculés depuis les
    inscriptions actives ou terminées et les formateurs affectés : un élève qui
    rejoint ou quitte le groupe entre ou sort du fil sans geste manuel.
    """

    class Kind(models.TextChoices):
        DIRECT = 'DIRECT', _("Direct")
        GROUP = 'GROUP', _("Groupe")
        STAFF = 'STAFF', _("Staff")

    CLE_STAFF = 'staff'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(
        max_length=10, choices=Kind.choices, default=Kind.DIRECT,
        verbose_name=_("Type de conversation"),
    )
    group = models.OneToOneField(
        CourseSession, on_delete=models.CASCADE, related_name='conversation',
        null=True, blank=True, verbose_name=_("Groupe"),
    )
    participants = models.ManyToManyField(
        User, related_name='conversations', verbose_name=_("Participants")
    )
    pair_key = models.CharField(max_length=73, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'messagerie_conversations'
        ordering = ['-updated_at']
        verbose_name = _("Conversation")
        verbose_name_plural = _("Conversations")

    @staticmethod
    def cle_paire(premier, second):
        return ':'.join(sorted((str(premier.pk), str(second.pk))))

    @staticmethod
    def cle_groupe(session):
        return f'group:{session.pk}'

    @classmethod
    def pour(cls, premier, second):
        """Retourne le fil existant ou le crée, avec ses deux participants."""
        cle = cls.cle_paire(premier, second)
        conversation, cree = cls.objects.get_or_create(
            pair_key=cle, defaults={'kind': cls.Kind.DIRECT},
        )
        if cree:
            conversation.participants.add(premier, second)
        return conversation, cree

    @classmethod
    def pour_groupe(cls, session):
        """Retourne le fil du groupe et resynchronise ses participants."""
        conversation, cree = cls.objects.get_or_create(
            pair_key=cls.cle_groupe(session),
            defaults={'kind': cls.Kind.GROUP, 'group': session},
        )
        if conversation.kind != cls.Kind.GROUP or conversation.group_id != session.pk:
            conversation.kind = cls.Kind.GROUP
            conversation.group = session
            conversation.save(update_fields=['kind', 'group'])
        conversation.synchroniser_participants()
        return conversation, cree

    @classmethod
    def pour_staff(cls):
        """Canal unique de l'équipe, recalculé depuis les rôles actifs."""
        conversation, cree = cls.objects.get_or_create(
            pair_key=cls.CLE_STAFF, defaults={'kind': cls.Kind.STAFF},
        )
        if conversation.kind != cls.Kind.STAFF:
            conversation.kind = cls.Kind.STAFF
            conversation.save(update_fields=['kind'])
        conversation.synchroniser_participants_staff()
        return conversation, cree

    @property
    def est_groupe(self):
        return self.kind in (self.Kind.GROUP, self.Kind.STAFF)

    @property
    def est_staff(self):
        return self.kind == self.Kind.STAFF

    def synchroniser_participants_staff(self):
        """Aligne les membres du canal sur les postes staff encore actifs."""
        if not self.est_staff:
            return
        membres = User.objects.filter(
            account_status=AccountStatus.ACTIVE,
            roles__key__in=STAFF_CHAT_ROLES,
        ).distinct()
        self.participants.set(membres)

    def synchroniser_participants(self):
        """Aligne les membres du fil sur les inscriptions et formateurs du groupe."""
        if not self.est_groupe or not self.group_id:
            return
        membres = User.objects.filter(
            models.Q(
                enrollments__session_id=self.group_id,
                enrollments__status__in=[
                    Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED,
                ],
            )
            | models.Q(sessions_taught__id=self.group_id)
        ).distinct()
        # Un administrateur qui a ouvert le fil reste membre : la
        # resynchronisation ne doit pas le retirer à chaque message.
        admins = self.participants.filter(roles__key__in=ELEVATED_ROLES)
        self.participants.set(list(membres) + list(admins))

    def interlocuteur(self, user):
        return self.participants.exclude(pk=user.pk).first()

    def titre_pour(self, user):
        if self.est_staff:
            return _("Staff — réunions")
        if self.est_groupe:
            return self.group.display_name if self.group_id else _("Groupe")
        autre = self.interlocuteur(user)
        return autre.display_label if autre else ''

    def non_lus_pour(self, user):
        return self.messages.filter(read_at__isnull=True).exclude(
            sender=user).count()

    def toucher(self):
        self.save(update_fields=['updated_at'])


class Message(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name='messages',
        verbose_name=_("Conversation")
    )
    sender = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='messages_envoyes',
        verbose_name=_("Expéditeur")
    )
    body = models.TextField(_("Texte du message"))
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'messagerie_messages'
        ordering = ['created_at']
        verbose_name = _("Message")
        verbose_name_plural = _("Messages")
        indexes = [
            models.Index(fields=['conversation', 'created_at'],
                         name='idx_messagerie_conv_date'),
        ]

    def __str__(self):
        return f'{self.sender.display_label} — ' \
               f'{timezone.localtime(self.created_at):%d/%m/%Y %H:%M}'


class AuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name='audit_actions'
    )
    action = models.CharField(max_length=100, db_index=True)
    entity_type = models.CharField(max_length=50)
    entity_id = models.CharField(max_length=50)
    before_summary = models.JSONField(null=True, blank=True)
    after_summary = models.JSONField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'audit_log'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['entity_type', 'entity_id'],
                         name='idx_journal_par_entite'),
        ]

    def __str__(self):
        return f"{self.action} on {self.entity_type}:{self.entity_id}"  # i18n-exempt: contenu technique du journal d'audit


class Certificate(models.Model):
    class Status(models.TextChoices):
        ISSUED = 'ISSUED', _("Délivré")
        REVOKED = 'REVOKED', _("Révoqué")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.OneToOneField(
        Enrollment, on_delete=models.PROTECT, related_name='certificate'
    )
    certificate_number = models.CharField(max_length=30, unique=True)
    issued_at = models.DateTimeField(auto_now_add=True)
    issued_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name='issued_certificates'
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ISSUED
    )

    class Meta:
        db_table = 'certificates'


# ===========================================================================
# Profil / accueil / prospects
# ===========================================================================


def _next_reference(model, prefix, field='reference'):
    """Génère une référence lisible et unique : PREFIX-ANNEE-0001."""
    year = timezone.now().year
    base = f"{prefix}-{year}-"
    last = (
        model.objects.filter(**{f'{field}__startswith': base})
        .order_by(f'-{field}')
        .first()
    )
    number = 1
    if last:
        try:
            number = int(getattr(last, field).split('-')[-1]) + 1
        except (ValueError, IndexError):
            number = model.objects.filter(
                **{f'{field}__startswith': base}
            ).count() + 1
    candidate = f"{base}{number:04d}"
    while model.objects.filter(**{field: candidate}).exists():
        number += 1
        candidate = f"{base}{number:04d}"
    return candidate


class VisitReason(models.Model):
    """Motif de visite, enrichissable par les personnes autorisées."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    label = models.CharField(max_length=120, unique=True)
    active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'visit_reasons'
        ordering = ['order', 'label']

    def __str__(self):
        return self.label


class Contact(models.Model):
    """Personne physique : visiteur, prospect, ou les deux."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    phone = models.CharField(max_length=30, db_index=True)
    secondary_phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True, db_index=True)
    city = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_contacts'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'contacts'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.first_name} {self.last_name}".strip() or self.phone

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()


class Visit(models.Model):
    class Status(models.TextChoices):
        WAITING = 'WAITING', _("En attente")
        IN_PROGRESS = 'IN_PROGRESS', _("En cours")
        COMPLETED = 'COMPLETED', _("Terminée")
        CANCELLED = 'CANCELLED', _("Annulée")

    class VisitorType(models.TextChoices):
        PROSPECT = 'PROSPECT', _("Prospect")
        STUDENT = 'STUDENT', _("Étudiant")
        PARENT = 'PARENT', _("Parent / tuteur")
        PARTNER = 'PARTNER', _("Partenaire")
        OTHER = 'OTHER', _("Autre")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=30, unique=True, db_index=True)
    contact = models.ForeignKey(
        Contact, on_delete=models.PROTECT, related_name='visits'
    )
    visitor_type = models.CharField(
        max_length=20, choices=VisitorType.choices, default=VisitorType.PROSPECT
    )
    reason = models.ForeignKey(
        VisitReason, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='visits'
    )
    request_description = models.TextField(blank=True)
    host_service = models.CharField(max_length=120, blank=True)
    host_person = models.CharField(max_length=120, blank=True)
    arrival_at = models.DateTimeField(default=timezone.now)
    departure_at = models.DateTimeField(null=True, blank=True)
    agent = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='handled_visits'
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.IN_PROGRESS
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'visits'
        ordering = ['-arrival_at']

    def __str__(self):
        return f"{self.reference} — {self.contact}"

    def save(self, *args, **kwargs):
        if not self.reference:
            self.reference = _next_reference(Visit, 'VIS')
        super().save(*args, **kwargs)

    @property
    def is_present(self):
        return self.status == self.Status.IN_PROGRESS and not self.departure_at


class Prospect(models.Model):
    class Status(models.TextChoices):
        NEW = 'NEW', _("Nouveau")
        TO_CONTACT = 'TO_CONTACT', _("À contacter")
        CONTACTED = 'CONTACTED', _("Contact établi")
        INFO_GIVEN = 'INFO_GIVEN', _("Renseignements fournis")
        FOLLOW_UP = 'FOLLOW_UP', _("Relance nécessaire")
        INTERESTED = 'INTERESTED', _("Intéressé")
        ENROLLING = 'ENROLLING', _("Inscription en cours")
        ENROLLED = 'ENROLLED', _("Inscrit")
        NOT_INTERESTED = 'NOT_INTERESTED', _("Non intéressé")
        UNREACHABLE = 'UNREACHABLE', _("Injoignable")
        ARCHIVED = 'ARCHIVED', _("Archivé")

    class Source(models.TextChoices):
        VISIT = 'VISIT', _("Visite au centre")
        CALL = 'CALL', _("Appel téléphonique")
        REFERRAL = 'REFERRAL', _("Recommandation")
        SOCIAL = 'SOCIAL', _("Réseaux sociaux")
        WEBSITE = 'WEBSITE', _("Site internet")
        OTHER = 'OTHER', _("Autre")

    class ContactMethod(models.TextChoices):
        PHONE = 'PHONE', _("Téléphone")
        EMAIL = 'EMAIL', _("Email")
        WHATSAPP = 'WHATSAPP', _("WhatsApp")
        VISIT = 'VISIT', _("Visite")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=30, unique=True, db_index=True)
    contact = models.ForeignKey(
        Contact, on_delete=models.PROTECT, related_name='prospects'
    )
    course = models.ForeignKey(
        Course, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='prospects'
    )
    domain = models.CharField(max_length=120, blank=True)
    level = models.CharField(max_length=120, blank=True)
    language_program = models.CharField(max_length=120, blank=True)
    desired_start = models.CharField(max_length=100, blank=True)
    preferred_contact = models.CharField(
        max_length=20, choices=ContactMethod.choices,
        default=ContactMethod.PHONE
    )
    source = models.CharField(
        max_length=20, choices=Source.choices, default=Source.VISIT
    )
    first_contact_at = models.DateField(default=timezone.localdate)
    agent = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='prospects'
    )
    interest_reason = models.TextField(blank=True)
    comments = models.TextField(blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.NEW
    )
    next_follow_up = models.DateField(null=True, blank=True)
    converted_student = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='converted_from_prospects'
    )
    converted_at = models.DateTimeField(null=True, blank=True)
    visit = models.ForeignKey(
        Visit, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='prospects'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'prospects'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.reference} — {self.contact}"

    def save(self, *args, **kwargs):
        if not self.reference:
            self.reference = _next_reference(Prospect, 'PRO')
        super().save(*args, **kwargs)

    @property
    def last_follow_up(self):
        return self.follow_ups.order_by('-occurred_at').first()

    @property
    def is_open(self):
        return self.status not in (
            Prospect.Status.ENROLLED,
            Prospect.Status.NOT_INTERESTED,
            Prospect.Status.ARCHIVED,
        )


class ProspectFollowUp(models.Model):
    class ContactType(models.TextChoices):
        CALL = 'CALL', _("Appel")
        MESSAGE = 'MESSAGE', _("Message")
        VISIT = 'VISIT', _("Visite")
        OTHER = 'OTHER', _("Autre")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    prospect = models.ForeignKey(
        Prospect, on_delete=models.CASCADE, related_name='follow_ups'
    )
    occurred_at = models.DateTimeField(default=timezone.now)
    contact_type = models.CharField(
        max_length=20, choices=ContactType.choices, default=ContactType.CALL
    )
    phone_used = models.CharField(max_length=30, blank=True)
    summary = models.TextField()
    info_given = models.TextField(blank=True)
    course = models.ForeignKey(
        Course, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='follow_ups'
    )
    outcome = models.CharField(max_length=200, blank=True)
    next_action = models.CharField(max_length=200, blank=True)
    next_follow_up = models.DateField(null=True, blank=True)
    agent = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='prospect_follow_ups'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'prospect_follow_ups'
        ordering = ['-occurred_at']


# ===========================================================================
# Pédagogie : modules, leçons, séances, ressources
# ===========================================================================


class Module(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name='modules'
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    order = models.PositiveIntegerField(default=0)
    planned_hours = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'modules'
        ordering = ['course', 'order', 'title']
        unique_together = ('course', 'title')

    def __str__(self):
        return f"{self.course.title} — {self.title}"


class Lesson(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    module = models.ForeignKey(
        Module, on_delete=models.CASCADE, related_name='lessons'
    )
    title = models.CharField(max_length=200)
    objectives = models.TextField(blank=True)
    order = models.PositiveIntegerField(default=0)
    planned_hours = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'lessons'
        ordering = ['module', 'order', 'title']
        unique_together = ('module', 'title')

    def __str__(self):
        return self.title


class SessionRecord(models.Model):
    """Séance planifiée puis réalisée (compte rendu pédagogique)."""

    class Status(models.TextChoices):
        PLANNED = 'PLANNED', _("Planifiée")
        COMPLETED = 'COMPLETED', _("Réalisée")
        CANCELLED = 'CANCELLED', _("Annulée")
        POSTPONED = 'POSTPONED', _("Reportée")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        CourseSession, on_delete=models.CASCADE, related_name='records'
    )
    module = models.ForeignKey(
        Module, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='session_records'
    )
    lesson = models.ForeignKey(
        Lesson, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='session_records'
    )
    date = models.DateField()
    planned_start = models.TimeField(null=True, blank=True)
    planned_end = models.TimeField(null=True, blank=True)
    actual_start = models.TimeField(null=True, blank=True)
    actual_end = models.TimeField(null=True, blank=True)
    topic = models.CharField(max_length=200, blank=True)
    objectives = models.TextField(blank=True)
    content_covered = models.TextField(blank=True)
    content_remaining = models.TextField(blank=True)
    next_content = models.TextField(blank=True)
    exercises_done = models.TextField(blank=True)
    difficulties = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    attendee_count = models.PositiveIntegerField(
        null=True, blank=True,
        help_text=_("Nombre d'apprenants présents relevé sur le cahier de texte"),
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PLANNED
    )
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='recorded_sessions'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'session_records'
        ordering = ['-date', '-planned_start']
        unique_together = ('session', 'date', 'planned_start')

    def __str__(self):
        return f"{self.session.course.title} — {self.date}"  # i18n-exempt: interpolation de données seule, aucun texte à traduire

    @staticmethod
    def _minutes(start, end):
        # Une durée n'est connue que si les deux horaires sont renseignés :
        # à défaut elle reste vide (None) plutôt que comptée comme zéro.
        if not start or not end:
            return None
        return max(
            (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute), 0
        )

    @property
    def planned_minutes(self):
        return self._minutes(self.planned_start, self.planned_end)

    @property
    def actual_minutes(self):
        return self._minutes(self.actual_start, self.actual_end)

    # -- Cahier de texte -------------------------------------------------
    @property
    def attendance_count(self):
        """Apprenants pointés présents ou en retard sur la feuille de présence."""
        return self.attendances.exclude(
            status=Attendance.Status.ABSENT
        ).count()

    @property
    def displayed_attendee_count(self):
        """Nombre d'apprenants du cahier de texte.

        Le relevé manuscrit saisi par le formateur fait foi ; à défaut, le
        nombre est déduit de la feuille de présence (annotation
        ``present_count`` quand la liste est annotée).
        """
        if self.attendee_count is not None:
            return self.attendee_count
        if hasattr(self, 'present_count'):
            return self.present_count
        return self.attendance_count

    @property
    def display_start(self):
        return self.actual_start or self.planned_start

    @property
    def display_end(self):
        return self.actual_end or self.planned_end

    @property
    def display_minutes(self):
        return (
            self.actual_minutes
            if self.actual_minutes is not None
            else self.planned_minutes
        )


class Resource(models.Model):
    class Kind(models.TextChoices):
        COURSE = 'COURSE', _("Support de cours")
        EXERCISE = 'EXERCISE', _("Exercice")
        HOMEWORK = 'HOMEWORK', _("Devoir")
        RESOURCE = 'RESOURCE', _("Ressource")

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', _("Brouillon")
        PUBLISHED = 'PUBLISHED', _("Publié")
        ARCHIVED = 'ARCHIVED', _("Archivé")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name='resources'
    )
    module = models.ForeignKey(
        Module, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='resources'
    )
    lesson = models.ForeignKey(
        Lesson, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='resources'
    )
    session = models.ForeignKey(
        CourseSession, on_delete=models.PROTECT, null=True, blank=True,
        related_name='resources',
        help_text=_("Groupe destinataire (facultatif)")
    )
    kind = models.CharField(
        max_length=20, choices=Kind.choices, default=Kind.COURSE
    )
    file = models.FileField(
        upload_to='private/resources/', null=True, blank=True,
        validators=[FileExtensionValidator(
            ['pdf', 'doc', 'docx', 'html', 'htm', 'ppt', 'pptx', 'xls', 'xlsx', 'zip']
        )]
    )
    html_content = models.TextField(
        blank=True, help_text=_("Contenu HTML optionnel (assaini à l'affichage)")
    )
    published_at = models.DateTimeField(null=True, blank=True)
    due_date = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    author = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='authored_resources'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'resources'
        ordering = ['-created_at']

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if self.status == self.Status.PUBLISHED and not self.published_at:
            self.published_at = timezone.now()
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = set(kwargs['update_fields']) | {
                    'published_at',
                }
        super().save(*args, **kwargs)

    @property
    def is_published(self):
        return self.status == self.Status.PUBLISHED


class ResourceFeedback(models.Model):
    """Retour d'un étudiant sur une ressource publiée par un formateur."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    resource = models.ForeignKey(
        Resource, on_delete=models.CASCADE, related_name='feedback'
    )
    student = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='resource_feedback'
    )
    rating = models.PositiveSmallIntegerField(
        null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        help_text=_("Note de 1 à 5")
    )
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'resource_feedback'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['resource', 'student'],
                name='unique_feedback_per_student_resource',
            )
        ]

    def __str__(self):
        return f"{self.student} → {self.resource}"


def student_doc_path(instance, filename):
    ext = filename.rsplit('.', 1)[-1].lower()
    code = instance.student.internal_code or str(instance.student_id)
    return f"private/students/{code}/{uuid.uuid4().hex}.{ext}"


class StudentDocument(models.Model):
    class DocType(models.TextChoices):
        IDENTITY = 'IDENTITY', _("Pièce d'identité")
        DIPLOMA = 'DIPLOMA', _("Diplôme")
        TRANSCRIPT = 'TRANSCRIPT', _("Relevé de notes")
        PHOTO = 'PHOTO', _("Photo d'identité")
        CERTIFICATE = 'CERTIFICATE', _("Certificat")
        OTHER = 'OTHER', _("Autre document")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='student_documents'
    )
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='documents'
    )
    doc_type = models.CharField(max_length=20, choices=DocType.choices)
    file = models.FileField(
        upload_to=student_doc_path,
        validators=[FileExtensionValidator(
            ['pdf', 'jpg', 'jpeg', 'png', 'doc', 'docx']
        )]
    )
    original_name = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=100, blank=True)
    size_bytes = models.PositiveIntegerField(default=0)
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='uploaded_student_documents'
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'student_documents'
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"{self.get_doc_type_display()} — {self.student}"


# ===========================================================================
# Comptabilité : caisses, catégories, opérations, clôtures
# ===========================================================================


class CashAccount(models.Model):
    class Kind(models.TextChoices):
        CASH = 'CASH', _("Caisse (espèces)")
        MOBILE_MONEY = 'MOBILE_MONEY', _("Mobile Money")
        BANK = 'BANK', _("Compte bancaire")

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', _("Actif")
        INACTIVE = 'INACTIVE', _("Inactif")
        ARCHIVED = 'ARCHIVED', _("Archivé")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.CASH)
    currency = models.CharField(max_length=5, default='XAF')
    opening_balance = models.IntegerField(default=0)
    active = models.BooleanField(default=True)
    description = models.TextField(blank=True)
    # Un découvert reste interdit tant que ce plafond vaut 0 : il ne se baisse
    # pas, il se lève compte par compte, par un super administrateur.
    overdraft_limit = models.PositiveIntegerField(default=0)
    archived_at = models.DateTimeField(null=True, blank=True)
    # Un compte archivé ne laisse pas un trou : le remplacement désigne la caisse
    # qui reprend la saisie, et l'écran le montre à qui consulte l'historique.
    replaced_by = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='remplacants'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'cash_accounts'
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def status(self):
        """État du compte, lu de ses deux marqueurs : rien n'est stocké deux fois."""
        if self.archived_at:
            return self.Status.ARCHIVED
        return self.Status.ACTIVE if self.active else self.Status.INACTIVE

    @property
    def writable(self):
        """Un compte archivé ne reçoit plus d'écriture : son solde est figé."""
        return self.status != self.Status.ARCHIVED

    @property
    def status_label(self):
        """Le libellé de l'état, tel que l'écran doit le montrer."""
        return self.Status(self.status).label

    def movement_totals(self, start=None, end=None, ignored=()):
        """Entrées et sorties validées de cette caisse, bornes incluses.

        `ignored` exclut des écritures déjà en base : une ligne que l'on modifie
        ou que l'on annule ne doit pas compter deux fois dans le calcul.
        """
        base = CashTransaction.objects.filter(
            status=CashTransaction.Status.VALIDATED
        )
        if ignored:
            base = base.exclude(id__in=list(ignored))
        if start:
            base = base.filter(occurred_at__date__gte=start)
        if end:
            base = base.filter(occurred_at__date__lte=end)
        incoming = base.filter(
            models.Q(tx_type=CashTransaction.Type.IN, account=self) |
            models.Q(tx_type=CashTransaction.Type.TRANSFER,
                     destination_account=self)
        ).aggregate(total=models.Sum('amount'))['total'] or 0
        outgoing = base.filter(
            models.Q(tx_type=CashTransaction.Type.OUT, account=self) |
            models.Q(tx_type=CashTransaction.Type.TRANSFER, account=self)
        ).aggregate(total=models.Sum('amount'))['total'] or 0
        return incoming, outgoing

    def balance_at(self, until_date=None):
        incoming, outgoing = self.movement_totals(end=until_date)
        return self.opening_balance + incoming - outgoing

    def balance_after(self, *, debited=0, credited=0, ignored=()):
        """Solde de la caisse une fois ce mouvement appliqué.

        Une caisse ne peut pas prêter l'argent qu'elle n'a pas : ce calcul sert
        de garde à toute écriture qui la débite — écran de caisse, annulation
        d'une entrée, reprise du journal.
        """
        incoming, outgoing = self.movement_totals(ignored=ignored)
        return self.opening_balance + incoming + credited - outgoing - debited

    def decouvert(self, *, debited=0, credited=0, ignored=()):
        """Le creux à combler si ce mouvement passait sous le plancher, sinon 0.

        Le plancher vaut −« découvert autorisé » : à 0, comme sur presque tous
        les comptes, la ligne ne descend jamais sous zéro. Une seule règle,
        appelée de l'écran, de l'annulation, de l'import et de `save()`.
        """
        projet = self.balance_after(debited=debited, credited=credited,
                                    ignored=ignored)
        return max(0, -self.overdraft_limit - projet)

    def disponible(self):
        """Ce que la caisse peut réellement débourser aujourd'hui."""
        return self.balance + self.overdraft_limit

    def totals(self):
        return self.movement_totals()

    @property
    def balance(self):
        return self.balance_at()


class TransactionCategory(models.Model):
    class Direction(models.TextChoices):
        IN = 'IN', _("Entrée")
        OUT = 'OUT', _("Sortie")
        TRANSFER = 'TRANSFER', _("Transfert")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    direction = models.CharField(max_length=10, choices=Direction.choices)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = 'transaction_categories'
        ordering = ['direction', 'name']
        unique_together = ('name', 'direction')

    def __str__(self):
        return f"{self.name} ({self.get_direction_display()})"  # i18n-exempt: nom stocké + libellé de choix déjà traduit


class CashTransaction(models.Model):
    class Type(models.TextChoices):
        IN = 'IN', _("Entrée")
        OUT = 'OUT', _("Sortie")
        TRANSFER = 'TRANSFER', _("Transfert")

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', _("En attente")
        VALIDATED = 'VALIDATED', _("Validée")
        CANCELLED = 'CANCELLED', _("Annulée")

    class Nature(models.TextChoices):
        NORMAL = 'NORMAL', _("Écriture ordinaire")
        ADJUSTMENT = 'ADJUSTMENT', _("Ajustement de solde")
        RESET = 'RESET', _("Réinitialisation")

    Method = Payment.Method

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=30, unique=True, db_index=True)
    tx_type = models.CharField(max_length=10, choices=Type.choices)
    category = models.ForeignKey(
        TransactionCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='transactions'
    )
    label = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    amount = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    currency = models.CharField(max_length=5, default='XAF')
    occurred_at = models.DateTimeField(default=timezone.now)
    account = models.ForeignKey(
        CashAccount, on_delete=models.PROTECT, related_name='transactions'
    )
    destination_account = models.ForeignKey(
        CashAccount, on_delete=models.PROTECT, null=True, blank=True,
        related_name='incoming_transfers'
    )
    method = models.CharField(
        max_length=20, choices=Payment.Method.choices,
        default=Payment.Method.CASH
    )
    counterparty = models.CharField(max_length=200, blank=True)
    receipt = models.FileField(
        upload_to='private/transactions/', blank=True,
        validators=[FileExtensionValidator(['pdf', 'jpg', 'jpeg', 'png'])]
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.VALIDATED
    )
    nature = models.CharField(
        max_length=12, choices=Nature.choices, default=Nature.NORMAL
    )
    # Une ligne corrigée ou régularisée reste en base : ce lien dit laquelle a
    # été remplacée, et l'écran peut montrer les deux côte à côte.
    replaces = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='replacements'
    )
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_transactions'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'cash_transactions'
        ordering = ['-occurred_at', '-created_at']
        indexes = [
            models.Index(fields=['account', 'status', 'occurred_at'],
                         name='idx_ecritures_par_compte'),
        ]

    def __str__(self):
        return f"{self.reference} — {self.label}"

    def save(self, *args, **kwargs):
        if not self.reference:
            self.reference = _next_reference(CashTransaction, 'TRX')
        self._verrou_solde()
        super().save(*args, **kwargs)

    def _effets(self):
        """Ce que cette écriture ajoute et retire, caisse par caisse.

        Une entrée ne touche que son compte ; un transfert retire d'un côté et
        ajoute de l'autre : la garde doit juger les deux.
        """
        if self.tx_type == self.Type.IN:
            return [(self.account, self.amount, 0)]
        if self.tx_type == self.Type.OUT:
            return [(self.account, 0, self.amount)]
        effets = [(self.account, 0, self.amount)]
        if self.destination_account_id:
            effets.append((self.destination_account, self.amount, 0))
        return effets

    def _verrou_solde(self):
        """Refuser ici, et pas seulement à l'écran, toute écriture à découvert.

        Un import, l'administration, le service d'ajustement ou un script
        passent tous par cette porte : le solde d'une caisse ne descend jamais
        sous son plancher, sauf découvert explicitement autorisé sur le compte.
        Le brouillon reste libre — il ne compte pas en caisse.
        """
        if self.status != self.Status.VALIDATED:
            return
        if self.account_id is None:
            # Une écriture sans compte n'est pas une écriture en difficulté :
            # c'est le champ obligatoire qui doit le dire, pas le solde.
            return
        ignorees = ([self.pk] if self.pk and
                    CashTransaction.objects.filter(pk=self.pk).exists() else [])
        for caisse, credite, debite in self._effets():
            if not debite:
                # Une recette ne peut pas creuser un trou : elle doit passer,
                # même sur un compte déjà en difficulté, qu'elle contribue à
                # combler.
                continue
            creux = caisse.decouvert(credited=credite, debited=debite,
                                     ignored=ignorees)
            if creux:
                raise ValidationError(_(
                    'Solde insuffisant sur « %(caisse)s » : cette écriture laisserait un découvert de %(creux)s %(devise)s (découvert autorisé : %(plafond)s). Enregistrez d’abord la recette qui alimente ce compte.') % {
                        'caisse': caisse.name,
                        'creux': f'{creux:,}'.replace(',', ' '),
                        'devise': caisse.currency,
                        'plafond': f'{caisse.overdraft_limit:,}'.replace(',', ' '),
                    })

    def clean(self):
        """Les contrôles du modèle valent aussi pour `full_clean()`."""
        super().clean()
        try:
            self._verrou_solde()
        except ValidationError as erreur:
            raise ValidationError({'amount': erreur.messages})
        if (self.tx_type == self.Type.TRANSFER and self.destination_account_id and
                self.destination_account_id == self.account_id):
            raise ValidationError({
                'destination_account': _("Un transfert doit changer de compte.")})

    @property
    def signed_amount(self):
        if self.status != self.Status.VALIDATED:
            return 0
        if self.tx_type == self.Type.IN:
            return self.amount
        if self.tx_type == self.Type.OUT:
            return -self.amount
        return 0


class CashClosure(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(
        CashAccount, on_delete=models.CASCADE, related_name='closures'
    )
    date = models.DateField(default=timezone.localdate)
    opening_balance = models.IntegerField(default=0)
    theoretical_balance = models.IntegerField(default=0)
    counted_amount = models.IntegerField(default=0)
    difference = models.IntegerField(default=0)
    note = models.TextField(blank=True)
    closed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='cash_closures'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'cash_closures'
        ordering = ['-date', 'account']
        unique_together = ('account', 'date')

    def __str__(self):
        return f"{self.account} — {self.date}"  # i18n-exempt: interpolation de données seule, aucun texte à traduire
