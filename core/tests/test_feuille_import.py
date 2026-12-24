"""Rapprochement du journal de caisse « Contrôles Mensuels » avec les écritures.

Le journal est la source de vérité de la caisse. Les tests vérifient que la
réconciliation ne réinvente pas l'histoire : une ligne de scolarité retrouve son
dossier, un mois déjà soldé ne se rejoue pas, un payeur sans compte devient une
simple opération de caisse, et une sortie de caisse porte la bonne catégorie.
"""
import datetime as dt
import os
import tempfile
from io import StringIO
from pathlib import Path

import openpyxl

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from core import feuille_import
from core.feuille_import import Ligne, MARQUE_FEUILLE, lignes_deja_ecrites, lire, reconcilier
from core.management.commands.importer_feuille import Command as ImporterFeuille
from core.models import CashAccount, CashTransaction, Payment, TransactionCategory
from core.tests.base import BusinessTestBase


def ligne(**champs) -> Ligne:
    base = dict(rang=5, date=dt.datetime(2026, 3, 4), operation='entree',
                libelle='Frais Mensuel', intitule='Frais Mensuel Etudiant',
                mois='Mars', annee=2026, montant=25000, commentaire='',
                nom='', formation='')
    base.update(champs)
    return Ligne(**base)


class CheminDuClasseurTests(SimpleTestCase):
    """Le journal ne dépend pas du répertoire de travail du processus.

    Sur PythonAnywhere, le processus web peut être lancé depuis le dossier
    personnel et non depuis la racine du projet : un chemin relatif construit
    depuis ``docs/donnees`` échouait alors que le fichier venait d'être
    téléchargé.
    """

    def test_un_chemin_relatif_part_de_la_racine_du_projet(self):
        with tempfile.TemporaryDirectory() as base, \
                tempfile.TemporaryDirectory() as ailleurs:
            fichier = Path(base) / 'docs' / 'donnees' / 'import_test' / 'journal.xlsx'
            fichier.parent.mkdir(parents=True)
            fichier.write_bytes(b'x')
            ancien = os.getcwd()
            os.chdir(ailleurs)
            try:
                with override_settings(BASE_DIR=base):
                    chemin = ImporterFeuille._chemin('import_test/journal.xlsx')
            finally:
                os.chdir(ancien)
            self.assertEqual(chemin, fichier)

    def test_un_chemin_absolu_est_utilise_tel_quel(self):
        with tempfile.TemporaryDirectory() as dossier:
            fichier = Path(dossier) / 'journal.xlsx'
            fichier.write_bytes(b'x')
            self.assertEqual(ImporterFeuille._chemin(str(fichier)), fichier)


