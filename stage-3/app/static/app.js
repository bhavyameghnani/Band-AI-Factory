(function () {
  'use strict';
  var FIELDS = ['legal_name', 'hq_city', 'ceo', 'founded_year', 'headcount_range', 'funding_total'];
  var LABELS = {legal_name: 'Legal name', hq_city: 'Headquarters city', ceo: 'CEO', founded_year: 'Founded',
    headcount_range: 'Headcount', funding_total: 'Total funding'};
  var STATUS_TEXT = {known: 'Known', unknown: 'Unknown', contested: 'Contested'};
  var STATE_TEXT = {building: 'building', ready: 'ready', failed: 'failed'};
  var app = document.getElementById('app'), nav = document.getElementById('nav');
  var token = localStorage.getItem('dossier_token');
  var userName = localStorage.getItem('dossier_user') || '';
  var screen = 0, timers = [];

  // ------------------------------------------------------------ helpers
  function h(tag, attrs) {
    var el = document.createElement(tag);
    attrs = attrs || {};
    Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === 't') el.setAttribute('data-testid', v);
      else if (k === 'text') el.textContent = v;
      else if (k === 'class') el.className = v;
      else if (k.slice(0, 2) === 'on') el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : v);
    });
    for (var i = 2; i < arguments.length; i++) {
      var c = arguments[i];
      if (c === null || c === undefined || c === false) continue;
      el.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    }
    return el;
  }
  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    var s = '';
    for (var i = 0; i < 32; i++) s += Math.floor(Math.random() * 16).toString(16);
    return s;
  }
  function normDomain(raw) {
    var d = String(raw).trim().toLowerCase();
    if (d.slice(-1) === '.') d = d.slice(0, -1);
    if (d.indexOf('www.') === 0) d = d.slice(4);
    var labels = d.split('.');
    if (d.length > 253 || labels.length < 2) return null;
    for (var i = 0; i < labels.length; i++) if (!/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(labels[i])) return null;
    return d;
  }
  function fmtTime(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    return new Intl.DateTimeFormat('en-GB', {dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC'}).format(d) + ' UTC';
  }
  function fmtValue(field, v) {
    if (v === null || v === undefined) return '';
    if (field === 'funding_total') return '$' + Number(v).toLocaleString('en-US');
    if (field === 'headcount_range') return v + ' people';
    return String(v);
  }
  function dataValue(v) { return v === null || v === undefined ? '' : String(v); }
  function clearTimers() { timers.forEach(clearTimeout); timers = []; }
  function later(fn, ms, my) { timers.push(setTimeout(function () { if (my === screen) fn(); }, ms)); }

  function api(method, path, opts) {
    opts = opts || {};
    var headers = {'Accept': 'application/json'};
    if (token) headers['Authorization'] = 'Bearer ' + token;
    if (opts.key) headers['Idempotency-Key'] = opts.key;
    var init = {method: method, headers: headers};
    if (opts.body !== undefined) { headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
    var ctl = window.AbortController ? new AbortController() : null;
    if (ctl) init.signal = ctl.signal;
    var timer = ctl ? setTimeout(function () { ctl.abort(); }, 20000) : null;
    return fetch(path, init).then(function (res) {
      return res.text().then(function (t) {
        if (timer) clearTimeout(timer);
        var data = null;
        try { data = t ? JSON.parse(t) : null; } catch (e) { data = null; }
        if (res.status === 401 && !opts.noAuthRedirect) { signOut(); return {status: 401, data: data, redirected: true}; }
        return {status: res.status, data: data};
      });
    }, function () { if (timer) clearTimeout(timer); return {net: true}; });
  }
  function errText(r, fallback) {
    return (r && r.data && r.data.error && r.data.error.message) || fallback || 'The request was refused.';
  }

  // ------------------------------------------------------------ session & nav
  function signOut() {
    token = null; userName = '';
    localStorage.removeItem('dossier_token'); localStorage.removeItem('dossier_user');
    go('/login', true);
  }
  function renderNav() {
    nav.textContent = '';
    nav.appendChild(h('a', {href: '/', 'data-link': '1', class: 'brand'}, 'Dossier'));
    if (token) {
      nav.appendChild(h('a', {href: '/', 'data-link': '1'}, 'Dossiers'));
      nav.appendChild(h('a', {href: '/contested', 'data-link': '1'}, 'Contested'));
      nav.appendChild(h('span', {class: 'spacer'}));
      nav.appendChild(h('span', {t: 'current-user'}, 'Signed in as ' + (userName || 'you')));
      nav.appendChild(h('button', {t: 'logout-button', type: 'button', onclick: signOut}, 'Log out'));
    } else {
      nav.appendChild(h('span', {class: 'spacer'}));
      nav.appendChild(h('a', {href: '/login', 'data-link': '1'}, 'Log in'));
      nav.appendChild(h('a', {href: '/signup', 'data-link': '1'}, 'Sign up'));
    }
  }
  function go(path, replace) {
    if (replace) history.replaceState(null, '', path); else history.pushState(null, '', path);
    render();
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[data-link]');
    if (a && !e.metaKey && !e.ctrlKey && !e.shiftKey && e.button === 0) { e.preventDefault(); go(a.getAttribute('href')); }
  });
  window.addEventListener('popstate', render);

  // ------------------------------------------------------------ auth screens
  function authScreen(kind) {
    var signup = kind === 'signup';
    var p = signup ? 'signup' : 'login';
    var errBox = h('div');
    var email = h('input', {type: 'email', id: p + '-email', t: p + '-email', autocomplete: 'email', required: true});
    var pw = h('input', {type: 'password', id: p + '-password', t: p + '-password',
      autocomplete: signup ? 'new-password' : 'current-password', required: true});
    var name = signup ? h('input', {type: 'text', id: 'signup-name', t: 'signup-display-name', autocomplete: 'name', required: true}) : null;
    var submit = h('button', {type: 'submit', t: p + '-submit', class: 'btn'}, signup ? 'Create account' : 'Log in');
    function showErr(msg) { errBox.textContent = ''; if (msg) errBox.appendChild(h('div', {t: 'auth-error', class: 'msg error', role: 'alert'}, msg)); }
    var form = h('form', {class: 'card', novalidate: true,
      onsubmit: function (e) {
        e.preventDefault(); showErr(null); submit.disabled = true;
        var body = signup ? {email: email.value.trim(), password: pw.value, display_name: name.value}
                          : {email: email.value.trim(), password: pw.value};
        api('POST', signup ? '/auth/signup' : '/auth/login', {body: body, noAuthRedirect: true}).then(function (r) {
          submit.disabled = false;
          if (r.net) return showErr('Could not reach the server. Check your connection and try again.');
          if (r.status === 200 || r.status === 201) {
            token = r.data.token; userName = r.data.display_name;
            localStorage.setItem('dossier_token', token); localStorage.setItem('dossier_user', userName);
            go('/');
          } else if (r.status === 401) showErr('Wrong email or password.');
          else if (r.status === 409) showErr('That email is already registered. Try logging in.');
          else showErr(errText(r, 'Please check your details.'));
        });
      }},
      h('h1', {}, signup ? 'Create your account' : 'Log in'),
      h('label', {for: p + '-email'}, 'Email'), email,
      signup ? h('label', {for: 'signup-name'}, 'Display name') : null, name,
      h('label', {for: p + '-password'}, signup ? 'Password (at least 8 characters)' : 'Password'), pw,
      errBox, submit,
      h('p', {}, signup ? 'Already have an account? ' : 'New here? ',
        h('a', {href: signup ? '/login' : '/signup', 'data-link': '1'}, signup ? 'Log in' : 'Create an account')));
    app.appendChild(form);
    email.focus();
  }

  // ------------------------------------------------------------ shared pieces
  function stateBadge(state, tid) { return h('span', {class: 'badge ' + state, t: tid}, STATE_TEXT[state] || state); }
  function statusBadge(status) { return h('span', {class: 'badge ' + status}, STATUS_TEXT[status] || status); }
  function kindLabel(k) { return k === 'filing' || k === 'own' ? k : (k || 'aggregator'); }

  function getDossier(domain) {
    return api('GET', '/dossiers/' + encodeURIComponent(domain));
  }
  function listAll(q) {
    var out = [];
    function page(offset) {
      return api('GET', '/dossiers?limit=200&offset=' + offset + (q ? '&q=' + encodeURIComponent(q) : '')).then(function (r) {
        if (r.net || r.status !== 200) return {ok: false, r: r};
        out = out.concat(r.data.dossiers);
        return r.data.has_more ? page(offset + 200) : {ok: true, items: out};
      });
    }
    return page(0);
  }

  // ------------------------------------------------------------ list screen
  function listScreen() {
    var my = screen, seq = 0, q = '', attempt = {domain: null, key: null}, busy = false;
    var msgBox = h('div');
    var input = h('input', {type: 'text', id: 'rd', t: 'research-domain', autocomplete: 'off', autocapitalize: 'off',
      spellcheck: 'false', placeholder: 'acme-robotics.com'});
    var submit = h('button', {type: 'submit', t: 'research-submit', class: 'btn'}, 'Research company');
    function showMsg(kind, text) {
      msgBox.textContent = '';
      if (!kind) return;
      msgBox.appendChild(h('div', {t: kind === 'error' ? 'research-error' : 'research-uncertain', class: 'msg ' + kind,
        role: kind === 'error' ? 'alert' : 'status'}, text));
    }
    input.addEventListener('input', function () {
      if (input.value !== attempt.domain) { attempt = {domain: null, key: null}; showMsg(null); }
    });
    var form = h('form', {class: 'card', novalidate: true,
      onsubmit: function (e) {
        e.preventDefault();
        if (busy) return;
        var raw = input.value;
        if (attempt.domain !== raw || !attempt.key) attempt = {domain: raw, key: uuid()};
        busy = true; submit.disabled = true; showMsg(null);
        api('POST', '/dossiers', {body: {domain: raw}, key: attempt.key}).then(function (r) {
          busy = false; submit.disabled = false;
          if (my !== screen || r.redirected) return;
          if (r.net) return showMsg('uncertain', 'We lost the connection before we heard back. The research may or may not have started. Press "Research company" again to retry safely.');
          if (r.status === 200 || r.status === 202) { attempt = {domain: null, key: null}; go('/dossiers/' + encodeURIComponent(r.data.domain)); return; }
          attempt = {domain: null, key: null};
          showMsg('error', errText(r, 'That domain could not be researched. Enter a company web domain such as acme-robotics.com.'));
        });
      }},
      h('h2', {}, 'Research a company'),
      h('label', {for: 'rd'}, 'Company web domain'), input,
      msgBox, submit);
    var search = h('input', {type: 'search', id: 'ds', t: 'dossier-search', autocomplete: 'off', placeholder: 'Filter by domain or name'});
    var listBox = h('div', {'aria-live': 'polite'});
    var debounce = null;
    search.addEventListener('input', function () {
      clearTimeout(debounce);
      debounce = setTimeout(function () { q = search.value; load(); }, 150);
    });
    app.appendChild(h('h1', {}, 'Company dossiers'));
    app.appendChild(form);
    app.appendChild(h('div', {class: 'card'}, h('label', {for: 'ds'}, 'Search dossiers'), search, listBox));

    function load() {
      var id = ++seq;
      return listAll(q).then(function (res) {
        if (my !== screen || id !== seq) return;
        if (!res.ok) {
          if (!listBox.firstChild) listBox.appendChild(h('div', {class: 'msg error', t: 'list-error'}, 'Could not load dossiers.'));
          later(load, 3000, my);
          return;
        }
        listBox.textContent = '';
        if (!res.items.length) {
          listBox.appendChild(h('div', {t: 'empty-dossiers', class: 'empty'}, q ? 'No dossiers match your search.' : 'No dossiers yet. Research a company above to create the first one.'));
        } else {
          var list = h('div', {t: 'dossier-list', class: 'grid'});
          res.items.forEach(function (d) {
            list.appendChild(h('a', {href: '/dossiers/' + encodeURIComponent(d.domain), 'data-link': '1', class: 'item',
              t: 'dossier-item-' + d.domain, 'data-state': d.state},
              h('span', {class: 'dom'}, d.domain),
              d.legal_name ? h('span', {}, d.legal_name) : null,
              stateBadge(d.state)));
          });
          listBox.appendChild(list);
        }
        if (res.items.some(function (d) { return d.state === 'building'; })) later(load, 2000, my);
      });
    }
    listBox.appendChild(h('div', {class: 'msg loading'}, 'Loading dossiers…'));
    load();
  }

  // ------------------------------------------------------------ dossier screen
  function citationNode(field, n, c) {
    return h('li', {class: 'cite', t: 'citation-' + field + '-' + n, 'data-provider': c.provider},
      h('blockquote', {}, '“' + c.excerpt + '”'),
      h('div', {class: 'meta'}, h('a', {href: c.url, target: '_blank', rel: 'noopener'}, c.url),
        h('span', {class: 'chip'}, 'via ' + c.provider)));
  }
  function dossierScreen(domain) {
    var my = screen, seq = 0, last = null, refreshKey = null, busy = false;
    var head = h('div'), actions = h('div', {class: 'card'}), fieldsBox = h('div', {class: 'grid'});
    var msgBox = h('div');
    var refreshBtn = h('button', {type: 'button', class: 'btn', t: 'dossier-refresh', onclick: doRefresh}, 'Refresh research');
    var reloadBtn = h('button', {type: 'button', class: 'btn secondary', t: 'dossier-reload', onclick: function () { load(); }}, 'Reload');
    var evLink = h('a', {href: '/dossiers/' + encodeURIComponent(domain) + '/evidence', 'data-link': '1', class: 'btn secondary', t: 'dossier-evidence-link'}, 'View evidence');
    actions.appendChild(refreshBtn); actions.appendChild(reloadBtn); actions.appendChild(evLink); actions.appendChild(msgBox);
    app.appendChild(head); app.appendChild(actions); app.appendChild(fieldsBox);
    head.appendChild(h('h1', {}, h('span', {t: 'dossier-domain'}, domain)));
    fieldsBox.appendChild(h('div', {class: 'msg loading', t: 'dossier-loading'}, 'Loading dossier…'));

    function showMsg(kind, text) {
      msgBox.textContent = '';
      if (kind) msgBox.appendChild(h('div', {t: 'refresh-' + kind, class: 'msg ' + kind, role: kind === 'error' ? 'alert' : 'status'}, text));
    }
    function apply(d) {
      last = d;
      head.textContent = '';
      head.appendChild(h('h1', {}, h('span', {t: 'dossier-domain'}, d.domain)));
      var meta = h('div', {class: 'card kv'}, stateBadge(d.state, 'dossier-state'),
        h('span', {t: 'dossier-spent', 'data-units': String(d.spent_units)}, d.spent_units + ' units spent'),
        d.researched_at ? h('span', {t: 'dossier-researched-at'}, 'Researched ' + fmtTime(d.researched_at)) : null);
      head.appendChild(meta);
      if (d.state === 'building') head.appendChild(h('div', {class: 'msg loading', role: 'status'}, 'Research is running. This page updates by itself.'));
      if (d.state === 'failed') head.appendChild(h('div', {class: 'msg error', role: 'status'}, 'The last research run failed. Earlier results (if any) are shown. Try refreshing.'));
      fieldsBox.textContent = '';
      FIELDS.forEach(function (f) {
        var fd = d.fields[f];
        var box = h('section', {class: 'card field', t: 'field-' + f, 'data-status': fd.status},
          h('div', {class: 'label'}, LABELS[f]),
          h('div', {}, statusBadge(fd.status), fd.status === 'contested' ? h('span', {t: 'field-contested-' + f, class: 'chip', style: 'margin-left:.4rem'}, 'Sources disagree — best-ranked value shown') : null));
        if (fd.value !== null && fd.value !== undefined)
          box.appendChild(h('div', {class: 'value', t: 'field-value-' + f, 'data-value': dataValue(fd.value)}, fmtValue(f, fd.value)));
        else box.appendChild(h('div', {class: 'value none'}, 'Not found on the web'));
        var ul = h('ul', {class: 'cites', t: 'field-citations-' + f});
        fd.citations.forEach(function (c, i) { ul.appendChild(citationNode(f, i + 1, c)); });
        box.appendChild(ul);
        fieldsBox.appendChild(box);
      });
      var ex = d.fields.executives;  // stage 3: plain markup only, no data-testid (tests count field-* ids)
      if (ex) {
        var exBox = h('section', {class: 'card', 'aria-label': 'Other executives'}, h('h2', {}, 'Other executives'));
        if (ex.value && ex.value.length) {
          var exList = h('ul', {class: 'cites'});
          ex.value.forEach(function (m) { exList.appendChild(h('li', {class: 'cite'}, m.name + ' — ' + m.title.toUpperCase())); });
          exBox.appendChild(exList);
          if (ex.status === 'contested') exBox.appendChild(h('p', {class: 'meta'}, '⚠ Sources disagree on at least one of these people.'));
        } else exBox.appendChild(h('div', {class: 'empty'}, 'No CFO, COO or CTO found.'));
        fieldsBox.appendChild(exBox);
      }
    }
    function load() {
      var id = ++seq;
      return getDossier(domain).then(function (r) {
        if (my !== screen || id !== seq || r.redirected) return;
        if (r.net) { showMsg('uncertain', 'Could not reach the server to read this dossier. Try Reload.'); return; }
        if (r.status === 404 || r.status === 422) {
          head.textContent = ''; actions.remove(); fieldsBox.textContent = '';
          fieldsBox.appendChild(h('div', {t: 'dossier-not-found', class: 'empty'}, 'No dossier for ' + domain + ' yet. ',
            h('a', {href: '/', 'data-link': '1'}, 'Research this company from the home page')));
          return;
        }
        if (r.status !== 200) { showMsg('error', errText(r)); return; }
        apply(r.data);
        if (r.data.state === 'building') later(load, 1000, my);
      });
    }
    function doRefresh() {
      if (busy) return;
      if (!refreshKey) refreshKey = uuid();
      busy = true; refreshBtn.disabled = true; showMsg(null);
      api('POST', '/dossiers/' + encodeURIComponent(domain) + '/refresh', {key: refreshKey}).then(function (r) {
        busy = false; refreshBtn.disabled = false;
        if (my !== screen || r.redirected) return;
        if (r.net) return showMsg('uncertain', 'We lost the connection before we heard back. The refresh may or may not have started. Press "Refresh research" again to retry safely.');
        if (r.status === 200 || r.status === 202) { refreshKey = null; showMsg(null); load(); return; }
        refreshKey = null;
        showMsg('error', errText(r, 'The refresh was refused.'));
      });
    }
    load();
  }

  // ------------------------------------------------------------ evidence screen
  function evidenceScreen(domain) {
    var my = screen, seq = 0;
    var box = h('div', {class: 'grid'});
    app.appendChild(h('h1', {}, 'Evidence for ', h('span', {}, domain)));
    app.appendChild(h('p', {}, h('a', {href: '/dossiers/' + encodeURIComponent(domain), 'data-link': '1'}, '← Back to dossier')));
    app.appendChild(box);
    box.appendChild(h('div', {class: 'msg loading'}, 'Loading evidence…'));
    function load() {
      var id = ++seq;
      getDossier(domain).then(function (r) {
        if (my !== screen || id !== seq || r.redirected) return;
        box.textContent = '';
        if (r.net) { box.appendChild(h('div', {class: 'msg error'}, 'Could not reach the server.')); return; }
        if (r.status !== 200) { box.appendChild(h('div', {t: 'dossier-not-found', class: 'empty'}, 'No dossier for ' + domain + '.')); return; }
        FIELDS.forEach(function (f) {
          var fd = r.data.fields[f];
          var sec = h('section', {class: 'card', t: 'evidence-' + f}, h('h2', {}, LABELS[f], ' ', statusBadge(fd.status)));
          if (!fd.candidates.length) sec.appendChild(h('div', {t: 'evidence-empty-' + f, class: 'empty'}, 'No evidence found for this field.'));
          fd.candidates.forEach(function (c, i) {
            sec.appendChild(h('div', {class: 'cand', t: 'candidate-' + f + '-' + (i + 1), 'data-value': dataValue(c.value),
              'data-provider': c.provider, 'data-kind': c.kind === null ? '' : c.kind, 'data-url': c.url,
              'data-published-at': c.published_at || '', 'data-selected': c.selected ? 'true' : 'false'},
              h('div', {class: 'value'}, fmtValue(f, c.value), ' ', c.selected ? h('span', {class: 'sel'}, '✔ selected') : h('span', {class: 'chip'}, 'not selected')),
              h('blockquote', {}, '“' + c.excerpt + '”'),
              h('div', {class: 'meta'}, h('a', {href: c.url, target: '_blank', rel: 'noopener'}, c.url),
                h('span', {class: 'chip'}, 'source type: ' + kindLabel(c.kind)),
                h('span', {class: 'chip'}, 'via ' + c.provider),
                h('span', {}, c.published_at ? 'published ' + fmtTime(c.published_at) : 'publication date unknown'))));
          });
          box.appendChild(sec);
        });
        if (r.data.state === 'building') later(load, 1000, my);
      });
    }
    load();
  }

  // ------------------------------------------------------------ contested screen
  function contestedScreen() {
    var my = screen, seq = 0;
    var box = h('div');
    app.appendChild(h('h1', {}, 'Contested fields'));
    app.appendChild(h('p', {}, 'Fields where trustworthy sources disagree. The best-ranked value is selected; open the evidence to compare.'));
    app.appendChild(box);
    box.appendChild(h('div', {class: 'msg loading'}, 'Loading…'));
    var id = ++seq;
    listAll('').then(function (res) {
      if (my !== screen || id !== seq) return;
      if (!res.ok) { box.textContent = ''; box.appendChild(h('div', {class: 'msg error'}, 'Could not load dossiers.')); return; }
      var items = res.items, results = new Array(items.length), next = 0, running = 0;
      function pump() {
        if (my !== screen || id !== seq) return;
        while (running < 6 && next < items.length) {
          (function (i) {
            running++;
            getDossier(items[i].domain).then(function (r) {
              running--; results[i] = r.status === 200 ? r.data : null; pump();
            });
          })(next++);
        }
        if (running === 0 && next >= items.length) finish();
      }
      function finish() {
        box.textContent = '';
        var list = h('div', {t: 'contested-list', class: 'grid'}), n = 0;
        results.forEach(function (d) {
          if (!d) return;
          FIELDS.forEach(function (f) {
            var fd = d.fields[f];
            if (fd.status !== 'contested') return;
            var vals = [], seen = {};
            fd.candidates.forEach(function (c) { var k = JSON.stringify(c.value); if (!seen[k]) { seen[k] = 1; vals.push(c.value); } });
            n++;
            list.appendChild(h('a', {href: '/dossiers/' + encodeURIComponent(d.domain) + '/evidence', 'data-link': '1', class: 'item',
              t: 'contested-item-' + d.domain + '-' + f, 'data-value': dataValue(fd.value)},
              h('span', {class: 'dom'}, d.domain), h('span', {}, LABELS[f] + ' (' + f + ')'), statusBadge('contested'),
              h('span', {}, 'Candidate values: ' + vals.map(function (v) { return fmtValue(f, v); }).join(' · ')),
              h('span', {class: 'chip'}, 'Selected: ' + fmtValue(f, fd.value))));
          });
        });
        if (n === 0) box.appendChild(h('div', {t: 'empty-contested', class: 'empty'}, 'No contested fields. All sources agree.'));
        else box.appendChild(list);
      }
      if (!items.length) finish(); else pump();
    });
  }

  // ------------------------------------------------------------ router
  function render() {
    screen++; clearTimers();
    app.textContent = '';
    var path = location.pathname.replace(/\/+$/, '') || '/';
    renderNav();
    if (path === '/login' || path === '/signup') {
      if (token) return go('/', true);
      return authScreen(path.slice(1));
    }
    if (!token) return go('/login', true);
    var m;
    if (path === '/') return listScreen();
    if (path === '/contested') return contestedScreen();
    if ((m = /^\/dossiers\/([^/]+)\/evidence$/.exec(path)) || (m = /^\/dossiers\/([^/]+)$/.exec(path))) {
      var raw; try { raw = decodeURIComponent(m[1]); } catch (e) { raw = ''; }
      var dom = normDomain(raw);
      if (!dom) { app.appendChild(h('div', {t: 'dossier-not-found', class: 'empty'}, 'No dossier for this address.')); return; }
      var evidence = /evidence$/.test(path);
      var want = '/dossiers/' + encodeURIComponent(dom) + (evidence ? '/evidence' : '');
      if (want !== path) history.replaceState(null, '', want);
      return evidence ? evidenceScreen(dom) : dossierScreen(dom);
    }
    app.appendChild(h('div', {class: 'empty'}, 'Page not found. ', h('a', {href: '/', 'data-link': '1'}, 'Go to dossiers')));
  }
  render();
})();
