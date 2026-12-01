/*
 * Worker in front of the static site. Two jobs:
 *
 * 1. HTML pages get <html data-consent-region="eu"> for visitors from the EU, EEA,
 *    UK and Switzerland, so track/consent.js holds Google Tag Manager back until the
 *    visitor accepts. Everywhere else it loads at once and the visitor can opt out.
 * 2. A path with no page and no file extension goes to the home page (302).
 *
 * Everything else is served from the static assets.
 */

// EU 27 + EEA (IS, LI, NO) + UK + Switzerland.
const CONSENT_COUNTRIES = new Set([
  'AT', 'BE', 'BG', 'HR', 'CY', 'CZ', 'DK', 'EE', 'FI', 'FR', 'DE', 'GR', 'HU',
  'IE', 'IT', 'LV', 'LT', 'LU', 'MT', 'NL', 'PL', 'PT', 'RO', 'SK', 'SI', 'ES',
  'SE', 'IS', 'LI', 'NO', 'GB', 'CH',
]);

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const res = await env.ASSETS.fetch(request);
    if (res.status === 404 && (request.method === 'GET' || request.method === 'HEAD') &&
        !/\.[A-Za-z0-9]+$/.test(url.pathname)) {
      return Response.redirect(new URL('/', url).toString(), 302);
    }
    if (!(res.headers.get('Content-Type') || '').includes('text/html')) return res;

    const region = CONSENT_COUNTRIES.has(request.cf?.country) ? 'eu' : 'other';
    const out = new HTMLRewriter()
      .on('html', {
        element: (el) => {
          el.setAttribute('data-consent-region', region);
          // Optional link to a privacy page, kept in the Worker's settings and not in this repository.
          if (env.PRIVACY_URL) el.setAttribute('data-privacy-url', env.PRIVACY_URL);
        },
      })
      .transform(res);
    const headers = new Headers(out.headers);
    // The region varies per visitor, so shared caches must not reuse the page.
    headers.set('Cache-Control', 'private, no-cache');
    return new Response(out.body, { status: out.status, headers });
  },
};