class LectureDuJournalTests(BusinessTestBase):
    def _ecrire_classeur(self, rangees) -> Path:
        fichier = openpyxl.Workbook()
        feuille = fichier.active
        feuille.title = feuille_import.ONGLET
        feuille.append(['v', '', 'ENREGISTREMENT DES OPERATIONS', '', '', '', '', '', '', ''])
        for _ in range(3):
            feuille.append([''] * 10)
        feuille.append(['Date', 'Opération', 'Libellé', 'Intitulé', 'Mois payé',
                        "De l'année", 'Montant', 'Commentaires', 'Noms & Prénoms',
                        'Formation'])
        for rangee in rangees:
            feuille.append(rangee)
        chemin = Path(self._media_dir) / 'journal.xlsx'
        fichier.save(chemin)
        return chemin

    def test_le_classeur_se_lit_sans_reinventer_les_lignes_vides(self):
        chemin = self._ecrire_classeur([
            [dt.datetime(2026, 3, 4), 'Entrée', 'Frais Mensuel', 'Frais Mensuel Etudiant',
             'Mars', 2026, 25000, '', 'Paul PAUL', 'Anglais'],
            ['', '', '', '', '', 2025, '', '', '', ''],
            [dt.datetime(2026, 3, 5), '', 'Charges', 'Loyer', '', 2026, 90000, '', '', ''],
        ])
        lignes = lire(chemin)
        self.assertEqual(len(lignes), 2, 'une ligne sans montant ne doit pas être retenue')
        entree, sortie = lignes
        self.assertEqual(entree.genre, 'scolarite')
        self.assertEqual(sortie.genre, 'depense',
                         'sans colonne d’opération, le libellé dit le sens')
        self.assertEqual(sortie.categorie, 'Loyer')

    def test_une_ligne_sans_date_prolonge_la_precedente(self):
        chemin = self._ecrire_classeur([
            [dt.datetime(2026, 7, 17), 'Sortie', 'Charges', 'Transport du Personnel',
             '', 2026, 2000, 'recup des attestations', '', ''],
            ['', 'Sortie', 'Autres', 'Transport du Personnel',
             '', 2026, 2000, "recup de l'AVI", '', ''],
        ])
        premiere, suite = lire(chemin)
        self.assertEqual(suite.date, premiere.date,
                         'le jour non répété est celui de la ligne du dessus')

    def test_la_commande_redate_les_ecritures_sans_date_du_classeur(self):
        chemin = self._ecrire_classeur([
            [dt.datetime(2026, 7, 17), 'Sortie', 'Charges', 'Loyer',
             '', 2026, 2000, '', '', ''],
            [dt.datetime(2026, 7, 18), 'Entrée', 'Frais Mensuel',
             'Frais Mensuel Etudiant', '', 2026, 2000, '', 'Paul PAUL', 'Anglais'],
        ])
        CashTransaction.objects.create(
            tx_type=CashTransaction.Type.IN, amount=2000,
            category=self.income_category, account=self.cash,
            occurred_at=timezone.make_aware(dt.datetime(2026, 7, 1, 12)),
            status=CashTransaction.Status.VALIDATED,
        )
        ecriture = CashTransaction.objects.create(
            tx_type=CashTransaction.Type.OUT, amount=2000,
            category=self.expense_category, account=self.cash,
            occurred_at=timezone.make_aware(dt.datetime(2026, 11, 3, 12)),
            status=CashTransaction.Status.VALIDATED,
            note=f'{MARQUE_FEUILLE} : ligne 6',
        )
        entree = CashTransaction.objects.create(
            tx_type=CashTransaction.Type.IN, amount=2000,
            category=self.income_category, account=self.cash,
            occurred_at=timezone.make_aware(dt.datetime(2026, 11, 3, 12)),
            status=CashTransaction.Status.VALIDATED,
            note=f'{MARQUE_FEUILLE} : ligne 7',
        )
        payement = Payment.objects.create(
            enrollment=self.enrollment, amount=2000, method=Payment.Method.CASH,
            status=Payment.Status.COMPLETED, recorded_by=self.assistant,
            transaction=entree,
            paid_at=timezone.make_aware(dt.datetime(2026, 11, 3, 12)),
        )
        call_command('corriger_dates_feuille', classeur=str(chemin),
                     ecrire=True, stdout=StringIO())
        ecriture.refresh_from_db()
        entree.refresh_from_db()
        payement.refresh_from_db()
        self.assertEqual(ecriture.occurred_at.date(), dt.date(2026, 7, 17))
        self.assertEqual(entree.occurred_at.date(), dt.date(2026, 7, 18))
        self.assertEqual(payement.paid_at.date(), dt.date(2026, 7, 18))

    def test_un_classeur_sans_onglet_journal_est_refuse(self):
        fichier = openpyxl.Workbook()
        chemin = Path(self._media_dir) / 'sans_journal.xlsx'
        fichier.save(chemin)
        with self.assertRaises(ValueError):
            lire(chemin)


