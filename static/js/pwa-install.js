(function () {
    'use strict';

    var carte = document.getElementById('pwa-install');
    var bouton = document.getElementById('pwa-floating');
    if (!carte || !bouton) return;

    var INSTALLEE = 'ua-pwa-installed-v1';
    var DELAI = 1200;

    var invitation = null;
    var minuterie = null;

    function lire(cle) {
        try { return window.localStorage.getItem(cle); } catch (erreur) { return null; }
    }

    function ecrire(cle, valeur) {
        try { window.localStorage.setItem(cle, valeur); } catch (erreur) {}
    }

    function dejaInstallee() {
        return window.matchMedia('(display-mode: standalone)').matches
            || window.navigator.standalone === true
            || lire(INSTALLEE) === '1';
    }

    function marquerInstallee() {
        window.clearTimeout(minuterie);
        carte.hidden = true;
        bouton.hidden = true;
        ecrire(INSTALLEE, '1');
    }

    // Chrome/Edge savent dire si l'application est déjà installée sur cet
    // appareil : dans ce cas le rappel n'a aucune raison de rester.
    function verifierAppareils() {
        var methode = window.navigator.getInstalledRelatedApps;
        if (typeof methode !== 'function') return;
        try {
            Promise.resolve(methode.call(window.navigator)).then(function (liste) {
                if (liste && liste.length) marquerInstallee();
            }).catch(function () {});
        } catch (erreur) {}
    }

    function ajusterPosition() {
        var bandeau = document.getElementById('cookie-consent');
        var decalage = (bandeau && !bandeau.hidden && bandeau.offsetHeight > 0)
            ? bandeau.offsetHeight + 16 : 0;
        bouton.style.bottom = (decalage + 12) + 'px';
        carte.style.bottom = (decalage + 76) + 'px';
    }

    function afficherRappel() {
        if (dejaInstallee()) return;
        ajusterPosition();
        bouton.hidden = false;
    }

    function ouvrirCarte() {
        if (dejaInstallee()) return;
        ajusterPosition();
        carte.hidden = false;
        bouton.hidden = true;
    }

    function fermerCarte() {
        carte.hidden = true;
        afficherRappel();
    }

    function planifier() {
        window.clearTimeout(minuterie);
        minuterie = window.setTimeout(afficherRappel, DELAI);
    }

    function aideManuelle() {
        var action = carte.querySelector('[data-pwa-install]');
        var aide = carte.querySelector('[data-pwa-manual]');
        if (action) action.hidden = true;
        if (aide) aide.hidden = false;
    }

    function installer() {
        if (!invitation) {
            aideManuelle();
            return;
        }
        var action = carte.querySelector('[data-pwa-install]');
        if (action) action.disabled = true;
        invitation.prompt();
        invitation.userChoice.then(function (choix) {
            invitation = null;
            if (choix && choix.outcome === 'accepted') {
                marquerInstallee();
            } else {
                fermerCarte();
            }
        }).catch(function () {
            invitation = null;
            fermerCarte();
        });
    }

    function consignesIos() {
        var texte = carte.querySelector('[data-pwa-text]');
        var consignes = carte.querySelector('[data-pwa-ios]');
        var action = carte.querySelector('[data-pwa-install]');
        if (texte) texte.hidden = true;
        if (consignes) consignes.hidden = false;
        if (action) action.hidden = true;
    }

    function estIosSafari() {
        var agent = window.navigator.userAgent || '';
        var ios = /iPad|iPhone|iPod/.test(agent)
            || (window.navigator.platform === 'MacIntel'
                && window.navigator.maxTouchPoints > 1);
        return ios && !/(CriOS|FxiOS|EdgiOS|OPiOS)/.test(agent);
    }

    if ('serviceWorker' in window.navigator
            && (window.location.protocol === 'https:'
                || /^(localhost|127\.0\.0\.1)$/.test(window.location.hostname))) {
        window.navigator.serviceWorker
            .register(carte.getAttribute('data-sw-url') || '/sw.js', { scope: '/' })
            .catch(function () { /* le rappel reste simplement informatif */ });
    }

    if (dejaInstallee()) return;

    if (estIosSafari()) consignesIos();
    verifierAppareils();

    if (window.MutationObserver) {
        var bandeau = document.getElementById('cookie-consent');
        if (bandeau) {
            new MutationObserver(ajusterPosition).observe(
                bandeau, { attributes: true, attributeFilter: ['hidden'] });
        }
    }
    window.addEventListener('resize', ajusterPosition);

    bouton.addEventListener('click', ouvrirCarte);

    carte.addEventListener('click', function (evenement) {
        if (evenement.target.closest('[data-pwa-dismiss]')) {
            fermerCarte();
            return;
        }
        if (evenement.target.closest('[data-pwa-install]')) {
            installer();
        }
    });

    window.addEventListener('beforeinstallprompt', function (evenement) {
        evenement.preventDefault();
        invitation = evenement;
        var action = carte.querySelector('[data-pwa-install]');
        var aide = carte.querySelector('[data-pwa-manual]');
        if (action) {
            action.hidden = false;
            action.disabled = false;
        }
        if (aide) aide.hidden = true;
        afficherRappel();
    });

    window.addEventListener('appinstalled', marquerInstallee);

    // Le rappel reste présent jusqu'à l'installation : « Plus tard » ne fait
    // que refermer la carte, le petit bouton revient immédiatement.
    planifier();
})();
