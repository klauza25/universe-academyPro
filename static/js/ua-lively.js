/* ---------------------------------------------------------------------------
   Univers Academy — petites animations « vivantes ».

   Trois responsabilités, toutes sans texte et sans dépendance :
   1. révélation échelonnée des cartes au défilement ;
   2. onde de clic sur les boutons et liens de navigation ;
   3. étincelles sur les actions importantes et les notifications réussies.

   Le script ne masque rien si JavaScript est absent : la classe `.ua-reveal`
   n'est posée qu'ici, juste avant l'observation.
--------------------------------------------------------------------------- */
(function () {
    'use strict';

    var reduit = window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    /* --- 1. Révélation au défilement ------------------------------------- */
    function reveler() {
        var selecteur = [
            '.ua-hero',
            '.ua-stat',
            '.ua-compteurs',
            '.ua-card:not(.ua-stat):not(.ua-compteurs)',
            '.ua-login-card',
            '.ua-list-row'
        ].join(',');

        var elements = Array.prototype.slice.call(
            document.querySelectorAll(selecteur)
        );
        if (!elements.length) { return; }

        if (reduit || !('IntersectionObserver' in window)) {
            elements.forEach(function (el) { el.classList.add('is-visible'); });
            return;
        }

        // Un retard par groupe de voisins : les cartes d'une même grille
        // arrivent en cascade au lieu d'apparaître toutes en même temps.
        var compteurs = {};
        elements.forEach(function (el) {
            var parent = el.parentElement;
            var cle = parent ? (parent.className || parent.tagName) : 'racine';
            var index = compteurs[cle] || 0;
            compteurs[cle] = index + 1;
            el.style.setProperty('--ua-reveal-delay', Math.min(index * 70, 350) + 'ms');
            el.classList.add('ua-reveal');
        });

        var observateur = new IntersectionObserver(function (entrees) {
            entrees.forEach(function (entree) {
                if (!entree.isIntersecting) { return; }
                entree.target.classList.add('is-visible');
                observateur.unobserve(entree.target);
            });
        }, { threshold: 0.06, rootMargin: '0px 0px -32px 0px' });

        elements.forEach(function (el) { observateur.observe(el); });
    }

    /* --- 2. Onde de clic -------------------------------------------------- */
    function ondes() {
        if (reduit) { return; }

        var cibles = document.querySelectorAll(
            '.ua-btn, .ua-icon-btn, .ua-nav-link, .ua-login-submit, ' +
            '.ua-landing-cta, .ua-switch button, [data-ua-back], [data-ua-refresh]'
        );

        Array.prototype.forEach.call(cibles, function (el) {
            if (el.closest('.ua-sidebar')) return;
            el.classList.add('ua-ripple-host');

            el.addEventListener('click', function (event) {
                var rect = el.getBoundingClientRect();
                var x = (event.clientX || rect.left + rect.width / 2) - rect.left;
                var y = (event.clientY || rect.top + rect.height / 2) - rect.top;
                var onde = document.createElement('span');
                onde.className = 'ua-ripple';
                onde.style.left = x + 'px';
                onde.style.top = y + 'px';
                el.appendChild(onde);
                window.setTimeout(function () { onde.remove(); }, 650);
            });
        });
    }

    /* --- 3. Étincelles ---------------------------------------------------- */
    var DERNIERE_ETINCELLE = 900;

    function etincelles(x, y, nombre, dispersion, marque) {
        if (reduit || nombre <= 0) { return; }

        for (var i = 0; i < nombre; i += 1) {
            var point = document.createElement('span');
            point.className = 'ua-sparkle' + (marque ? ' ua-sparkle--brand' : '');
            var angle = (Math.PI * 2 * i) / nombre + Math.random() * 0.6;
            var portee = dispersion * (0.55 + Math.random() * 0.7);
            point.style.left = (x + (Math.random() - 0.5) * 10) + 'px';
            point.style.top = (y + (Math.random() - 0.5) * 10) + 'px';
            point.style.setProperty('--ua-dx', Math.cos(angle) * portee + 'px');
            point.style.setProperty('--ua-dy', (Math.sin(angle) * portee - 22) + 'px');
            point.style.animationDelay = (i * 22) + 'ms';
            document.body.appendChild(point);
            window.setTimeout(function (noeud) {
                return function () { noeud.remove(); };
            }(point), 1000 + i * 22);
        }
    }

    function centre(element) {
        var rect = element.getBoundingClientRect();
        return {
            x: rect.left + rect.width / 2,
            y: rect.top + rect.height / 2
        };
    }

    function actionsFestives() {
        if (reduit) { return; }

        var boutons = document.querySelectorAll(
            '.ua-btn-primary, .ua-hero .ua-btn, .ua-login-submit, ' +
            '.ua-landing-cta, [data-ua-refresh]'
        );

        Array.prototype.forEach.call(boutons, function (el) {
            el.addEventListener('click', function (event) {
                var p = event.clientX
                    ? { x: event.clientX, y: event.clientY }
                    : centre(el);
                etincelles(p.x, p.y, 8, 52, false);
            });
        });

        var survols = document.querySelectorAll(
            '.ua-hero, .ua-login-card, .ua-landing'
        );

        Array.prototype.forEach.call(survols, function (el) {
            el.addEventListener('pointerenter', function (event) {
                var maintenant = Date.now();
                var dernier = Number(el.getAttribute('data-ua-spark-ts') || 0);
                if (maintenant - dernier < 2200) { return; }
                el.setAttribute('data-ua-spark-ts', String(maintenant));

                var rect = el.getBoundingClientRect();
                etincelles(
                    rect.left + rect.width * (0.62 + Math.random() * 0.26),
                    rect.top + rect.height * (0.16 + Math.random() * 0.5),
                    5, 34, true
                );
            }, { passive: true });
        });

        // Un petit feu d'artifice quand une notification de succès arrive.
        var pile = document.getElementById('ua-toasts');
        if (pile && 'MutationObserver' in window) {
            new MutationObserver(function (mutations) {
                mutations.forEach(function (mutation) {
                    Array.prototype.forEach.call(mutation.addedNodes, function (noeud) {
                        if (!noeud.nodeType || !noeud.classList) { return; }
                        if (!noeud.classList.contains('ua-toast--success')) { return; }
                        var p = centre(noeud);
                        etincelles(p.x - 110, p.y, 7, 38, true);
                    });
                });
            }).observe(pile, { childList: true });
        }
    }

    function demarrer() { reveler(); ondes(); actionsFestives(); }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', demarrer);
    } else {
        demarrer();
    }
})();
