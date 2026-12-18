#!/usr/bin/env bash
# Déploiement en une commande vers Alwaysdata.
#
#   ./deployer.sh
#
# La branche courante est poussée sur la branche « main » du dépôt situé
# dans /home/universe-academy/app. Le hook post-receive du serveur applique
# ensuite les migrations, collecte les statiques et recharge l'application.
set -euo pipefail

cd "$(dirname "$0")"

branche=$(git branch --show-current)
if [ -z "$branche" ]; then
    echo "Impossible de déterminer la branche courante." >&2
    exit 1
fi

echo "Déploiement de la branche '$branche' vers Alwaysdata (main)…"
git push alwaysdata "$branche:main"

echo
echo "--- Journal de déploiement (serveur) ---"
ssh alwaysdata 'tail -n 20 ~/deploiement.log'
