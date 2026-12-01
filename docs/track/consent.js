/*
 * Consent gate for Google Tag Manager (GTM-KHLK7VNR), which loads every tracker on marketbase.dev
 * (Google Analytics and PostHog).
 *
 * The Worker marks <html data-consent-region="eu"> for visitors from the EU, EEA, UK and
 * Switzerland. There, Tag Manager stays unloaded until the visitor accepts, and a small bar at the
 * bottom asks. Everywhere else Tag Manager loads at once (opt-out) and no bar appears; "Cookie
 * settings" in the footer opens the same bar so the visitor can turn tracking off.
 *
 * The x closes the bar and counts as Reject. The choice is kept for six months in the cc_cookie cookie.
 *
 * Tag Manager loads only on marketbase.dev itself. On the workers.dev preview and other hosts nothing
 * is tracked unless the address carries ?track=1 (kept for the tab), to test a tracking change.
 */
(function () {
  var GTM_ID = 'GTM-KHLK7VNR';
  var root = document.documentElement;
  var eu = root.getAttribute('data-consent-region') === 'eu';
  var PRIVACY = '' || root.getAttribute('data-privacy-url') || '';

  var live = /(^|\.)marketbase\.dev$/.test(location.hostname);
  try {
    if (/[?&]track=1(&|$)/.test(location.search)) sessionStorage.setItem('gtm-track', '1');
    if (sessionStorage.getItem('gtm-track') === '1') live = true;
  } catch (e) {}

  window.dataLayer = window.dataLayer || [];

  function loadGTM() {
    if (!live || window.__gtmLoaded) return;
    window.__gtmLoaded = true;
    window.dataLayer.push({ 'gtm.start': new Date().getTime(), event: 'gtm.js' });
    var s = document.createElement('script');
    s.async = true;
    s.src = 'https://www.googletagmanager.com/gtm.js?id=' + GTM_ID;
    document.head.appendChild(s);
  }

  function storedChoice() {
    try {
      var m = document.cookie.match(/(?:^|; )cc_cookie=([^;]*)/);
      if (!m) return null;
      var c = JSON.parse(decodeURIComponent(m[1]));
      return c && c.categories ? c.categories.indexOf('analytics') > -1 : null;
    } catch (e) {
      return null;
    }
  }

  function store(ok) {
    var v = encodeURIComponent(JSON.stringify({ categories: ok ? ['necessary', 'analytics'] : ['necessary'] }));
    document.cookie = 'cc_cookie=' + v + '; path=/; max-age=15552000; SameSite=Lax' + (location.protocol === 'https:' ? '; Secure' : '');
  }

  var choice = storedChoice();
  if (choice === true || (choice === null && !eu)) loadGTM();

  var css = '.gc-bar{position:fixed;left:50%;bottom:14px;transform:translateX(-50%);z-index:2147483000;box-sizing:border-box;' +
    'width:calc(100% - 24px);max-width:560px;display:flex;align-items:center;gap:10px;padding:9px 10px 9px 14px;' +
    'background:#111214;color:#d8dade;border:1px solid rgba(255,255,255,.14);border-radius:10px;' +
    'box-shadow:0 8px 28px rgba(0,0,0,.45);font:13px/1.35 Inter,system-ui,-apple-system,Segoe UI,sans-serif}' +
    '.gc-bar[hidden]{display:none}' +
    '.gc-bar p{margin:0;flex:1}' +
    '.gc-bar a{color:#fff;text-decoration:underline}' +
    '.gc-bar button{font:inherit;cursor:pointer;border-radius:6px;padding:5px 11px;white-space:nowrap;line-height:1.2}' +
    '.gc-bar .gc-ok{background:#0f766e;border:1px solid #0f766e;color:#FFFFFF;font-weight:600}' +
    '.gc-bar .gc-no{background:transparent;border:1px solid rgba(255,255,255,.28);color:#d8dade}' +
    '.gc-bar .gc-x{background:none;border:0;color:#9a9ea6;font-size:20px;line-height:1;padding:2px 6px}' +
    '.gc-bar .gc-x:hover{color:#fff}' +
    '@media(max-width:480px){.gc-bar{flex-wrap:wrap}.gc-bar p{flex-basis:100%;padding-right:22px}.gc-bar .gc-x{position:absolute;top:4px;right:4px}}' +
    '.gc-reopen{background:none;border:0;padding:0;margin:0 0 0 10px;font:inherit;color:inherit;opacity:.65;cursor:pointer;text-decoration:underline}' +
    '.gc-reopen:hover{opacity:1}' +
    '.gc-reopen-float{position:fixed;left:12px;bottom:8px;z-index:40;font-size:11px;font-family:Inter,system-ui,sans-serif;color:#8a8f98}';

  var bar;
  function build() {
    bar = document.createElement('div');
    bar.className = 'gc-bar';
    bar.setAttribute('role', 'dialog');
    bar.setAttribute('aria-label', 'Cookies');
    bar.hidden = true;
    bar.innerHTML = '<p>We use cookies to measure this site.' + (PRIVACY ? ' <a href="' + PRIVACY + '" target="_blank" rel="noopener">Privacy</a>' : '') + '</p>' +
      '<button type="button" class="gc-no">Reject</button><button type="button" class="gc-ok">Accept</button>' +
      '<button type="button" class="gc-x" aria-label="Close">&times;</button>';
    document.body.appendChild(bar);
    function decide(ok) {
      store(ok);
      bar.hidden = true;
      if (ok) loadGTM();
      else if (window.__gtmLoaded) window.location.reload();   // trackers that already ran cannot be unloaded
    }
    bar.querySelector('.gc-ok').onclick = function () { decide(true); };
    bar.querySelector('.gc-no').onclick = function () { decide(false); };
    bar.querySelector('.gc-x').onclick = function () { decide(false); };
  }

  function reopenLink() {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'gc-reopen';
    b.textContent = 'Cookie settings';
    b.onclick = function () { bar.hidden = false; };
    var f = document.querySelector('footer');
    if (f) {
      var host = f.querySelector('.row') || f;
      host.appendChild(b);
    } else {
      b.className += ' gc-reopen-float';
      document.body.appendChild(b);
    }
  }

  function start() {
    var st = document.createElement('style');
    st.textContent = css;
    document.head.appendChild(st);
    build();
    reopenLink();
    if (eu && choice === null) bar.hidden = false;
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
