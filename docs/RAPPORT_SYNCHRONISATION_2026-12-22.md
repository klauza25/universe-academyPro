# Rapport — Synchronisation Google Sheets (22 décembre 2026)

## Conclusion courte

**La synchronisation ne plante pas : elle s'exécute et se termine avec succès, mais n'écrit aucune nouvelle donnée parce que les deux classeurs Google sont déjà entièrement importés.** Le message affiché à l'écran est trompeur : il ne montre que la dernière ligne du rapport (le journal de caisse : « 0 paiement(s) ») et masque le résultat de l'import des élèves. L'utilisateur a donc l'impression que « ça ne fonctionne pas ».

---

## 1. Tests effectués en local

| Test | Commande / action | Résultat |
|---|---|---|
| Accès aux classeurs | `manage.py etat_google` | 2 feuilles **publiques et accessibles** (HTTP 200), compte de service absent |
| Aperçu | `manage.py synchroniser_classeurs` | Téléchargement OK : `gestion_des_etudiants.xlsx` (322 Ko, 21 onglets) + `controles_mensuels_brazzaville.xlsx` (135 Ko, 18 onglets), analyse OK |
| Écriture | `manage.py synchroniser_classeurs --ecrire` | **Aucune erreur** ; 1 étudiant créé, 239 repris, 1 groupe, 4 inscriptions, 2 paiements (50 000 FCFA), 2 écritures de caisse ; journal : 0 nouveau (868 lignes déjà posées) |
| Bouton web | `POST /dashboard/super-admin/synchronisation/lancer/` | HTTP 200, message : « Synchronisation terminée : 871 ligne(s) lue(s)… Écrit : 0 paiement(s)… » |

Sauvegarde avant test : `backups/db.sqlite3.avant-test-synchro-20261222-*.sqlite3`.

## 2. État du serveur Alwaysdata

- `etat_google` : **identique** au local (2 feuilles publiques accessibles, pas de `service-account.json`).
- Aucun fichier verrou `.synchronisation-classeurs.lock` bloquant.
- Journal d'audit `SYNCHRONISATION_CLASSEURS` : derniers lancements **réussis** le 22/12 à 16:56 et 17:13 UTC, et les 18, 19 et 22/12.
- Compteurs serveur : 293 utilisateurs, 284 inscriptions, 885 paiements, 1 342 écritures, 18 formations, 26 groupes.
- Chaque audit se termine par : `Écrit : 0 paiement(s) étudiant(s), 0 entrée(s) et 0 sortie(s) de caisse, 0 mois complété(s) — 0 FCFA.`

## 3. Pourquoi l'utilisateur voit « 0 » et croit que ça ne marche pas

### 3.1 Message tronqué et trompeur (`core/views_synchronisation.py`)
`_resumer()` ne garde que **les 3 dernières lignes** (400 caractères) de la sortie. La commande lance successivement :
1. vague 1 — formations ;
2. vague 2 — élèves, groupes, inscriptions, paiements ;
3. journal de caisse.

Le message affiché ne retient que le **dernier** bloc (journal de caisse), qui est à 0. Le résultat réel de la vague 2 (ex. en local : 1 étudiant, 4 inscriptions, 2 paiements) est **invisible**. C'est la cause directe du ressenti « la synchro ne fonctionne pas ».

