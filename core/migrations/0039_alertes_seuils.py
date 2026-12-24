from django.db import migrations, models


SEUILS = [
    (
        'impayes_mois_courant',
        "Étudiants actifs n'ayant pas payé le mois en cours",
        0,
        'NOMBRE',
        'student-list',
    ),
    (
        'salaires_impayes',
        'Salaires des formateurs impayés (montant estimé non réglé)',
        0,
        'MONTANT',
        'trainer-salaries',
    ),
    (
        'inscriptions_attente',
        'Inscriptions en attente de validation',
        0,
        'NOMBRE',
        'student-list',
    ),
    (
        'demandes_acces',
        "Demandes d'accès à approuver",
        0,
        'NOMBRE',
        'access-requests',
    ),
    (
        'bourses_attente',
        'Candidatures de bourse à instruire',
        0,
        'NOMBRE',
        'scholarship-review-list',
    ),
    (
        'reinitialisations_attente',
        'Réinitialisations de mot de passe à vérifier',
        0,
        'NOMBRE',
        'password-reset-requests',
    ),
    (
        'ecritures_brouillon',
        'Écritures de caisse en brouillon',
        0,
        'NOMBRE',
        'journal',
    ),
    (
        'retards_formateurs',
        'Retards de formateurs enregistrés ce mois',
        0,
        'NOMBRE',
        'trainer-checkin',
    ),
    (
        'comptes_negatifs',
        'Comptes de caisse à solde négatif',
        0,
        'NOMBRE',
        'accounts',
    ),
]


def seed_seuils(apps, schema_editor):
    AlertThreshold = apps.get_model('core', 'AlertThreshold')
    for key, label, seuil, unite, link_name in SEUILS:
        AlertThreshold.objects.get_or_create(
            key=key,
            defaults={
                'label': label,
                'seuil': seuil,
                'unite': unite,
                'link_name': link_name,
                'active': True,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0038_subscriptiongate'),
    ]

    operations = [
        migrations.CreateModel(
            name='AlertThreshold',
            fields=[
                ('id', models.BigAutoField(auto_created=True,
                 primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=60, unique=True)),
                ('label', models.CharField(max_length=200)),
                ('seuil', models.PositiveIntegerField(default=0)),
                ('unite', models.CharField(
                    choices=[('NOMBRE', 'Nombre'), ('MONTANT', 'Montant (FCFA)')],
                    default='NOMBRE', max_length=20)),
                ('active', models.BooleanField(default=True)),
                ('link_name', models.CharField(blank=True, max_length=120)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': "Seuil d'alerte",
                'ordering': ['label'],
                'db_table': 'alert_thresholds',
            },
        ),
        migrations.CreateModel(
            name='AlertState',
            fields=[
                ('id', models.BigAutoField(auto_created=True,
                 primary_key=True, serialize=False, verbose_name='ID')),
                ('en_alerte', models.BooleanField(default=False)),
                ('valeur', models.PositiveIntegerField(default=0)),
                ('depuis', models.DateTimeField(blank=True, null=True)),
                ('derniere_notification', models.DateTimeField(blank=True, null=True)),
                ('resolue_le', models.DateTimeField(blank=True, null=True)),
                ('threshold', models.OneToOneField(
                    on_delete=models.CASCADE, related_name='etat',
                    to='core.alertthreshold')),
            ],
            options={'db_table': 'alert_states'},
        ),
        migrations.RunPython(seed_seuils, migrations.RunPython.noop),
    ]
