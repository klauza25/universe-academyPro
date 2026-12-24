"""Importer le journal de caisse directement depuis un Google Sheet.

    python manage.py importer_sheet                                    # aperçu, rien n'est écrit
    python manage.py importer_sheet --feuille <ID> --onglet <nom>      # cible une feuille précise
    python manage.py importer_sheet --ecrire                         # après copie de db.sqlite3 dans backups/

Sans ``--ecrire``, la commande se contente de dire ce qui manque.
Les lignes déjà posées par un import précédent ne sont jamais rejouées :
elles portent la même marque et le rapprochement se fait par dossier,
montant et mois solde.

La lecture passe par l'API Google Sheets (compte de service), ce qui
contourne le problème d'un onglet absent ou renommé dans l'export .xlsx :
l'onglet est lu tel quel, classé et importé.
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from core import feuille_import, google_sheets
from core.models import CashAccount, TransactionCategory, User

DEFAULT_ONGLET = feuille_import.ONGLET
DEFAULT_AGENT = 'secretaire@univers.academy'
DEFAULT_CAISSE = 'Caisse principale'


class Command(BaseCommand):
    help = 'Importer le journal de caisse directement depuis un Google Sheet.'

    def add_arguments(self, parser):
        parser.add_argument('--feuille', default=None,
                            help='Identifiant Google Sheets (défaut : '
                                 'la feuille d\'opérations configurée)')
        parser.add_argument('--onglet', default=DEFAULT_ONGLET,
                            help=f'Nom de l\'onglet à lire '
                                 f'(défaut : {DEFAULT_ONGLET})')
        parser.add_argument('--credentials', default=None,
                            help='JSON du compte de service (défaut : '
                                 '~/.config/academy/service-account.json)')
        parser.add_argument('--agent', default=DEFAULT_AGENT,
                            help='Compte rattaché aux écritures')
        parser.add_argument('--caisse', default=DEFAULT_CAISSE,
                            help='Nom de la caisse de destination')
        parser.add_argument('--details', type=int, default=14,
                            help='Nombre de lignes détaillées affichées')
        parser.add_argument('--ecrire', action='store_true',
                            help='Écrire en base (sans cette option, '
                                 'simple prévisualisation)')

    def handle(self, *args, **options):
        feuille_id = options['feuille'] or \
            google_sheets.FEUILLES_PAR_DEFAUT[1]
        onglet = options['onglet']
        self.stdout.write(self.style.MIGRATE_HEADING(
            f'\nLecture de l\'onglet « {onglet} » de la feuille {feuille_id}'))

        try:
            valeurs = google_sheets.lire_onglet(
                feuille_id, onglet, options['credentials'])
        except google_sheets.AccesRefuse as refus:
            raise CommandError(
                f'Feuille {feuille_id} / onglet {onglet} inaccessible.\n{refus}\n'
                'Détail du partage : la feuille doit être partagée avec le '
                'client_email du compte de service, et les API Sheets '
                'activées dans son projet.'
            ) from refus
        if not valeurs:
            raise CommandError(
                f'Aucune valeur lue dans l\'onglet « {onglet} » de '
                f'la feuille {feuille_id}.'
            )

        lignes = feuille_import.lire_valeurs(valeurs)
        self.stdout.write(f'  {len(lignes)} ligne(s) lue(s) dans '
                          f'l\'onglet « {onglet} ».')
        plan = feuille_import.reconcilier(lignes)
        feuille_import.decrire(plan, self.stdout, self.style)
        self.stdout.write(f'\n{len(lignes)} ligne(s) lue(s) au total.')

        if not options['ecrire']:
            self.stdout.write(self.style.WARNING(
                'Prévisualisation : rien n’a été écrit. Sauvegardez '
                'db.sqlite3 dans backups/, puis relancez avec --ecrire.'))
            return

        self._ecrire(plan, options)

    # ------------------------------------------------------------------
    def _ecrire(self, plan, options) -> None:
        agent = User.objects.filter(email=options['agent']).first()
        caisse = CashAccount.objects.filter(name=options['caisse']).first()
        if not caisse:
            raise CommandError(f'caisse introuvable : {options["caisse"]}')
        categories = {t.name: t for t in TransactionCategory.objects.all()}

        # Le lot entier se juge avant d'écrire : une caisse qui finirait sous
        # zéro signale un mauvais choix de caisse, et l'import n'invente pas
        # de recette pour le boucher.
        solde_apres = feuille_import.solde_apres_ecriture(caisse, plan)
        if solde_apres < 0:
            raise CommandError(
                f'écriture refusée : « {caisse.name} » finirait à '
                f'{self._fcfa(solde_apres)} après '
                f'{self._fcfa(plan.montant_sorties)} de sorties pour '
                f'{self._fcfa(plan.montant_recettes)} d\'entrées. Choisissez '
                'la caisse réellement débitée (--caisse) ou enregistrez '
                'd\'abord la recette qui alimente ce portefeuille.')

        ecrits = feuille_import.ecrire(plan, agent, caisse, categories)
        self.stdout.write(self.style.SUCCESS(
            f'Écrit : {ecrits.paiements} paiement(s) étudiant(s), '
            f'{ecrits.entrees} entrée(s) et {ecrits.sorties} sortie(s) de '
            f'caisse, {ecrits.periodes} mois complété(s) — '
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
