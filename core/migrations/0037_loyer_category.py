from django.db import migrations


def ajouter_loyer(apps, schema_editor):
    TransactionCategory = apps.get_model('core', 'TransactionCategory')
    TransactionCategory.objects.get_or_create(
        name='Loyer', direction='OUT', defaults={'active': True}
    )


class Migration(migrations.Migration):
    dependencies = [('core', '0036_coursesession_end_time_coursesession_start_time_and_more')]
    operations = [migrations.RunPython(ajouter_loyer, migrations.RunPython.noop)]
