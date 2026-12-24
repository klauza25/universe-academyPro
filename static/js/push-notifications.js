/* Abonnement Web Push : notifications système et sonnerie même hors de l'app.
   L'utilisateur autorise une fois ; le navigateur garde l'abonnement et le
   service worker affiche l'alerte même quand l'onglet/PWA est fermé. */
(function () {
    'use strict';

    if (!('serviceWorker' in navigator) || !('PushManager' in window)
            || !('Notification' in window)) {
        return;
    }

    var bouton = document.getElementById('ua-push-enable');
    var sonBouton = document.getElementById('ua-son-btn');
    var clePublique = null;

    function csrf() {
        var cookie = document.cookie.split('; ').find(function (c) {
            return c.indexOf('csrftoken=') === 0;
        });
        return cookie ? decodeURIComponent(cookie.split('=')[1]) : '';
    }

    function sonActive() {
        try { return localStorage.getItem('ua-son') !== 'off'; }
        catch (erreur) { return true; }
    }

    function urlBase64ToUint8Array(base64) {
        var remplissage = '='.repeat((4 - base64.length % 4) % 4);
        var brut = atob((base64 + remplissage).replace(/-/g, '+').replace(/_/g, '/'));
        var sortie = new Uint8Array(brut.length);
        for (var i = 0; i < brut.length; i += 1) {
            sortie[i] = brut.charCodeAt(i);
        }
        return sortie;
    }

    function post(url, corps) {
        return fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrf(),
            },
            body: JSON.stringify(corps),
        });
    }

    function afficherBouton(montrer) {
        if (bouton) { bouton.hidden = !montrer; }
    }

    async function synchroniser() {
        if (Notification.permission !== 'granted') {
            afficherBouton(true);
            return;
        }
        try {
            if (!clePublique) {
                var rep = await fetch('/dashboard/notifications/push/key/', {
                    credentials: 'same-origin',
                });
                if (!rep.ok) { return; }
                clePublique = (await rep.json()).public_key;
            }
            if (!clePublique) { return; }
            var inscription = await navigator.serviceWorker.ready;
            var abonnement = await inscription.pushManager.getSubscription();
            if (!abonnement) {
                abonnement = await inscription.pushManager.subscribe({
                    userVisibleOnly: true,
                    applicationServerKey: urlBase64ToUint8Array(clePublique),
                });
            }
            await post('/dashboard/notifications/push/subscribe/', {
                subscription: abonnement.toJSON(),
                sound: sonActive(),
                device_label: navigator.userAgent.slice(0, 150),
            });
            afficherBouton(false);
        } catch (erreur) {
            afficherBouton(true);
        }
    }

    if (bouton) {
        bouton.addEventListener('click', async function () {
            var autorisation = await Notification.requestPermission();
            if (autorisation === 'granted') {
                await synchroniser();
            }
        });
    }

    if (sonBouton) {
        sonBouton.addEventListener('click', function () {
            window.setTimeout(function () {
                post('/dashboard/notifications/push/preference/', {
                    sound: sonActive(),
                }).catch(function () {});
            }, 50);
        });
    }

    synchroniser();
})();