class ClassificationTests(BusinessTestBase):
    def test_chaque_genre_de_ligne_sa_categorie(self):
        cases = [
            (ligne(libelle='Inscription'), 'Paiements des étudiants'),
            (ligne(libelle='Frais de Bourse'), 'Subventions et dons'),
            (ligne(libelle='Frais d’Agence'), 'Autres recettes'),
            (ligne(operation='sortie', libelle='Charges', intitule='Salaire du Personnel'),
             'Salaires'),
            (ligne(operation='sortie', libelle='Charges', intitule='Avance sur Salaire'),
             'Avances sur salaire'),
            (ligne(operation='sortie', libelle='Charges', intitule='Fourniture de Bureau'),
             'Fournitures et consommables'),
            (ligne(operation='sortie', libelle='Charges', intitule='Maroc'),
             'Déplacements et missions'),
            (ligne(operation='sortie', libelle='Autres', intitule='Pourboire'),
             'Autres dépenses'),
        ]
        for exemple, attendue in cases:
            self.assertEqual(exemple.categorie, attendue, exemple.libelle)

    def test_le_mois_solde_se_lit_dans_la_colonne(self):
        self.assertEqual(ligne(mois='Octobre', annee=2025).cle_periode(), (2025, 10))
        self.assertIsNone(ligne(mois='Inscription').cle_periode(),
                          'une inscription ne solde aucun mois')
        self.assertIsNone(ligne(mois='Mars', annee=None).cle_periode(),
                          'sans année, le mois ne veut rien dire')


