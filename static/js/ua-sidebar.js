/* Recherche rapide dans la barre latérale : la liste reste plate, sans regroupement. */
(function () {
    'use strict';

    var nav = document.getElementById('ua-sidebar-nav');
    var champ = document.getElementById('ua-sidebar-search-input');
    var vide = document.getElementById('ua-sidebar-empty');
    if (!nav) { return; }

    var normaliser = function (texte) {
        return (texte || '').normalize('NFKD')
            .replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
    };

    var liens = Array.prototype.slice.call(
        nav.querySelectorAll('a.ua-nav-link'));
    liens.forEach(function (lien) {
        lien.setAttribute('data-ua-texte', normaliser(lien.textContent));
    });

    function appliquer() {
        var recherche = champ ? normaliser(champ.value) : '';
        var visibles = 0;
        liens.forEach(function (lien) {
            var ok = !recherche
                || lien.getAttribute('data-ua-texte').indexOf(recherche) !== -1;
            lien.hidden = !ok;
            if (ok) { visibles += 1; }
        });
        if (vide) { vide.hidden = visibles > 0; }
    }

    if (champ) { champ.addEventListener('input', appliquer); }
    appliquer();
})();
