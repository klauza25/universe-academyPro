/* Organisation de la barre latérale : sections repliables + recherche rapide.
   Les liens sont regroupés par domaine à partir de leur URL pour rester
   compatibles avec tous les tableaux de bord sans modifier chaque nav.html. */
(function () {
    'use strict';

    var nav = document.getElementById('ua-sidebar-nav');
    var champ = document.getElementById('ua-sidebar-search-input');
    var vide = document.getElementById('ua-sidebar-empty');
    if (!nav) { return; }

    var SECTIONS = [
        {
            id: 'pilotage', label: 'Pilotage',
            match: [/messagerie/, /emploi-du-temps/, /sources-classeurs/,
                    /synchronisation/, /pointage-formateurs/, /trainer-checkin/]
        },
        {
            id: 'etudiants', label: 'Étudiants & accueil',
            match: [/secretaire\/etudiants/, /secretaire\/inscriptions/,
                    /accueil\//, /etudiant\//, /formateur\//]
        },
        {
            id: 'pedagogie', label: 'Pédagogie',
            match: [/pedagogie\//, /cahier-de-texte/, /textbook/,
                    /resources/, /presences/, /course-sessions/, /programs/]
        },
        {
            id: 'finances', label: 'Finances',
            match: [/comptabilite\//, /salaires-formateurs/, /finances/]
        },
        {
            id: 'administration', label: 'Administration',
            match: [/super-admin\//, /admin\//, /reglages\//, /secretaire\//]
        },
        { id: 'autres', label: 'Autres', match: [/.*/] }
    ];

    var normaliser = function (texte) {
        return (texte || '').normalize('NFKD')
            .replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
    };

    var liensTous = Array.prototype.slice.call(
        nav.querySelectorAll('a.ua-nav-link'));
    liensTous.forEach(function (lien) {
        lien.setAttribute('data-ua-texte', normaliser(lien.textContent));
    });

    // Le premier lien (« Tableau de bord ») reste hors des sections repliables.
    var accueil = liensTous.shift();
    var aGrouper = liensTous;

    Array.prototype.slice.call(nav.querySelectorAll('p.ua-nav-label'))
        .forEach(function (label) {
            if (label !== vide) { label.hidden = true; }
        });

    var groupes = {};
    SECTIONS.forEach(function (s) { groupes[s.id] = []; });
    aGrouper.forEach(function (lien) {
        var href = lien.getAttribute('href') || '';
        var trouve = SECTIONS.filter(function (s) {
            return s.match.some(function (motif) { return motif.test(href); });
        })[0] || SECTIONS[SECTIONS.length - 1];
        groupes[trouve.id].push(lien);
    });

    var blocs = [];
    SECTIONS.forEach(function (s) {
        var liste = groupes[s.id];
        if (!liste.length) { return; }
        var bloc = document.createElement('details');
        bloc.className = 'ua-nav-section';
        bloc.setAttribute('data-section', s.id);

        var titre = document.createElement('summary');
        titre.className = 'ua-nav-section-head';
        var libelle = document.createElement('span');
        libelle.textContent = s.label;
        var compte = document.createElement('span');
        compte.className = 'ua-nav-section-count';
        compte.textContent = String(liste.length);
        titre.appendChild(libelle);
        titre.appendChild(compte);
        bloc.appendChild(titre);

        liste.forEach(function (lien) { bloc.appendChild(lien); });
        nav.appendChild(bloc);
        blocs.push(bloc);
    });

    function appliquer() {
        var recherche = champ ? normaliser(champ.value) : '';
        var visibles = 0;
        liensTous.forEach(function (lien) {
            var ok = !recherche
                || lien.getAttribute('data-ua-texte').indexOf(recherche) !== -1;
            lien.hidden = !ok;
            if (ok) { visibles += 1; }
        });
        blocs.forEach(function (bloc) {
            var dansBloc = Array.prototype.slice.call(
                bloc.querySelectorAll('a.ua-nav-link'));
            var rests = dansBloc.filter(function (lien) { return !lien.hidden; });
            bloc.hidden = !!recherche && rests.length === 0;
            bloc.open = recherche ? rests.length > 0
                : bloc.getAttribute('data-section') === 'pilotage';
        });
        if (vide) { vide.hidden = visibles > 0; }
    }

    if (champ) { champ.addEventListener('input', appliquer); }
    appliquer();
})();
