# Audit complet — Universe AcademyPro

**Date :** 19 décembre 2026
**Périmètre :** application locale (`.venv`, SQLite `db.sqlite3`), branche `pro` commit `2930491`
**Méthode :** tests unitaires, matrice GET multi-rôles, parcours POST métier, commandes d'audit intégrées, introspection Django
**Avertissement :** 10 comptes de test `audit_*@audit.local` (mot de passe `Audit1234!`) ont été créés en base locale. Les données créées par les parcours POST ont été annulées par rollback ; seuls ces 10 comptes restent. Voir §7 pour le nettoyage.

---

## 1. Synthèse exécutive

| Domaine | Verdict |
|---|---|
| Stabilité technique | ✅ 931/931 tests passent, `manage.py check` propre, aucune migration manquante |
| Authentification | ✅ Connexion réussie pour les 10 rôles |
| Dashboards | ⚠️ 7/10 fonctionnels ; **3 rôles históricos renvoient un 403** |
| Parcours métier testés | ✅ Paiements, caisse, mensualités, messagerie, présences, visites, bourses, création de comptes, rôles, demandes d'accès : **aucune erreur 500** |
| Intégrité des données réelles | ❌ 11 trop-perçus (790 000 FCFA), 9 groupes sans formateur, 6 demandes d'accès à examiner, comptes en attente avec rôle déjà attribué |
| Sécurité / permissions | ❌ Matrice de 18 permissions largement cosmétique ; `.env` de dev déployé |
| Documentation | ❌ Chiffres et fonctionnalités décalés par rapport au code |

**Priorité 1 (bloquant fonctionnel) :** les rôles `SECRETAIRE`, `COMPTABLE` et `ACCUEIL` sont redirigés vers un dashboard qu'ils ne peuvent pas ouvrir.

---

## 2. Ce qui a été testé

### 2.1 Vérifications techniques
- `.venv/bin/python manage.py test` → **931 tests, 0 échec** (230 s).
- `manage.py check` → 0 problème.
- `manage.py check --deploy` → 6 avertissements de sécurité (§5.4).
- `manage.py makemigrations --check --dry-run` → `No changes detected`.
- Introspection du résolveur d'URL : **305 URLs nommées** (138 dans `core/urls.py` + admin + i18n + static).

### 2.2 Utilisateurs créés (un par rôle)
`audit_super_admin`, `audit_admin`, `audit_direction`, `audit_assistant_admin`,
`audit_secretaire`, `audit_comptable`, `audit_resp_peda`, `audit_formateur`,
`audit_etudiant`, `audit_accueil` — tous `@audit.local`, mot de passe `Audit1234!`,
statut `ACTIVE`, avec le rôle correspondant.

### 2.3 Matrice GET
Chacun des 10 rôles a visité 75 URLs sans paramètre, soit environ **750 requêtes** :
aucun 500, aucune exception. Les 404 observés sont attendus (canal staff interdit aux
non-staff, conversation de groupe interdite à un étudiant non inscrit). Les 403
correspondent aux cloisonnements de rôles, sauf le cas critique §3.1.

### 2.4 Parcours POST (en transaction annulée)
| Parcours | Résultat |
|---|---|
| Inscription publique (rôle formateur) | ✅ 302 → `/pending-approval/`, `AccessRequest` créée |
| Inscription sans rôle | ✅ refusée (200, aucun compte) |
| Mot de passe oublié | ✅ 302 → page « envoyé » |
| Candidature bourse (3 pièces jointes) | ✅ 200 → confirmation `BRS-2026-0001` |
| Création d'utilisateur (SUPER_ADMIN) | ✅ 302 → liste, compte créé |
| Attribution de rôle | ✅ 302, rôle effectif appliqué |
| Changement de statut | ✅ 302, statut `SUSPENDED` appliqué |
| Approbation d'une demande d'accès | ✅ 302, demande `APPROVED`, rôle `FORMATEUR` attribué |
| Nouvelle conversation | ✅ 302 → fil |
| Envoi de message (canal staff) | ✅ message créé |
| Canal staff (DIRECTION) | ✅ 302 → conversation |
| Canal staff (ÉTUDIANT) | ✅ 404 (refus attendu) |
| Création d'un paiement | ✅ 302 → reçu, `Payment` créé |
| Écriture de caisse | ✅ 302 → détail, `CashTransaction` créée |
| Reçu PDF | ✅ HTTP 200 |
| Paiement des mensualités (grille) | ✅ 302, 1 paiement créé |
| Clôture de caisse | ✅ 302 → liste |
| Pointage des présences | ✅ 302, `Attendance` créée |
| Création d'une visite | ✅ 302 → fiche, `Visit` créée |
| Marquer notifications lues | ✅ 302 |
| Déconnexion | ✅ 302 → `/` |
| Pages détail paramétrées (5 rôles) | ✅ toutes 200 ou redirections attendues |

