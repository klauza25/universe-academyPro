"""Importer le journal de caisse « Contrôles Mensuels » dans les écritures de l'app.

    python manage.py importer_feuille                     # aperçu, rien n'est écrit
    python manage.py importer_feuille --details 40        # plus de lignes detaillees
    python manage.py importer_feuille --ecrire            # après copie de db.sqlite3 dans backups/

Sans ``--ecrire``, la commande se contente de dire ce qui manque. Les lignes déjà
posées par l'import des classeurs ne sont jamais rejouees : elles portent une autre
marque et le rapprochement se fait par dossier, montant et mois solde.
"""
from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import feuille_import
from core.models import (CashAccount, CashTransaction, Payment,
                         TransactionCategory, User)

DEFAULT_CLASSEUR = 'feuille_source.xlsx'


class Command(BaseCommand):
    help = 'Importer le journal de caisse de la feuille dans les écritures de l’application.'

    def add_arguments(self, parser):
        parser.add_argument('--classeur', default=DEFAULT_CLASSEUR,
                            help='Nom du fichier dans docs/donnees')
        parser.add_argument('--agent', default='secretaire@univers.academy',
                            help='Compte rattache aux ecritures')
        parser.add_argument('--caisse', default='Caisse principale',
                            help='Nom de la caisse de destination')
        parser.add_argument('--details', type=int, default=14,
                            help='Nombre de lignes detaillees affichees')
        parser.add_argument('--ecrire', action='store_true',
                            help='Ecrire en base (sans cette option, simple preview)')

    def handle(self, *args, **options):
        chemin = self._chemin(options['classeur'])
        lignes = feuille_import.lire(chemin)
        plan = feuille_import.reconcilier(lignes)
        feuille_import.decrire(plan, self.stdout, self.style)
        self.stdout.write(f'\n{len(lignes)} ligne(s) lue(s) dans {chemin.name}.')
        if not options['ecrire']:
            self.stdout.write(self.style.WARNING(
                'Prévisualisation : rien n’a été écrit. Sauvegardez db.sqlite3 dans '
                'backups/, puis relancez avec --ecrire.'))
            return
        self._ecrire(plan, options)

    # ------------------------------------------------------------------
    @staticmethod
    def _chemin(classeur: str) -> Path:
        """Le classeur, résolu depuis la racine du projet et non du cwd.

        La synchronisation peut passer un chemin absolu ; un chemin relatif
        reste cherché dans ``docs/donnees``. Cela évite l'échec « classeur
        introuvable » quand le processus web n'a pas le projet pour répertoire
        de travail, comme sur PythonAnywhere.
        """
        chemin = Path(classeur)
        if not chemin.is_absolute():
            chemin = Path(settings.BASE_DIR) / 'docs' / 'donnees' / chemin
        if not chemin.exists():
            raise CommandError(f'classeur introuvable : {chemin}')
        return chemin

    # ------------------------------------------------------------------
    def _ecrire(self, plan, options) -> None:
        agent = User.objects.filter(email=options['agent']).first()
        caisse = CashAccount.objects.filter(name=options['caisse']).first()
        if not caisse:
            raise CommandError(f'caisse introuvable : {options["caisse"]}')
        categories = {t.name: t for t in TransactionCategory.objects.all()}

        ecrits = feuille_import.ecrire(plan, agent, caisse, categories)
        self.stdout.write(self.style.SUCCESS(
            f'Écrit : {ecrits.paiements} paiement(s) étudiant(s), '
            f'{ecrits.entrees} entrée(s) et {ecrits.sorties} sortie(s) de caisse, '
            f'{ecrits.periodes} mois complété(s) — '
            f'{self._fcfa(ecrits.montant)}.'))
        if ecrits.futures:
            self.stdout.write(self.style.WARNING(
                f'{ecrits.futures} ligne(s) pointée(s) sur un mois à venir : '
                'écriture(s) ramenée(s) au jour de l’import. Le mois réglé '
                'reste celui du classeur, une caisse ne se date pas dans '
                'l’avenir.'))

    @staticmethod
    def _fcfa(montant: int) -> str:
        return f'{montant:,} FCFA'.replace(',', ' ')
