/* MarketBase homepage SQL sandbox.
 * Runs SQLite in the visitor's browser (sql.js, vendored in this folder) over a synthetic GTM dataset built
 * here from a fixed seed: 100 people, their enrichment calls, qualifier scores and routing decisions.
 * Nothing is sent anywhere: no network call is made after the page and the WASM file load. The data is invented.
 * Read-only: only SELECT / WITH / EXPLAIN statements run, and the database is switched to query_only.
 */
(function () {
  var box = document.getElementById('sbx');
  if (!box) return;
  var input = box.querySelector('textarea'), runBtn = box.querySelector('[data-run]'),
      out = box.querySelector('[data-out]'), status = box.querySelector('[data-status]'), db = null;

  function rng(seed) { var s = seed >>> 0; return function () { s = (s + 0x6D2B79F5) >>> 0; var t = s; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }
  function build(SQL) {
    var r = rng(11), pick = function (a) { return a[Math.floor(r() * a.length)]; };
    var first = ['Ava', 'Noah', 'Mia', 'Leo', 'Zoe', 'Eli', 'Ivy', 'Max', 'Uma', 'Sam', 'Ada', 'Ben', 'Cleo', 'Dev', 'Esi', 'Finn', 'Gia', 'Hugo', 'Isla', 'Jude'];
    var last = ['Marlow', 'Okafor', 'Lindqvist', 'Haddad', 'Castillo', 'Nakamura', 'Petrov', 'Osei', 'Brandt', 'Varga', 'Moreau', 'Iyer', 'Santos', 'Kowalski', 'Reyes', 'Tanaka', 'Walsh', 'Duarte', 'Novak', 'Ferrari'];
    var w1 = ['Bright', 'Quiet', 'North', 'Kite', 'Lumen', 'Ember', 'Tidal', 'Oak', 'Signal', 'Cobalt', 'Paper', 'Harbor'];
    var w2 = ['loop', 'forge', 'grid', 'works', 'stack', 'ledger', 'path', 'mill', 'lane', 'peak'];
    var titles = ['Head of Revenue Operations', 'VP Sales', 'Director of Demand Gen', 'GTM Engineer', 'Sales Operations Manager', 'CRO', 'Head of Growth', 'SDR Manager', 'Marketing Operations Lead'];
    var industries = ['Software', 'Fintech', 'Cybersecurity', 'Healthcare IT', 'Logistics', 'HR Tech'];
    var sources = ['apollo_pull_q3', 'csv_import', 'event_scan', 'referral_list'];
    var vendors = ['vendor_a', 'vendor_b', 'vendor_c'];
    var companies = []; for (var c = 0; c < 40; c++) companies.push({ name: pick(w1) + pick(w2) + ' ' + (c + 1), industry: pick(industries), headcount: Math.round(20 + r() * 980) });
    var d = new SQL.Database();
    d.run('CREATE TABLE leads(id INTEGER PRIMARY KEY, full_name TEXT, title TEXT, company TEXT, industry TEXT, headcount INTEGER, source TEXT, created_at TEXT);' +
          'CREATE TABLE enrichment_calls(id INTEGER PRIMARY KEY, lead_id INTEGER, vendor TEXT, success INTEGER, cost_credits REAL, from_cache INTEGER, fetched_at TEXT);' +
          'CREATE TABLE scores(lead_id INTEGER, qualifier TEXT, version INTEGER, score INTEGER, reason TEXT);' +
          'CREATE TABLE routing_decisions(lead_id INTEGER, decision TEXT, campaign TEXT, reason TEXT, decided_at TEXT);');
    var day = function (n) { var t = new Date(Date.UTC(2026, 7, 1) + n * 864e5); return t.toISOString().slice(0, 10); };
    var ec = 0;
    for (var i = 1; i <= 100; i++) {
      var co = companies[Math.floor(r() * companies.length)], created = Math.floor(r() * 50);
      d.run('INSERT INTO leads VALUES(?,?,?,?,?,?,?,?)', [i, pick(first) + ' ' + pick(last), pick(titles), co.name, co.industry, co.headcount, pick(sources), day(created)]);
      var calls = 1 + Math.floor(r() * 3);
      for (var k = 0; k < calls; k++) { var cached = k > 0 && r() < 0.5 ? 1 : 0, ok = r() < 0.88 ? 1 : 0; d.run('INSERT INTO enrichment_calls VALUES(?,?,?,?,?,?,?)', [++ec, i, pick(vendors), ok, cached ? 0 : (ok ? 1 : 0.2), cached, day(created + k)]); }
      var sc = Math.round(30 + r() * 70);
      d.run('INSERT INTO scores VALUES(?,?,?,?,?)', [i, 'icp', 3, Math.min(100, sc + 4), 'older rule']);
      var reason = co.headcount < 50 ? 'headcount under 50' : (sc > 80 ? 'strong ICP fit' : (sc > 60 ? 'partial fit' : 'weak fit'));
      d.run('INSERT INTO scores VALUES(?,?,?,?,?)', [i, 'icp', 4, sc, reason]);
      var dec = sc > 80 ? 'route' : (sc > 60 ? 'nurture' : 'suppress');
      d.run('INSERT INTO routing_decisions VALUES(?,?,?,?,?)', [i, dec, dec === 'route' ? 'q3_outbound' : (dec === 'nurture' ? 'newsletter' : 'none'), 'icp v4 score ' + sc, day(created + 3)]);
    }
    d.run('PRAGMA query_only = ON');
    return d;
  }
  function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function show(res) {
    if (!res.length) { out.innerHTML = '<p class="sbx-m">The query ran and returned no rows.</p>'; return; }
    var r = res[res.length - 1], rows = r.values.slice(0, 200);
    out.innerHTML = '<div class="sbx-tw"><table><thead><tr>' + r.columns.map(function (c) { return '<th>' + esc(c) + '</th>'; }).join('') + '</tr></thead><tbody>' +
      rows.map(function (v) { return '<tr>' + v.map(function (x) { return '<td>' + (x === null ? '<i>null</i>' : esc(x)) + '</td>'; }).join('') + '</tr>'; }).join('') + '</tbody></table></div>' +
      '<p class="sbx-m">' + r.values.length + ' row' + (r.values.length === 1 ? '' : 's') + (r.values.length > 200 ? ', first 200 shown' : '') + '</p>';
  }
  function run() {
    if (!db) return;
    var q = input.value.trim().replace(/;+\s*$/, '');
    if (!/^(select|with|explain)\b/i.test(q) || q.indexOf(';') !== -1) { out.innerHTML = '<p class="sbx-e">Read-only: one SELECT (or WITH) statement at a time.</p>'; return; }
    try { show(db.exec(q)); } catch (e) { out.innerHTML = '<p class="sbx-e">' + esc(e.message) + '</p>'; }
  }
  runBtn.addEventListener('click', run);
  input.addEventListener('keydown', function (e) { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') run(); });
  box.querySelectorAll('[data-q]').forEach(function (b) { b.addEventListener('click', function () { input.value = b.getAttribute('data-q'); run(); }); });
  var s = document.createElement('script'); s.src = '/sandbox/sql-wasm.js';
  s.onload = function () {
    initSqlJs({ locateFile: function (f) { return '/sandbox/' + f; } }).then(function (SQL) {
      db = build(SQL); status.textContent = 'Ready: 100 synthetic leads, 4 tables.'; runBtn.disabled = false; run();
    }).catch(function () { status.textContent = 'The sandbox could not load in this browser.'; });
  };
  s.onerror = function () { status.textContent = 'The sandbox could not load.'; };
  document.head.appendChild(s);
})();