### 3.2 Idempotence : les classeurs n'ont pas changé
Les importeurs ne réécrivent jamais une ligne déjà posée (marque d'import + `submission_key`). 871 lignes du journal, 239 dossiers étudiants et 543 lignes sont déjà en base. Tant que les Sheet ne changent pas, la synchronisation **doit** écrire 0 — mais l'interface ne l'explique pas et n'indique ni la date ni le nombre de lignes comparées.

### 3.3 Aucun retour sur les écarts dans l'interface
Le rapport `RAPPORT_ANALYSE.md` signale **98 points douteux** qui ne sont jamais importés :
- 37 écritures de caisse chiffrées **sans date** ;
- 34 lignes sans date d'inscription exploitable ;
- 23 cases de mois contenant du texte (`ok`, `*`, `Av.10000`, « non payee »…) ;
- 1 date impossible (`27/07/2029`), 1 nom sur deux colonnes, 1 date hors colonne, 1 frais non chiffré.

S'y ajoutent les décisions en attente (section 10 du rapport) : 3 anciens sans OPTION, 6 mois futurs, 6 écarts de montant « mois déjà réglé à un autre montant ». Ces écarts sont **délibérément ignorés** par les importeurs : corriger les Sheet est nécessaire pour que les données entrent.

### 3.4 Compte de service absent (non bloquant aujourd'hui)
`~/.config/academy/service-account.json` absent en local **et** sur le serveur. La synchronisation retombe sur l'export public, qui fonctionne (HTTP 200). Ce n'est pas la cause de l'échec, mais les API Drive/Sheets ne sont pas utilisées.

### 3.5 Exécution synchrone dans la requête web
`views_synchronisation.synchroniser_classeurs` appelle `call_command` **dans la requête HTTP**, avec un verrou fichier de 15 min. Sur Alwaysdata (1 worker uWSGI), un clic peut bloquer l'affichage pendant toute la durée du téléchargement + analyse + imports ; toute exception est réduite à 300 caractères.

### 3.6 Erreur d'encodage dans les logs uWSGI (environnement serveur)
Le log uWSGI montre, lors de la journalisation de réponses 4xx (ex. `/health`), une erreur :
```
LookupError: unknown encoding: unicode_escape
  django/utils/log.py:289 log_response
```
Le codec `unicode_escape` est bien présent quand on lance `.venv/bin/python` en SSH, mais pas dans le processus uWSGI (lié à `pyhome`/`PYTHONPATH`). Cela ne casse pas la commande de synchronisation, mais pollue les logs et peut masquer un vrai message d'erreur HTTP.

---

## 4. Ce qui fonctionne

- Téléchargement des 2 classeurs publics (local et serveur).
- Classement automatique : `controles_mensuels_brazzaville.xlsx` → journal, `gestion_des_etudiants.xlsx` → élèves.
- Rapport d'analyse complet (`docs/donnees/import_2026-12-22/RAPPORT_ANALYSE.md`).
- Import idempotent sans doublon ni perte : 931/931 tests passent.
- Sauvegarde automatique avant écriture (`backups/db_20261222_*_auto.sqlite3`), retirée si rien n'a changé.

## 5. Corrections recommandées

1. **Remplacer `_resumer()`** par un résumé agrégé de toutes les lignes « Écrit : » + nombre de lignes lues + horodatage, afin que le message affiché reflète le vrai résultat (et dise clairement « aucune modification : classeurs identiques à la dernière importation »).
2. **Afficher la date de dernière synchronisation réussie** et le nombre de lignes déjà en base sur la page `/dashboard/super-admin/synchronisation/`.
3. **Exposer les 98 points douteux** dans l'interface (ou un lien direct vers le rapport du jour) pour que les corrections soient faites dans les Sheet.
4. **Déplacer l'exécution hors du cycle requête** (tâche planifiée + statut en base), ou au minimum ne pas capturer silencieusement l'exception à 300 caractères.
5. **Corriger l'environnement uWSGI** pour que `unicode_escape` soit disponible (vérifier `pyhome`/`PYTHONPATH` dans la configuration du site Alwaysdata).
6. **(Optionnel)** Déposer le JSON du compte de service et le partager avec les feuilles pour passer par l'API Sheets au lieu de l'export public.

---

## 6. Commandes de vérification

```bash
.venv/bin/python manage.py etat_google
.venv/bin/python manage.py synchroniser_classeurs
.venv/bin/python manage.py synchroniser_classeurs --ecrire
.venv/bin/python manage.py analyser_donnees --repertoire docs/donnees/import_2026-12-22
```