class ReconciliationTests(BusinessTestBase):
    nom_etudiant = ''

    def setUp(self):
        super().setUp()
        self.nom_etudiant = self.etudiant.get_full_name()

    def test_une_ligne_de_scolarite_retrouve_son_dossier(self):
        plan = reconcilier([ligne(nom=self.nom_etudiant,
                                  formation=self.session.course.title)])
        self.assertEqual(len(plan.paiements), 1)
        dossier, ___, periode = plan.paiements[0]
        self.assertEqual(dossier, self.enrollment)
        self.assertEqual(periode, (2026, 3))

    def test_un_mois_deja_solde_ne_se_rejoue_pas(self):
        Payment.objects.create(enrollment=self.enrollment, amount=25000,
                               method=Payment.Method.CASH, motif=Payment.Motif.MONTHLY,
                               period_year=2026, period_month=3,
                               recorded_by=self.assistant, status=Payment.Status.COMPLETED)
        plan = reconcilier([ligne(nom=self.nom_etudiant,
                                  formation=self.session.course.title)])
        self.assertEqual(plan.paiements, [])
        self.assertEqual(len(plan.deja_poses), 1)

    def test_un_payeur_sans_compte_devient_une_operation_de_caisse(self):
        plan = reconcilier([ligne(nom='Zoroastre INTROUVABLE', montant=30000)])
        self.assertEqual(plan.paiements, [])
        self.assertEqual(len(plan.sans_dossier), 1)
        categorie, cible, ___ = plan.operations[0]
        self.assertEqual(categorie, 'Paiements des étudiants')
        self.assertEqual(cible.nom, 'Zoroastre INTROUVABLE')

    def test_un_homonyme_ne_raviene_pas_un_dossier(self):
        doublon = type(self.etudiant).objects.create(
            email='homonyme@univers.academy', first_name=self.etudiant.first_name,
            last_name='KANY', is_active=True)
        doublon.roles.add(self.roles['ETUDIANT'])
        plan = reconcilier([ligne(nom=self.etudiant.first_name)])
        self.assertEqual(plan.paiements, [],
                         'un prénom porté par deux comptes ne désigne personne')
        self.assertTrue(any('égalité' in motif for motif, ___, ___ in plan.ecarts))

    def test_une_sortie_de_caisse_est_prepour_ecrire(self):
        plan = reconcilier([ligne(operation='sortie', libelle='Charges', intitule='Loyer',
                                  montant=180000, mois='', annee=2026)])
        self.assertEqual(len(plan.operations), 1)
        categorie, ___, ____ = plan.operations[0]
        self.assertEqual(categorie, 'Loyer')
        self.assertEqual(plan.sorties[0][1].montant, 180000)

    def test_un_paiement_une_fois_par_dossier_et_par_mois(self):
        plan = reconcilier([
            ligne(nom=self.nom_etudiant, formation=self.session.course.title),
            ligne(rang=6, nom=self.nom_etudiant, mois='Avril',
                  formation=self.session.course.title),
        ])
        self.assertEqual(len(plan.paiements), 2)
        self.assertEqual({p[2] for p in plan.paiements}, {(2026, 3), (2026, 4)})

    def test_deux_lignes_du_meme_mois_ne_donnent_qu_un_encaissement(self):
        plan = reconcilier([
            ligne(nom=self.nom_etudiant, formation=self.session.course.title),
            ligne(rang=6, nom=self.nom_etudiant, montant=20000,
                  formation=self.session.course.title),
        ])
        self.assertEqual(len(plan.paiements), 1, 'le mois déjà retenu ne se rejoue pas')
        self.assertIn('mois réglé deux fois au journal',
                      [motif for motif, ___, ___ in plan.ecarts])

    def test_un_mois_deja_paye_a_un_autre_montant_est_signale_sans_toucher(self):
        posé = Payment.objects.create(enrollment=self.enrollment, amount=20000,
                                      method=Payment.Method.CASH,
                                      motif=Payment.Motif.MONTHLY, period_year=2026,
                                      period_month=3, recorded_by=self.assistant,
                                      status=Payment.Status.COMPLETED)
        plan = reconcilier([ligne(nom=self.nom_etudiant,
                                  formation=self.session.course.title)])
        self.assertEqual(plan.paiements, [])
        self.assertEqual(Payment.objects.get(pk=posé.pk).amount, 20000,
                         'un tarif payé ne se retouche pas')
        self.assertIn('mois déjà réglé à un autre montant',
                      [motif for motif, ___, ___ in plan.ecarts])

    def test_relancer_la_vague_ne_double_rien(self):
        exemple = ligne(rang=412, nom='Zoroastre INTROUVABLE', montant=30000)
        self.assertEqual(len(reconcilier([exemple]).operations), 1)
        CashTransaction.objects.create(
            tx_type=CashTransaction.Type.IN,
            category=TransactionCategory.objects.get(name='Paiements des étudiants'),
            label='Frais Mensuel — Frais Mensuel Etudiant', amount=30000,
            account=CashAccount.objects.first(),
            status=CashTransaction.Status.VALIDATED,
            note=f'{MARQUE_FEUILLE} : ligne 412',
        )
        self.assertIn(412, lignes_deja_ecrites())
        self.assertEqual(reconcilier([exemple]).operations, [],
                         'la ligne déjà écrite du journal ne se rejoue pas')


    def test_une_vente_de_livres_n_est_pas_un_paiement_d_etudiant(self):
        encaissement = CashTransaction.objects.create(
            tx_type=CashTransaction.Type.IN, amount=5000,
            category=self.income_category, account=self.cash,
            occurred_at=timezone.make_aware(dt.datetime(2026, 3, 4, 12)),
            status=CashTransaction.Status.VALIDATED,
            counterparty=self.nom_etudiant,
        )
        Payment.objects.create(
            enrollment=self.enrollment, amount=5000, method=Payment.Method.CASH,
            status=Payment.Status.COMPLETED, recorded_by=self.assistant,
            transaction=encaissement,
        )
        vente = ligne(rang=600, libelle='Vente Livres', intitule='Livre Anglais',
                      montant=5000, nom='')
        self.assertEqual(reconcilier([vente]).operations,
                         [('Autres recettes', vente, None)],
                         'même jour et même montant ne prouvent pas le même encaissement')

    def test_une_recette_au_nom_du_payeur_deja_en_base_ne_se_rejoue_pas(self):
        encaissement = CashTransaction.objects.create(
            tx_type=CashTransaction.Type.IN, amount=5000,
            category=self.income_category, account=self.cash,
            occurred_at=timezone.make_aware(dt.datetime(2026, 3, 4, 12)),
            status=CashTransaction.Status.VALIDATED,
            counterparty=self.nom_etudiant,
        )
        Payment.objects.create(
            enrollment=self.enrollment, amount=5000, method=Payment.Method.CASH,
            status=Payment.Status.COMPLETED, recorded_by=self.assistant,
            transaction=encaissement,
        )
        doublon = ligne(rang=601, libelle='Frais d’Agence', montant=5000,
                        nom=self.nom_etudiant)
        self.assertEqual(reconcilier([doublon]).operations, [])


