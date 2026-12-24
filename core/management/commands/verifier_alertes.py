from django.core.management.base import BaseCommand

from core.alertes import evaluer_alertes


class Command(BaseCommand):
    help = "Évalue les seuils d'alerte et notifie les responsables si dépassés."

    def handle(self, *args, **options):
        actives = evaluer_alertes()
        for item in actives:
            self.stdout.write(
                f"{item['threshold'].key}: {item['valeur']} > "
                f"{item['threshold'].seuil}"
            )
        self.stdout.write(self.style.SUCCESS(
            f"{len(actives)} alerte(s) active(s)."
        ))
