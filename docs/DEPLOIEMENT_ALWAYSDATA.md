# Déploiement automatique sur Alwaysdata

Le projet est déployé sur le compte Alwaysdata `universe-academy`
(`https://universe-academy.alwaysdata.net`), dans `/home/universe-academy/app`.

## Déployer

Depuis la racine du dépôt, sur ce poste :

```bash
./deployer.sh
```

La branche courante est poussée sur `main` dans le dépôt Alwaysdata via SSH
(alias `alwaysdata` défini dans `~/.ssh/config`). Aucun mot de passe n'est
demandé : l'authentification utilise la clé `~/.ssh/id_ed25519_alwaysdata`,
dont la publique est enregistrée sur le compte.

Le script affiche ensuite les 20 dernières lignes de `~/deploiement.log`.

## Ce que fait le serveur automatiquement

Côté Alwaysdata, le dépôt `/home/universe-academy/app` est configuré avec :

- `receive.denyCurrentBranch = updateInstead` : un push sur `main` met à jour
  le répertoire de travail (pas besoin de dépôt bare).
- un hook `.git/hooks/post-receive` qui, à chaque push :
  1. lance `.venv/bin/python manage.py migrer` (sauvegarde de `db.sqlite3`
     puis migrations) ;
  2. lance `.venv/bin/python manage.py collectstatic --noinput` ;
  3. `touch deploy/alwaysdata_wsgi.py` pour recharger l'application ;
  4. écrit tout dans `~/deploiement.log`.

## Vérifier

```bash
ssh alwaysdata 'cd ~/app && git log --oneline -1 && git status --short'
ssh alwaysdata 'tail -n 30 ~/deploiement.log'
curl -I https://universe-academy.alwaysdata.net/
```

## Sauvegarde manuelle

La commande `migrer` copie déjà la base avant d'appliquer les migrations.
Pour une sauvegarde ponctuelle :

```bash
ssh alwaysdata 'cp ~/app/db.sqlite3 ~/app/backups/db.sqlite3.manuel'
```