class InstantEcritureTests(BusinessTestBase):
    """Une ligne du classeur ne date jamais une écriture dans l'avenir.

    Le classeur pré-remplit les mois à venir ; l'argent, lui, ne peut pas être
    en caisse avant d'être reçu. Le jour de la ligne est donc ramené au jour de
    l'import, et le mois couvert reste porté par la période du paiement.
    """

    def test_une_ligne_ancienne_garde_sa_date(self):
        instant = feuille_import.instant_de(
            ligne(date=dt.datetime(2026, 3, 4)), aujourd_hui=dt.date(2026, 11, 5))
        self.assertEqual(instant.date(), dt.date(2026, 3, 4))
        self.assertEqual((instant.hour, instant.minute), (12, 0))

    def test_une_ligne_pointee_dans_le_futur_est_datee_du_jour(self):
        instant = feuille_import.instant_de(
            ligne(date=dt.datetime(2027, 4, 1)), aujourd_hui=dt.date(2026, 11, 5))
        self.assertEqual(instant.date(), dt.date(2026, 11, 5))
        self.assertEqual((instant.hour, instant.minute), (12, 0))

    def test_sans_date_la_ligne_prend_le_jour_de_l_import(self):
        instant = feuille_import.instant_de(
            ligne(date=None), aujourd_hui=dt.date(2026, 11, 5))
        self.assertEqual(instant.date(), dt.date(2026, 11, 5))
        self.assertEqual(timezone.localtime(instant).date(), dt.date(2026, 11, 5))


class SoldeApresImportTests(BusinessTestBase):
    """Le journal ne s'écrit pas sur une caisse qui n'a pas de quoi le supporter.

    Deux sorties « mois d'octobre » payées par Mobile Money sans recette
    correspondante avaient laissé ce portefeuille à −100 100 FCFA : le lot entier
    se juge donc avant l'écriture, et un mauvais choix de caisse se refuse plutôt
    que de créer un découvert.
    """

    def entree(self, montant=150000, rang=70):
        return ligne(rang=rang, operation='entree', nom='Zoroastre INTROUVABLE',
                     montant=montant)

    def sortie(self, montant=100000, rang=71):
        return ligne(rang=rang, operation='sortie', libelle='Charges',
                     intitule='Salaire du Personnel', montant=montant,
                     mois='', annee=2026)

    def solde(self, *lignes):
        return feuille_import.solde_apres_ecriture(self.cash, reconcilier(list(lignes)))

    def test_une_sortie_sans_recette_porterait_la_caisse_sous_zero(self):
        plan = reconcilier([self.sortie()])
        self.assertEqual(plan.montant_sorties, 100000)
        self.assertEqual(plan.montant_recettes, 0)
        self.assertEqual(feuille_import.solde_apres_ecriture(self.cash, plan),
                         -100000)

    def test_les_recettes_du_meme_lot_couvrent_les_sorties(self):
        self.assertEqual(self.solde(self.entree(montant=150000), self.sortie()),
                         50000)

    def test_le_solde_deja_en_caisse_compte_aussi(self):
        CashTransaction.objects.create(
            tx_type=CashTransaction.Type.IN,
            category=TransactionCategory.objects.get(name='Paiements des étudiants'),
            label='Recette déjà en caisse', amount=100000, account=self.cash,
            status=CashTransaction.Status.VALIDATED,
        )
        self.assertEqual(self.solde(self.sortie()), 0)
