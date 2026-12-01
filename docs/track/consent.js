/*
 * Consent gate for Google Tag Manager (GTM-KHLK7VNR), which loads every tracker on marketbase.dev
 * (Google Analytics and PostHog).
 *
 * The Worker marks <html data-consent-region="eu"> for visitors from the EU, EEA, UK and
 * Switzerland. There, Tag Manager stays unloaded until the visitor clicks "Accept all".
 * Everywhere else it loads at once (opt-out), and "Cookie settings" lets the visitor turn it off.
 *
 * Tag Manager loads only on marketbase.dev itself. On the workers.dev preview and other hosts nothing
 * is tracked unless the address carries ?track=1 (kept for the tab), to test a tracking change.
 */
(function () {
  var GTM_ID = 'GTM-KHLK7VNR';
  var CC_SRC = 'https://cdn.jsdelivr.net/npm/vanilla-cookieconsent@3.1.0/dist/cookieconsent.umd.js';
  var eu = document.documentElement.getAttribute('data-consent-region') === 'eu';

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

  // A choice already made is stored by CookieConsent in the cc_cookie cookie.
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

  var choice = storedChoice();
  if (choice === true || (choice === null && !eu)) loadGTM();

  var css = '#cc-main{--cc-font-family:Inter,system-ui,sans-serif;--cc-modal-border-radius:0;--cc-btn-border-radius:0;--cc-pm-toggle-border-radius:0;' +
    '--cc-bg:#0F0F0F;--cc-primary-color:#F6F7F8;--cc-secondary-color:#A4A8B0;--cc-link-color:#F6F7F8;' +
    '--cc-btn-primary-bg:#0f766e;--cc-btn-primary-border-color:#0f766e;--cc-btn-primary-color:#FFFFFF;' +
    '--cc-btn-primary-hover-bg:#0f766e;--cc-btn-primary-hover-border-color:#0f766e;--cc-btn-primary-hover-color:#FFFFFF;' +
    '--cc-btn-secondary-bg:#1E2025;--cc-btn-secondary-border-color:#2C2E35;--cc-btn-secondary-color:#F6F7F8;' +
    '--cc-btn-secondary-hover-bg:#2C2E35;--cc-btn-secondary-hover-border-color:#3A3D45;--cc-btn-secondary-hover-color:#F6F7F8;' +
    '--cc-separator-border-color:#2C2E35;--cc-cookie-category-block-bg:#0B0C0E;--cc-cookie-category-block-border:#2C2E35;' +
    '--cc-cookie-category-block-hover-bg:#17181D;--cc-cookie-category-block-hover-border:#2C2E35;' +
    '--cc-toggle-on-bg:#0f766e;--cc-toggle-off-bg:#4A4D55;--cc-toggle-on-knob-bg:#0B0C0E;--cc-toggle-off-knob-bg:#0B0C0E;' +
    '--cc-toggle-readonly-bg:#2C2E35;--cc-toggle-readonly-knob-bg:#6C707A;' +
    '--cc-section-category-border:#2C2E35;--cc-footer-bg:#0B0C0E;--cc-footer-color:#A4A8B0;--cc-footer-border-color:#2C2E35;' +
    '--cc-overlay-bg:rgba(0,0,0,.65)}' +
    '#cc-main *,#cc-main *::before,#cc-main *::after{border-radius:0!important}' +
    '#cc-main .cm,#cc-main .pm{box-shadow:0 0 0 1px rgba(255,255,255,.12),0 24px 60px -20px rgba(0,0,0,.9)}' +
    '.cc-reopen{position:fixed;right:12px;bottom:10px;z-index:40;background:none;border:0;padding:2px 4px;font:11px Inter,system-ui,sans-serif;color:#8a8f98;opacity:.7;cursor:pointer;text-decoration:underline}' +
    '.cc-reopen:hover{opacity:1}';

  function startBanner() {
    if (!window.CookieConsent) return;
    window.CookieConsent.run({
      mode: eu ? 'opt-in' : 'opt-out',
      autoShow: eu,
      revision: 1,
      guiOptions: {
        consentModal: { layout: 'box', position: 'bottom left' },
        preferencesModal: { layout: 'box' }
      },
      categories: {
        necessary: { enabled: true, readOnly: true },
        analytics: { enabled: !eu }
      },
      onConsent: function () {
        if (window.CookieConsent.acceptedCategory('analytics')) loadGTM();
      },
      onChange: function () {
        if (window.CookieConsent.acceptedCategory('analytics')) {
          loadGTM();
        } else if (window.__gtmLoaded) {
          // Trackers that already ran cannot be unloaded; a reload starts clean.
          window.location.reload();
        }
      },
      language: {
        default: 'en',
        translations: {
          en: {
            consentModal: {
              title: 'Cookies on this site',
              description: 'We use cookies and similar tools to measure the site and improve our marketing.',
              acceptAllBtn: 'Accept all',
              acceptNecessaryBtn: 'Reject all',
              showPreferencesBtn: 'Choose'
            },
            preferencesModal: {
              title: 'Cookie settings',
              acceptAllBtn: 'Accept all',
              acceptNecessaryBtn: 'Reject all',
              savePreferencesBtn: 'Save choices',
              closeIconLabel: 'Close',
              sections: [
                { title: 'Needed to run the site', description: 'Remembers your cookie choice. This always runs.', linkedCategory: 'necessary' },
                { title: 'Analytics and marketing', description: 'Measure visits and clicks, and support our marketing.', linkedCategory: 'analytics' },
                { title: 'More information', description: 'Analytics cookies are used only to count visits and clicks on this page. Choose Reject all to keep them off.' }
              ]
            }
          }
        }
      }
    });
    var b = document.createElement('button');
    b.className = 'cc-reopen';
    b.type = 'button';
    b.textContent = 'Cookie settings';
    b.onclick = function () { window.CookieConsent.showPreferences(); };
    document.body.appendChild(b);
  }

  function loadBanner() {
    var st = document.createElement('style');
    st.textContent = css;
    document.head.appendChild(st);
    var s = document.createElement('script');
    s.src = CC_SRC;
    s.onload = startBanner;
    document.head.appendChild(s);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', loadBanner);
  } else {
    loadBanner();
  }
})();
