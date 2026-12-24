"""Gestion des sources de synchronisation (URLs et fichiers .xlsx)."""
import json
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import SourceClasseur
from core.tests.base import BusinessTestBase


class SourcesClasseursTests(BusinessTestBase):
    def setUp(self):
        super().setUp()
        self.url = reverse('core:dashboard:sources-classeurs')

    def test_acces_reserve_aux_administrateurs(self):
        self.assertEqual(self.client_for(self.admin).get(self.url).status_code, 200)
        self.assertEqual(
            self.client_for(self.secretaire).get(self.url).status_code, 200)
        for user in (self.formateur, self.direction, self.peda, self.etudiant):
            self.assertEqual(
                self.client_for(user).get(self.url).status_code, 403)

    def test_ajout_url_et_extraction_identifiant(self):
        client = self.client_for(self.secretaire)
        rep = client.post(reverse('core:dashboard:source-ajouter-url'), {
            'label': 'Journal',
            'url': 'https://docs.google.com/spreadsheets/d/'
                   '1GmjRV7T1dcLCD9kQd_hphdYLrO1Z6ezfgwd9xIA41gU/edit?usp=sharing',
        })
        self.assertEqual(rep.status_code, 302)
        source = SourceClasseur.objects.get(label='Journal')
        self.assertEqual(
            source.identifiant_google,
            '1GmjRV7T1dcLCD9kQd_hphdYLrO1Z6ezfgwd9xIA41gU')
        self.assertEqual(source.genre, SourceClasseur.Genre.URL)

        mauvais = client.post(reverse('core:dashboard:source-ajouter-url'), {
            'url': 'https://exemple.com/autre',
        })
        self.assertEqual(mauvais.status_code, 302)
        self.assertEqual(SourceClasseur.objects.count(), 1)

    def test_ajout_fichier_toggle_et_suppression(self):
        client = self.client_for(self.admin)
        fichier = SimpleUploadedFile(
            'journal_test.xlsx',
            b'PK\x03\x04contenu-xlsx-factice',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        rep = client.post(reverse('core:dashboard:source-ajouter-fichier'), {
            'label': 'Fichier test', 'fichier': fichier,
        })
        self.assertEqual(rep.status_code, 302)
        source = SourceClasseur.objects.get(label='Fichier test')
        self.assertEqual(source.genre, SourceClasseur.Genre.FICHIER)
        self.assertTrue(source.fichier.name.endswith('.xlsx'))

        action = reverse('core:dashboard:source-action', args=[source.pk])
        client.post(action, {'action': 'toggle'})
        source.refresh_from_db()
        self.assertFalse(source.actif)
        client.post(action, {'action': 'delete'})
        self.assertEqual(SourceClasseur.objects.count(), 0)

    def test_synchronisation_utilise_les_sources_actives(self):
        SourceClasseur.objects.create(
            label='URL active', genre=SourceClasseur.Genre.URL,
            url='https://docs.google.com/spreadsheets/d/'
                '1GmjRV7T1dcLCD9kQd_hphdYLrO1Z6ezfgwd9xIA41gU/edit',
        )
        SourceClasseur.objects.create(
            label='URL inactive', genre=SourceClasseur.Genre.URL,
            url='https://docs.google.com/spreadsheets/d/'
                '1skjUY883GPpTOlG9nYP_Z6PrAj60rQ47NvTfpRYygCU/edit',
            actif=False,
        )
        with patch('core.views_synchronisation.call_command') as commande:
            def ecrire(nom, **kwargs):
                kwargs['stdout'].write('Écrit : 1 paiement(s)\n')
            commande.side_effect = ecrire
            rep = self.client_for(self.admin).post(
                reverse('core:dashboard:synchronisation-classeurs'))
        self.assertEqual(rep.status_code, 302)
        opts = commande.call_args.kwargs
        self.assertTrue(opts['ecrire'])
        self.assertEqual(opts['feuille'], [
            '1GmjRV7T1dcLCD9kQd_hphdYLrO1Z6ezfgwd9xIA41gU'])