---

## 3. Ce qui casse / ce qui ne va pas

### 3.1 ❌ CRITIQUE — Rôles dissous redirigés vers un dashboard interdit
`core/models.py` définit `ROLES_DISSOUS = ('COMPTABLE', 'ACCUEIL', 'SECRETAIRE')`
avec `ROLE_DASHBOARD_ROUTES` qui les envoie respectivement vers
`comptabilite-dashboard` et `accueil-dashboard`. Or ces vues sont protégées par
`@role_required('ASSISTANT_ADMIN')`.

Résultat observé :

| Rôle | `/dashboard/` (follow) |
|---|---|
| `SECRETAIRE` | **403** sur `/dashboard/comptabilite/` |
| `COMPTABLE` | **403** sur `/dashboard/comptabilite/` |
| `ACCUEIL` | **403** sur `/dashboard/accueil/` |
| Les 7 autres | 200 |

Un compte historique encore `ACTIVE` avec l'un de ces rôles est donc **bloqué dès la connexion**. La migration `0025_fusion_secretariat` n'a pas converti les `UserRole` existants.

**Correctif proposé :** conversion des `UserRole` `SECRETAIRE`/`COMPTABLE` → `ASSISTANT_ADMIN` et `ACCUEIL` → `ASSISTANT_ADMIN`, puis retrait de ces trois clés de `ROLE_DASHBOARD_ROUTES` (ou maintien d'un écran de lecture seule dédié). À faire par migration de données.

### 3.2 ❌ Matrice de permissions non appliquée serveur
18 permissions sont définies et éditables dans « Permissions ». Le décorateur
`core/decorators.py::permission_required` n'est **jamais utilisé** par une vue
(import inutile dans `core/views.py`). Seule `finance.write` est réellement
vérifiée (`payment_write_required`, context processor, secrétariat). Les clés
`users.*`, `formations.*`, `attendance.*`, `audit.read`, `access_events.*`,
`scholarship.*` n'ont aucun effet : décocher une case dans l'interface ne
restreint rien.

**Correctif :** soit brancher le décorateur sur les vues concernées, soit
supprimer l'éditeur et documenter que les droits sont portés par les rôles.
`certificates.issue` est seedée mais aucun écran d'émission de certificat
n'existe (`Certificate` est en `ConsultationSeule`).

### 3.3 ❌ Absence de contrainte anti-doublon sur les mensualités
La contrainte unique `payment_month_once_per_enrollment` ajoutée en migration
`0010` a été **retirée** en `0020`. Le dédoublonnement repose uniquement sur
`views_comptabilite._encaisser()` et les imports ; `verifier_relations` ne teste
pas les doublons de mensualité. Risque de double encaissement en cas de
concurrence ou de bug applicatif.

### 3.4 ⚠️ Écritures sur des requêtes GET
- `views.etudiant_dashboard` appelle `Conversation.pour_groupe()` → création en base.
- `views_messagerie._conversations_de()` crée un fil par groupe à chaque ouverture.
- `conversation_detail` marque les messages comme lus en GET.

Choix métier documenté, mais la table `messagerie_conversations` croît
silencieusement à chaque visite. À transformer en création paresseuse ou à
déplacer dans une tâche.

### 3.5 ⚠️ Qualité des données réelles (commandes intégrées)

**`audit_finances` — 11 anomalies de trop-perçu, 790 000 FCFA au total :**
| Étudiant / formation | Excédent (FCFA) |
|---|---|
| franstelle-nestlie-miayoukou-badirila / Français | 110 000 |
| gloire-ngueloundou / Italien | 230 000 |
| noellie-etali / Informatique de gestion | 80 000 |
| angela-issema / Italien | 70 000 |
| phaël-ndoundou / Italien | 70 000 |
| emilia-providence-massamba / Italien | 60 000 |
| raoula-eloumoui-ngadziri / Italien | 50 000 |
| alfred-ismael-ambende / Italien | 40 000 |
| danyce-okombi-omega / Italien | 40 000 |
| ramses-ohida / Italien | 30 000 |
| franstelle-nestlie-mialoukou / Anglais | 10 000 |

**`verifier_relations` — 1 écart, 21 + 9 signalements :**
- 1 compte étudiant actif sans dossier (notre compte `audit_etudiant`).
- 21 lignes de journal d'audit citant une entité disparue (dont `CashTransaction:csv`, format de clé invalide).
- **9 groupes actifs sans formateur** : Français, Assistanat, Bureautique, Assistanat RH, Italien, Call center, Gestion de caisse, Informatique de gestion, Excel avancé → le contenu pédagogique n'y parviendra pas.

**`audit_privileges` — comptes `PENDING_APPROVAL` portant déjà le rôle `ETUDIANT`** (traore-yaye-fama, valdie-mekane-henria, valencia-princella-tekele, van-duancan-akondzo-bouya, verancia-mabonzo-bouesso, vinny-mban, whivine-gandzien-bendola, yolande-lema-elykya, yolande-rosa-stella-lema-elykia, yordéli-louange-koulenga, yvon-francis-mpene, zavita-henrietta-mateta, …).

**`verifier_demandes_acces` — 6 demandes sur 32 à examiner**, dont des incohérences de rôle :
- `Yvon Mpene` : demandé `FORMATEUR` / attribué `ETUDIANT`.
- `Jennifer LEBVOUA` : demandé `ETUDIANT` / attribué `FORMATEUR`.
- 4 dossiers avec homonymes et paiements diverges.

### 3.6 ⚠️ Modules vides dans la base actuelle
`Destination = 0`, `ScholarshipApplication = 0`, `Prospect = 0`, `Visit = 0`,
`AcademicYear = 0`, `Expense = 0`. Conséquence : le formulaire public de bourse
n'a **aucune destination proposée** → la fonctionnalité est inutilisable en l'état
(le parcours n'a fonctionné qu'après création d'une destination de test).

### 3.7 ⚠️ Sécurité de déploiement
`.env` local contient `DEBUG=True`, `ALLOWED_HOSTS=localhost,127.0.0.1` et une clé courte.
`check --deploy` remonte 6 avertissements : W004 (HSTS), W008 (SSL redirect),
W009 (SECRET_KEY), W012 (SESSION_COOKIE_SECURE), W016 (CSRF_COOKIE_SECURE),
W018 (DEBUG). `settings.py` refuse une mauvaise clé en production mais ne
corrige pas `DEBUG`. À vérifier sur Alwaysdata : variables d'environnement de
production, pas de comptes de démonstration actifs.

### 3.8 ⚠️ Autres points techniques (detection statique)
- `core/signals.py::setup_roles` est un `pass` importé par `CoreConfig.ready()` → signal mort.
- `seed_roles` n'est pas idempotent vis-à-vis d'une matrice personnalisée : le relancer rétablit les permissions décochées.
- `seed_demo` crée un `Payment` sans `CashTransaction` → la base de démo est signalée incohérente par les audits.
- `PUBLIC_PATHS` teste `startswith('/bourses/')` → toute future route sous `/bourses/` sera publique par défaut.
- `PRIVATE_STORAGE_ROOT` configuré mais aucun paquet `django-private-storage` installé.
- `core/admin.py` monkey-patche `admin.site.get_urls` pour la route « doublons » → fragile.
- `views_synchronisation.synchroniser_classeurs` lance les imports **synchronément** dans la requête avec un verrou de 15 min ; les erreurs sont tronquées à 300 caractères.
- `Expense` : modèle hérité, admin lecture seule, aucune vue ne l'écrit, aucun dashboard ne l'utilise → doublon conceptuel avec `CashTransaction`.
- Helpers dupliqués : `views_comptabilite.account_balance()` = `CashAccount.balance_at()` ; `core/parametres.*` recouvre `context_processors.plateforme_context`.
- ~10 imports inutilisés dans `views.py`, `views_accueil.py`, `views_auth.py`, `views_pedagogie.py`, `views_profile.py`, `views_secretariat.py`, `models.py`.
- Aucun TODO/FIXME/XXX dans le code Python (les `XXX` sont des placeholders de téléphone).

### 3.9 ⚠️ Documentation périmée
`VALIDATION_METIER.md` et `RAPPORT_TESTS_2026-11-06.md` annoncent :
632/695 tests (réel : **931**), 19 migrations (réel : **31**), 112 routes (réel : **138**),
37 modèles (réel : **41**), et affirment que les photos ne sont pas redimensionnées
(le commit `2930491` recadre désormais en 512×512 WebP). La liste des rôles
demandables y cite aussi secrétaire/comptable/accueil, alors que le code n'autorise
que `ETUDIANT`, `FORMATEUR`, `ASSISTANT_ADMIN`, `RESP_PEDA`.

---

## 4. Ce qui marche

- **Socle :** 931 tests verts, `check` propre, zéro migration en attente.
- **10/10 connexions** avec les comptes de test.
- **7 dashboards sur 10** opérationnels : SUPER_ADMIN, ADMIN, DIRECTION, ASSISTANT_ADMIN, RESP_PEDA, FORMATEUR, ÉTUDIANT.
- **Pages détail paramétrées** : utilisateurs, audit, supervision finances, bourses, dossiers étudiants, transactions, mois, clôtures, salaires, programmes, groupes, formations, cahier de texte, groupes/resources/présences étudiant — toutes en 200.
- **Messagerie :** création de fil, envoi, canal staff, convers de groupe, polling (aucune erreur 500).
- **Finance :** création de paiement, reçu PDF, écriture de caisse, grille des mensualités, clôture.
- **Pédagogie :** pointage, feuille de présence, programmes, groupes, cahier de texte.
- **Accueil :** création de visite, listes visites/prospects/motifs.
- **Administration :** création d'utilisateur, attribution de rôles, changement de statut, approbation de demandes, journal d'audit.
- **Public :** inscription, réinitialisation, confidentialité, CGU, PWA, robots, sitemap, candidature bourse (avec les 3 pièces obligatoires).
- **Aucun 500** sur ~750 requêtes GET ni sur les 22 parcours POST.

---

## 5. Plan d'amélioration proposé

1. **Bloquant** — migration de données pour convertir les rôles dissous et corriger `ROLE_DASHBOARD_ROUTES` (§3.1).
2. **Sécurité** — brancher réellement la matrice de permissions ou la supprimer ; renforcer `.env` de production (§3.2, §3.7).
3. **Données** — traiter les 11 trop-perçus (790 000 FCFA), assigner un formateur aux 9 groupes actifs, revoir les 6 demandes d'accès, résorber les comptes PENDING avec rôle (§3.5).
4. **Simplification** — supprimer `Expense` ou le brancher ; supprimer le signal mort, les imports inutilisés, `PRIVATE_STORAGE_ROOT` ; remplacer le monkey-patch admin par une vue dédiée (§3.8).
5. **Fiabilité** — restaurer une contrainte DB anti-doublon de mensualité ; déplacer la synchronisation Google hors du cycle requête (tâche planifiée) (§3.3, §3.8).
6. **Documentation** — régénérer `VALIDATION_METIER.md` depuis le code (931 tests, 138 routes, 41 modèles, 31 migrations) (§3.9).

---

## 6. Commandes utiles

```bash
.venv/bin/python manage.py test
.venv/bin/python manage.py verifier_relations
.venv/bin/python manage.py audit_finances
.venv/bin/python manage.py audit_privileges
.venv/bin/python manage.py verifier_demandes_acces
.venv/bin/python manage.py makemigrations --check --dry-run
```

## 7. Nettoyage des comptes d'audit (optionnel)

Les 10 comptes créés pour l'audit sont les seules données persistées :

```bash
.venv/bin/python -c "
import os,django,sys; os.environ.setdefault('DJANGO_SETTINGS_MODULE','univers_academy.settings'); sys.path.insert(0,'.'); django.setup()
from django.contrib.auth import get_user_model
n=get_user_model().objects.filter(email__endswith='@audit.local').delete()
print(n)
"
```
