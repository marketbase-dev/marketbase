/*
 * Site events, as pushes to dataLayer. This file talks to no tracker: Tag Manager (loaded by
 * consent.js, only with consent) forwards them to Google Analytics and PostHog.
 *
 *   cta_click   a click on a link to the GitHub repository; place = "<path> <area>"
 */
(function () {
  var dl = window.dataLayer = window.dataLayer || [];
  var JOIN = /github\.com\/marketbase-dev\//;
  document.addEventListener('click', function (e) {
    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if (!a || !JOIN.test(a.getAttribute('href') || '')) return;
    var sec = a.closest('section[id]');
    var area = a.closest('header') ? 'nav' : a.closest('footer') ? 'footer' : sec ? sec.id : 'page';
    dl.push({ event: 'cta_click', place: location.pathname + ' ' + area });
  }, true);
})();
