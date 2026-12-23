"""Point d'entrée WSGI pour l'instance de test AlwaysData.

À renseigner dans l'interface AlwaysData :
  - répertoire de travail : /home/universe-academy/app
  - chemin de l'application : /home/universe-academy/app/deploy/alwaysdata_wsgi.py
  - virtualenv : /home/universe-academy/app/.venv

Le chemin du projet est calculé depuis ce fichier : le déploiement fonctionne
donc quel que soit le nom du compte AlwaysData.
"""

import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# Sous uWSGI, `pyhome` pointe sur le virtualenv : la bibliothèque standard
# peut alors manquer du sys.path, et les codecs charges a la demande
# (`unicode_escape`, utilise par Django pour journaliser les erreurs HTTP)
# levent `LookupError: unknown encoding: unicode_escape`, masquant les vrais
# messages d'erreur. On recale le chemin de la stdlib depuis pyvenv.cfg.
_cfg = BASE / '.venv' / 'pyvenv.cfg'
if _cfg.is_file():
    for _ligne in _cfg.read_text(encoding='utf-8').splitlines():
        if _ligne.startswith('home ='):
            _stdlib = Path(_ligne.split('=', 1)[1].strip()) / (
                f'lib/python{sys.version_info.major}.{sys.version_info.minor}')
            if _stdlib.is_dir() and str(_stdlib) not in sys.path:
                sys.path.append(str(_stdlib))
            break

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'univers_academy.settings')

from django.core.wsgi import get_wsgi_application  # noqa: E402

application = get_wsgi_application()
