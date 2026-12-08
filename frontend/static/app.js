/* Sabertask Sales: the whole SPA.
   No build step, no framework. Render functions return HTML strings and the
   handlers are delegated from a few roots.

   The one idea that runs through every view: a prospect's industry decides
   which rep owns it, so the industry is never implicit. Every row, card and
   feed item carries its colour and its name, and the industry filter is the
   first control everywhere. */

var state = {
  nav: 'today',
  meta: null,
  segments: [],        // active industry filter
  country: '',
  stage: '',
  owner: '',
  channel: '',
  q: '',
  scope: 'mine',       // Today: mine | team
  pipelineView: 'board',
  clientStatus: 'active',
  leadStatus: 'new',
  leadCountry: '',     // one country code, or empty for all
  leadSize: '',        // a key from LEAD_SIZE_BANDS
  leadContact: '',     // site | reach | both | none
  leadQ: '',           // name, town or street
  leadBrief: '',
  leadSearching: false,
  leadResult: null,   // what the last search reported back
  leadSearchId: null, // looking at one earlier search only
  data: {},
  drawer: null,
  drawerTab: 'overview'
};

/* ------------------------------------------------------------------ utils */

function esc(value) {
  return String(value === null || value === undefined ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/* The same lead on Google Maps.

   For a quarter of the leads the register holds no website, and for some of
   those there is nothing to hold: a small cleaning firm with a van and a
   Facebook page. The map listing is where the rest of it lives, opening hours,
   photos, reviews and often the site the register never got, so this is the
   second place to look before judging a fit.

   A plain search URL, no key and no API: name, street and city, which is
   enough to land on the right listing and harmless when it is not. */
function mapsLink(row) {
  var parts = [row.name, row.street, row.city].filter(function (bit) { return bit; });
  var query = encodeURIComponent(parts.join(', '));
  return '<a class="web-link" href="https://www.google.com/maps/search/?api=1&amp;query='
    + query + '" target="_blank" rel="noopener noreferrer"'
    + ' title="Look this one up on Google Maps">Maps'
    + '<span class="web-out" aria-hidden="true">\u2197</span></a>';
}

/* The 50-per-country ceiling, said the way it should be read: a limit of this
   trial, not of the product. One place, because it is claimed on three screens
   and a promise that reads differently in two of them is worse than no promise.

   What the number actually protects is in config.LEAD_CAP_PER_COUNTRY: the open
   map is run by volunteers and a search that pulls thousands of rows is a bad
   neighbour. Lifting it for real means a paid source, not a bigger number. */
function leadCapNote(cap, tail) {
  return 'This trial returns at most ' + num(cap || 50) + ' leads per country, '
    + (tail || '') + ' The full version has no cap.';
}


/* The same deal in the customer's own CRM.

   Their reps work in HubSpot and this is where the two systems meet on the
   screen: one click from the prospect here to the record there. The link only
   appears once that record exists, because a dead link into somebody's CRM is
   worse than no link. */
function hubspotLink(hubspotId) {
  var hs = state.meta && state.meta.hubspot;
  if (!hubspotId || !hs || !hs.portal_id) return '';
  return ' <a class="web-link" target="_blank" rel="noopener noreferrer" href="'
    + 'https://app.hubspot.com/contacts/' + esc(hs.portal_id) + '/deal/'
    + esc(hubspotId) + '">HubSpot<span class="web-out" aria-hidden="true">\u2197</span></a>';
}

/* A lead's website, as a link that actually opens.

   OpenStreetMap and the business registers both hold the site as people write
   it on a van: "www.anccom.be/", "clean-wise.be". Put that straight into an
   href and the browser reads it as a path on OUR host, so the rep clicks the
   site of a prospect and lands on our own login screen. That is the whole bug:
   the link was there, it just pointed inward. Everything stored without a
   scheme gets https:// here, at the last possible moment, so old rows work
   without touching what is in the database.

   The label is the bare domain, because the rep is scanning a column and
   "https://www." in front of fifty rows tells him nothing. */
function webLink(url, extra) {
  if (!url) return '';
  var full = /^https?:\/\//i.test(url) ? url : 'https://' + url;
  var label = String(url).replace(/^https?:\/\//i, '').replace(/^www\./i, '')
    .replace(/\/+$/, '');
  return '<a class="web-link" href="' + esc(full) + '" target="_blank"'
    + ' rel="noopener noreferrer" title="' + esc(full) + '">'
    + esc(label) + '<span class="web-out" aria-hidden="true">\u2197</span></a>'
    + (extra || '');
}

/* Every amount the API sends is in the base currency. It is converted here, at
   the last possible moment, so switching what you read the pipeline in never
   touches what is stored or what anybody else sees. */
function fx() {
  return (state.meta && state.meta.currency)
    || { per_base: 1, symbol: 'kr' };
}

/* A whole number the way people here read it: 10.000, with a dot between the
   thousands, so a count of twelve thousand is not taken for twelve. Anything
   that is not a whole number (a percentage with a decimal, a dash for "not
   known") is left exactly as it came. */
function num(value) {
  if (value === null || value === undefined || value === '') return '';
  var n = Number(value);
  if (!isFinite(n) || Math.round(n) !== n) return String(value);
  var digits = String(Math.abs(n)).replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  return (n < 0 ? '-' : '') + digits;
}

function money(amount) {
  var rate = fx();
  var whole = Math.round((amount || 0) * rate.per_base);
  return num(whole) + ' ' + rate.symbol;
}

function moneyShort(amount) {
  var rate = fx();
  var n = Math.round((amount || 0) * rate.per_base);
  if (n >= 1000000) return (n / 1000000).toFixed(1).replace('.', ',') + 'M ' + rate.symbol;
  if (n >= 1000) return Math.round(n / 1000) + 'k ' + rate.symbol;
  return n + ' ' + rate.symbol;
}

function api(path, options) {
  options = options || {};
  if (options.body && typeof options.body !== 'string') {
    options.body = JSON.stringify(options.body);
    options.headers = { 'Content-Type': 'application/json' };
  }
  return fetch(path, options).then(function (res) {
    if (res.status === 401) { window.location.href = '/login'; throw new Error('auth'); }
    if (!res.ok) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        throw new Error(data.detail || ('Request failed: ' + res.status));
      });
    }
    return res.status === 204 ? null : res.json();
  });
}

function toast(message) {
  var el = document.getElementById('toast');
  el.textContent = message;
  el.classList.add('on');
  clearTimeout(el._timer);
  el._timer = setTimeout(function () { el.classList.remove('on'); }, 2600);
}

function qs(extra) {
  var parts = [];
  if (state.segments.length) parts.push('segment=' + state.segments.join(','));
  if (state.country) parts.push('country=' + state.country);
  if (state.q) parts.push('q=' + encodeURIComponent(state.q));
  if (extra) parts.push(extra);
  return parts.length ? '?' + parts.join('&') : '';
}

function initials(name) {
  return (name || '?').split(' ').slice(0, 2).map(function (p) { return p[0]; }).join('').toUpperCase();
}

function avatar(user, size) {
  if (!user) return '<span class="avatar" style="background:#cbd5e1">?</span>';
  var style = 'background:' + user.color;
  if (size) style += ';width:' + size + 'px;height:' + size + 'px;flex:0 0 ' + size + 'px';
  return '<span class="avatar" style="' + style + '" title="' + esc(user.name) + '">'
    + esc(user.initials || initials(user.name)) + '</span>';
}

/* The segment chip. Used everywhere; this is the thing that makes a lead's
   industry readable at a glance. */
function segTag(item) {
  if (!item || !item.segment_short) return '';
  return '<span class="seg-tag" style="background:' + item.segment_color + '18;color:'
    + item.segment_color + '"><span class="dot" style="background:'
    + item.segment_color + '"></span>' + esc(item.segment_short) + '</span>';
}

function dueTag(dateString) {
  if (!dateString) return '<span class="due">no date</span>';
  var due = new Date(dateString + 'T00:00:00');
  var today = new Date(); today.setHours(0, 0, 0, 0);
  var days = Math.round((due - today) / 86400000);
  if (days < 0) return '<span class="due over">' + (-days) + 'd late</span>';
  if (days === 0) return '<span class="due today">today</span>';
  if (days === 1) return '<span class="due">tomorrow</span>';
  return '<span class="due">in ' + days + 'd</span>';
}

function stageTag(deal) {
  var cls = ['won', 'lost', 'trial', 'proposal', 'nurture'].indexOf(deal.stage) >= 0 ? ' ' + deal.stage : '';
  return '<span class="stage-tag' + cls + '">' + esc(deal.stage_label) + '</span>';
}

function option(list, value, keyName, labelName) {
  return list.map(function (item) {
    var key = item[keyName || 'key'];
    return '<option value="' + esc(key) + '"' + (String(value) === String(key) ? ' selected' : '') + '>'
      + esc(item[labelName || 'label']) + '</option>';
  }).join('');
}

/* -------------------------------------------------------------- the shell */

/* The rail, in the order somebody actually works through it: what needs doing
   today, the board, the leads waiting to be judged, the clients. Reports and
   the company register sit lower because they are read rather than worked:
   Nurture answers "do we know this company" and keeps the facts a deal argues
   from, which is a question you ask now and then rather than all morning. */
var NAV = [
  { key: 'today', label: 'Today', icon: '<path d="M12 7v5l3 2"/><circle cx="12" cy="12" r="9"/>' },
  { key: 'pipeline', label: 'Pipeline', icon: '<rect x="3" y="4" width="5" height="16" rx="1"/><rect x="10" y="4" width="5" height="11" rx="1"/><rect x="17" y="4" width="4" height="7" rx="1"/>' },
  { key: 'leads', label: 'Leads', icon: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>' },
  { key: 'clients', label: 'Clients', icon: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/>' },
  { key: 'reports', label: 'Reports', icon: '<path d="M3 3v18h18M7 15l4-5 3 3 5-7"/>' },
  { key: 'companies', label: 'Nurture', icon: '<path d="M3 21h18M5 21V7l7-4 7 4v14M9 21v-5h6v5"/>' },
  { key: 'settings', label: 'Settings', icon: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.6 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9c.14.35.37.65.67.86.3.2.65.32 1 .33H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>' }
];

function renderRail() {
  var due = (state.data.today && state.data.today.due_now) || 0;
  var html = '<img class="mark" src="/assets/sabertask-mark.png" alt="">';
  NAV.forEach(function (item) {
    var badge = (item.key === 'today' && due) ? '<span class="badge">' + due + '</span>' : '';
    html += '<button data-nav="' + item.key + '" class="' + (state.nav === item.key ? 'on' : '') + '" title="'
      + item.label + '"><svg viewBox="0 0 24 24">' + item.icon + '</svg>'
      + '<span class="label">' + item.label + '</span>' + badge + '</button>';
  });
  html += '<div class="spacer"></div>';
  if (state.meta) {
    html += '<div class="me" style="background:' + state.meta.me.color + '" title="'
      + esc(state.meta.me.name) + '">' + esc(state.meta.me.initials) + '</div>';
    html += '<button data-act="logout" title="Sign out"><svg viewBox="0 0 24 24">'
      + '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/></svg></button>';
  }
  document.getElementById('rail').innerHTML = html;
}

/* The desk strip: which industry sits on whose desk. Clicking one filters
   every view to that industry. */
/* The strip in the chrome: whose patch each country is.

   It used to be the industry desks, one rep per industry, which is not how
   this floor is cut. A regional manager covers a country and everything in it,
   so that is what sits here, and clicking one filters the screen to that
   country. A country nobody covers says so, because its leads land on whoever
   adds them rather than on a desk. */
function renderDesk() {
  if (!state.meta) return;
  var html = '<span class="desk-label">Regions</span>';
  (state.meta.region_desk || []).forEach(function (row) {
    var on = state.country === row.code;
    // Pressing the chosen country again lets go of it, so the title says
    // which of the two a click is about to do.
    html += '<button class="desk-pill' + (on ? ' on' : '') + '" data-region="'
      + esc(row.code) + '" aria-pressed="' + (on ? 'true' : 'false') + '" title="'
      + esc(on ? 'Showing ' + row.label + ' only. Click to show every region again.'
               : 'Show ' + row.label + ' only') + '">'
      + (on ? '<span class="pick-mark" aria-hidden="true">\u2713</span>' : '')
      + '<span class="seg">' + esc(row.flag) + ' ' + esc(row.label) + '</span>'
      + '<span class="rep">'
      + esc(row.owner ? row.owner.name.split(' ')[0] : 'nobody') + '</span>'
      + (row.people > 1 ? '<span class="n">' + row.people + '</span>' : '')
      + '</button>';
  });
  if (state.country) {
    html += '<button class="btn ghost sm" data-region="">Clear</button>';
  }
  var desk = document.getElementById('desk');
  desk.innerHTML = html;
  // With one region chosen the others step back, so the chosen one is the
  // only thing on the strip at full strength.
  desk.classList.toggle('has-pick', !!state.country);
  // On a narrow screen the strip scrolls sideways, and a chosen region that
  // sits off the edge would leave a row of faded pills and no sign of why.
  var chosen = desk.querySelector('.desk-pill.on');
  if (chosen) {
    var strip = desk.getBoundingClientRect();
    var pill = chosen.getBoundingClientRect();
    if (pill.left < strip.left + 8 || pill.right > strip.right - 8) {
      desk.scrollLeft += pill.left - strip.left - 70;
    }
  }
}

function segFilter() {
  if (!state.meta) return '';
  var html = '<div class="seg-filter">';
  state.meta.segments.forEach(function (seg) {
    var on = state.segments.indexOf(seg.key) >= 0;
    html += '<button class="seg-chip' + (on ? ' on' : '') + '" data-seg="' + seg.key + '"'
      + (seg.profile ? ' title="' + esc(seg.label + ' \u2014 ' + seg.profile) + '"' : '')
      + (on ? ' style="background:' + seg.color + '"' : '') + '>'
      + '<span class="dot" style="background:' + seg.color + '"></span>' + esc(seg.short) + '</button>';
  });
  return html + '</div><span class="divider"></span>';
}

// What each industry means, in Sabertask's own words. It sits on an empty
// Leads tab because that is the moment a rep has to decide what to type, and
// an industry name alone does not say who is behind it. The text is read off
// sabertask.com and lives in config.SEGMENTS, not here.
function segProfiles() {
  if (!state.meta || !state.meta.segments) return '';
  var ideal = state.meta.ideal_client;
  return '<div class="seg-profiles">'
    + '<div class="seg-profiles-head">Who we are looking for</div>'
    + (ideal && ideal.note
        ? '<div class="seg-profiles-ideal">' + esc(ideal.note)
          + '<span>' + esc(ideal.source || '') + '</span>'
          // The customers the profile was read off. They are named here and
          // nowhere else in the app: they are not prospects and must never
          // turn up in a pipeline or a mail queue.
          + ((ideal.examples || []).length
              ? '<span class="seg-profiles-eg">Read off: '
                + ideal.examples.map(function (eg) {
                    return esc(eg[0]) + ' (' + esc(eg[1]) + ', ' + eg[2] + ')';
                  }).join(' &middot; ')
                + '</span>'
              : '')
          + '</div>'
        : '')
    + state.meta.segments.filter(function (seg) { return seg.profile; })
        .map(function (seg) {
          return '<div class="seg-profile">'
            + '<div class="seg-profile-name"><span class="dot" style="background:'
            + seg.color + '"></span>' + esc(seg.label) + '</div>'
            + '<div class="seg-profile-text">' + esc(seg.profile) + '</div>'
            + (seg.pain
                ? '<div class="seg-profile-pain">' + esc(seg.pain) + '</div>'
                : '')
            + '</div>';
        }).join('')
    + '</div>';
}

/* Whether this person sees the whole floor (a manager or an admin) or only
   their own patch (a rep). The server decides what is sent; this only keeps
   filters off a rep's screen that could never show them anything. */
function seesAll() {
  var me = state.meta && state.meta.me;
  return !me || me.sees_all !== false;
}

function countrySelect() {
  // A rep picks among their own countries: the strip above already says
  // which those are, and another country would only filter to nothing.
  var countries = state.meta.countries;
  if (!seesAll()) {
    var own = (state.meta.region_desk || []).map(function (row) { return row.code; });
    countries = countries.filter(function (row) { return own.indexOf(row.key) >= 0; });
    if (countries.length < 2) return '';
  }
  return '<select data-filter="country"><option value="">All countries</option>'
    + option(countries, state.country) + '</select>';
}

function ownerSelect() {
  if (!seesAll()) return '';
  return '<select data-filter="owner"><option value="">All reps</option>'
    + state.meta.team.map(function (user) {
      return '<option value="' + user.id + '"' + (String(state.owner) === String(user.id) ? ' selected' : '')
        + '>' + esc(user.name) + '</option>';
    }).join('') + '</select>';
}

/* ------------------------------------------------------------------ TODAY */

var GROUP_TITLES = {
  overdue: 'Overdue', today: 'Today', week: 'This week',
  later: 'Later', no_date: 'No date'
};

function viewToday() {
  var data = state.data.today;
  if (!data) return '<div class="view"><div class="empty">Loading</div></div>';

  var html = '<div class="kpis">'
    + '<div class="kpi accent"><div class="k">Needs you now</div><div class="v">' + num(data.due_now)
    + '</div><div class="sub">' + num(data.counts.overdue) + ' overdue, ' + num(data.counts.today) + ' due today</div></div>'
    + '<div class="kpi"><div class="k">This week</div><div class="v">' + num(data.counts.week) + '</div></div>'
    + '<div class="kpi"><div class="k">Later</div><div class="v">' + num(data.counts.later) + '</div></div>'
    + '<div class="kpi"><div class="k">No date</div><div class="v">' + num(data.counts.no_date)
    + '</div><div class="sub">steps nobody has dated</div></div>'
    + '</div>';

  html += '<div class="filterbar">' + segFilter()
    + (seesAll()
        ? '<select data-filter="scope">'
          + '<option value="mine"' + (state.scope === 'mine' ? ' selected' : '') + '>My desk</option>'
          + '<option value="team"' + (state.scope === 'team' ? ' selected' : '') + '>Whole team</option>'
          + '</select>'
        : '')
    + '<button class="btn sm" data-act="new-task">+ Task</button></div>';

  html += '<div class="view">';
  var any = false;
  // What still has to be set up comes first. Worked out by the server from
  // the state it is about, so a task is gone the moment it is done: there is
  // nothing to tick off here.
  var setup = data.setup || [];
  if (setup.length) {
    any = true;
    html += '<div class="feed-group"><h2 style="margin-top:0">Set up first '
      + '<span class="count-pill">' + num(setup.length) + '</span></h2>';
    setup.forEach(function (task) {
      var go = task.link
        ? '<a class="btn primary sm" href="' + esc(task.link) + '">Do it</a>'
        : '<button class="btn primary sm" data-act="setup-open" data-panel="'
          + esc(task.panel || '') + '">Do it</button>';
      html += '<div class="feed-item setup-item">'
        + '<div class="seg-bar" style="background:var(--brand)"></div>'
        + '<div class="body"><div class="t">' + esc(task.title) + '</div>'
        + '<div class="m"><span>' + esc(task.why) + '</span>'
        + '<span class="kind-tag">' + (task.who === 'you' ? 'for you' : 'for an admin')
        + '</span></div></div>'
        + '<div class="right">' + go + '</div></div>';
    });
    html += '</div>';
  }
  ['overdue', 'today', 'week', 'later', 'no_date'].forEach(function (key) {
    var items = data.groups[key];
    if (!items.length) return;
    any = true;
    html += '<div class="feed-group"><h2 style="margin-top:0">' + GROUP_TITLES[key]
      + ' <span class="count-pill">' + num(items.length) + '</span></h2>';
    items.forEach(function (item) {
      html += '<div class="feed-item">'
        + '<div class="seg-bar" style="background:' + (item.segment_color || '#cbd5e1') + '"></div>'
        + '<div class="body" data-open-deal="' + (item.deal_id || '') + '" data-open-client="' + (item.client_id || '') + '">'
        + '<div class="t">' + esc(item.title) + '</div>'
        + '<div class="m">' + segTag(item)
        + '<strong>' + esc(item.company || '') + '</strong>'
        + (item.stage_label ? '<span>' + esc(item.stage_label) + '</span>' : '')
        + (item.mrr ? '<span>' + money(item.mrr) + ' / mo</span>' : '')
        + '<span class="kind-tag">' + esc(item.kind_label) + '</span>'
        + '</div></div>'
        + '<div class="right">' + (item.owner ? avatar(item.owner) : '') + dueTag(item.due_date)
        + '<button class="tick" data-complete="' + esc(item.id) + '" title="Done">'
        + '<svg viewBox="0 0 24 24"><path d="M4 12l6 6L20 6"/></svg></button>'
        + '</div></div>';
    });
    html += '</div>';
  });
  if (!any) html += '<div class="empty">Nothing waiting. Either a very good day or a very quiet one.</div>';
  return html + '</div>';
}

/* --------------------------------------------------------------- PIPELINE */

function viewPipeline() {
  var data = state.data.deals;
  if (!data) return '<div class="view"><div class="empty">Loading</div></div>';
  var totals = data.totals;

  var html = '<div class="kpis">'
    + '<div class="kpi accent"><div class="k">Open pipeline</div><div class="v">' + money(totals.mrr)
    + '</div><div class="sub">' + num(totals.count) + ' deals, monthly recurring</div></div>'
    + '<div class="kpi"><div class="k">Weighted</div><div class="v">' + money(totals.weighted)
    + '</div><div class="sub">by stage probability</div></div>'
    + '<div class="kpi"><div class="k">Contract value</div><div class="v">' + moneyShort(totals.acv)
    + '</div><div class="sub">over the full terms</div></div>';

  // Per-industry subtotals, all of them, three across and two down. An
  // industry with nothing in the pipeline keeps its tile: an empty one is the
  // answer to "where have we not started", and it is greyed, not hidden.
  html += '<div class="kpi-grid">';
  (data.by_segment || []).forEach(function (row) {
    html += '<div class="kpi-mini' + (row.count ? '' : ' none') + '" style="border-left-color:'
      + row.color + '" title="' + esc(row.label) + '">'
      + '<div class="k">' + esc(row.short) + '</div>'
      + '<div class="line"><span class="v">' + moneyShort(row.mrr) + '</span>'
      + '<span class="sub">' + (row.count
          ? num(row.count) + (row.count === 1 ? ' deal' : ' deals') : 'no deals yet')
      + '</span></div></div>';
  });
  html += '</div></div>';

  html += '<div class="filterbar">' + segFilter() + countrySelect() + ownerSelect()
    + '<select data-filter="channel"><option value="">All sources</option>'
    + option(state.meta.channels, state.channel) + '</select>'
    + '<span class="divider"></span>'
    + '<button class="btn sm' + (state.pipelineView === 'board' ? ' primary' : '') + '" data-view="board">Board</button>'
    + '<button class="btn sm' + (state.pipelineView === 'list' ? ' primary' : '') + '" data-view="list">List</button>'
    + '<span class="divider"></span>'
    + (state.draftingAll
      ? '<button class="btn sm busy" disabled><span class="spinner inline"></span>Writing the open mails</button>'
      : '<button class="btn sm" data-act="mail-draft-all" title="Write a first mail for every deal '
        + 'that has none yet. Each one is still read and sent by hand, on the deal itself.">'
        + 'Draft every open mail</button>')
    + '</div>';

  return html + (state.pipelineView === 'board' ? boardHtml(data) : dealListHtml(data));
}

function boardHtml(data) {
  var byStage = {};
  data.deals.forEach(function (deal) {
    (byStage[deal.stage] = byStage[deal.stage] || []).push(deal);
  });
  var stages = state.meta.board_stages.concat(['nurture', 'lost']);

  var html = '<div class="board">';
  stages.forEach(function (key) {
    var list = byStage[key] || [];
    var stage = state.meta.stages.concat(state.meta.extra_stages)
      .filter(function (s) { return s.key === key; })[0] || {};
    var label = stage.label || key;
    var sum = list.reduce(function (total, deal) { return total + deal.mrr; }, 0);
    html += '<div class="col" data-stage="' + key + '">'
      + '<h3' + (stage.hint ? ' title="' + esc(stage.hint) + '"' : '') + '>'
      + '<span>' + esc(label) + ' <span class="count-pill">' + num(list.length) + '</span></span>'
      + '<span class="col-mrr">' + moneyShort(sum) + '</span></h3>';
    list.forEach(function (deal) {
      html += '<div class="deal-card" draggable="true" data-deal="' + deal.id + '">'
        + '<div class="seg-bar" style="background:' + deal.segment_color + '"></div>'
        + '<div class="body">'
        + '<div class="title">' + esc(deal.company)
        + (deal.draft_waiting ? ' <span class="mail-dot" title="A mail is written and waiting">'
          + '\u2709</span>' : '') + '</div>'
        + '<div class="row">' + segTag(deal)
        + '<span class="meta">' + esc(deal.flag) + ' ' + esc(deal.city || '') + '</span></div>'
        + '<div class="row"><span class="mrr">' + money(deal.mrr) + '</span>'
        + '<span class="meta">/ mo &middot; ' + num(deal.seats) + ' users'
        + (deal.seats_estimated ? ' <span title="An estimate, not a count '
          + 'of their field staff">est.</span>' : '') + '</span></div>'
        + '<div class="row">' + (deal.owner ? avatar(deal.owner) : '')
        + (deal.next_action ? dueTag(deal.next_action_date) : '')
        + (deal.trial_day !== null && deal.trial_day !== undefined
          ? '<span class="meta">trial day ' + deal.trial_day + '</span>' : '')
        + '</div></div></div>';
    });
    if (!list.length) html += '<div style="padding:14px;color:#94a3b8;font-size:12px">Empty</div>';
    html += '</div>';
  });
  return html + '</div>';
}

function dealListHtml(data) {
  var html = '<div class="view"><div class="list-wrap"><table class="list"><thead><tr>'
    + '<th>Industry</th><th>Company</th><th>Stage</th><th class="hide-sm">Next step</th>'
    + '<th class="hide-sm">Owner</th><th class="num hide-sm">Users</th>'
    + '<th class="num">MRR</th></tr></thead><tbody>';
  data.deals.forEach(function (deal) {
    html += '<tr data-deal="' + deal.id + '">'
      + '<td><div class="seg-cell"><div class="seg-stripe" style="background:' + deal.segment_color
      + '"></div>' + segTag(deal) + '</div></td>'
      + '<td><div class="co-name">' + esc(deal.company)
      + (deal.draft_waiting ? ' <span class="mail-dot" title="A mail is written and waiting">'
        + '\u2709</span>' : '') + '</div>'
      + '<div class="co-sub">' + esc(deal.flag) + ' ' + esc(deal.city || '') + ' &middot; '
      + esc(deal.channel_label) + '</div></td>'
      + '<td>' + stageTag(deal) + '<div class="co-sub">' + deal.days_in_stage + 'd in stage</div></td>'
      + '<td class="hide-sm">' + (deal.next_action
        ? esc(deal.next_action) + ' ' + dueTag(deal.next_action_date)
        : '<span style="color:#94a3b8">nothing planned</span>') + '</td>'
      + '<td class="hide-sm"><div class="owner-cell">' + avatar(deal.owner)
      + '<span>' + esc(deal.owner ? deal.owner.name.split(' ')[0] : '') + '</span></div></td>'
      + '<td class="num hide-sm">' + deal.seats
      + (deal.seats_estimated ? ' <span class="co-sub" style="margin:0">est.</span>' : '')
      + '</td>'
      + '<td class="num"><strong>' + money(deal.mrr) + '</strong></td></tr>';
  });
  if (!data.deals.length) html += '<tr><td colspan="7"><div class="empty">No deals match this filter.</div></td></tr>';
  return html + '</tbody></table></div></div>';
}

/* -------------------------------------------------------------- COMPANIES */

function viewCompanies() {
  var data = state.data.companies;
  if (!data) return '<div class="view"><div class="empty">Loading</div></div>';

  var html = '<div class="kpis">';
  data.by_segment.forEach(function (row) {
    html += '<div class="kpi" style="border-left:4px solid ' + row.color + '">'
      + '<div class="k">' + esc(row.short) + '</div><div class="v">' + row.count
      + '</div><div class="sub">' + moneyShort(row.mrr) + ' open</div></div>';
  });
  html += '</div>';

  html += '<div class="filterbar">' + segFilter() + countrySelect() + ownerSelect()
    + '<button class="btn sm" data-act="new-company">+ Company</button></div>'
    + '<div class="view" style="padding-bottom:0"><div class="co-sub">Everything '
    + 'parked for later: a deal somebody set aside, a deal that was lost, and a '
    + 'client who left. What is still being worked sits on the board, and a '
    + 'paying client sits under Clients.</div></div>';

  html += '<div class="view"><div class="list-wrap"><table class="list"><thead><tr>'
    + '<th>Industry</th><th>Company</th><th class="hide-sm">Field staff</th>'
    + '<th class="hide-sm">Runs today</th><th class="hide-sm">Stage</th>'
    + '<th class="hide-sm">Owner</th>'
    + '<th class="num">Open MRR</th></tr></thead><tbody>';
  data.companies.forEach(function (company) {
    html += '<tr data-company="' + company.id + '">'
      + '<td><div class="seg-cell"><div class="seg-stripe" style="background:' + company.segment_color
      + '"></div>' + segTag(company) + '</div></td>'
      + '<td><div class="co-name">' + esc(company.name)
      + (company.is_client ? ' <span class="stage-tag won">client</span>' : '') + '</div>'
      + '<div class="co-sub">' + esc(company.flag) + ' ' + esc(company.city || '')
      + ' <span class="sub-sep">&middot;</span> '
      + (company.website ? webLink(company.website) + ' <span class="sub-sep">&middot;</span> ' : '')
      + mapsLink(company) + '</div></td>'
      + '<td class="hide-sm">' + (company.field_staff ? num(company.field_staff) : '-') + '<div class="co-sub">'
      + (company.sites ? company.sites + ' sites' : '') + '</div></td>'
      + '<td class="hide-sm" style="max-width:180px"><div class="co-sub" style="margin:0">'
      + esc(company.current_tool || '-') + '</div></td>'
      + '<td class="hide-sm">'
      + (company.why === 'churned'
          ? '<span class="stage-tag lost">client left</span>'
          : company.why === 'lost'
            ? '<span class="stage-tag lost">lost</span>'
            : company.why === 'parked'
              ? '<span class="stage-tag nurture">parked</span>'
              : company.stage_label
                ? '<span class="stage-tag">' + esc(company.stage_label) + '</span>'
                : '-')
      + '</td>'
      + '<td class="hide-sm"><div class="owner-cell">' + avatar(company.owner)
      + '<span>' + esc(company.owner ? company.owner.name.split(' ')[0] : '') + '</span></div></td>'
      + '<td class="num"><strong>' + money(company.open_mrr) + '</strong></td></tr>';
  });
  if (!data.companies.length) html += '<tr><td colspan="7"><div class="empty">'
    + 'Nothing parked. A deal you set aside, lose, or a client who leaves '
    + 'turns up here.</div></td></tr>';
  return html + '</tbody></table></div></div>';
}

/* ---------------------------------------------------------------- CLIENTS */

/* --------------------------------------------------------------- SETTINGS */

/* The team.

   Everybody can read this, because whose desk an industry sits on is the whole
   point of the desk strip and a rep should be able to see it. Only a manager
   can change it, and the server enforces that too: `can_edit` here decides
   what is drawn, `manager_only` decides what is allowed.

   Nobody is handed a password. A manager adds a name and a company address and
   the person chooses their own through the link in the invitation, so the
   three states on a row are: signed in, invited and waiting, or never invited,
   which is what the desks this app ships with look like. */
/* "1 Dec", or "today" on the day itself: when an invitation went out. The
   server keeps the moment in UTC and writes it without saying so. */
function inviteDay(stamp) {
  var when = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(stamp) ? stamp : stamp + 'Z');
  if (isNaN(when.getTime())) return '';
  if (when.toDateString() === new Date().toDateString()) return 'today';
  var months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep',
                'Oct', 'Nov', 'Dec'];
  return when.getDate() + ' ' + months[when.getMonth()];
}

function isAdmin() {
  return !!(state.meta && state.meta.me && state.meta.me.is_admin);
}

function teamPanel() {
  var data = state.data.users;
  if (!data) return '';
  var canEdit = data.can_edit;
  var domains = (data.invite_domains || []).map(function (d) { return '@' + d; });

  var html = '<div class="panel" id="panel-team" style="margin-bottom:14px">'
    + '<h3 style="margin:0 0 4px">Team</h3>'
    + '<div class="co-sub" style="margin-bottom:14px">A new lead goes to '
    + 'whoever covers its country. Two people on one country is fine: their '
    + 'industries settle which of them takes it. '
    + (canEdit
        ? 'Invited colleagues pick their own password, so you never have to '
          + 'hand one out.'
        : 'Ask a manager to add somebody or move an industry.')
    + '</div>';

  if (data.orphans && data.orphans.length) {
    html += '<div class="hs-warn" style="margin:0 0 12px">Nobody covers '
      + data.orphans.map(esc).join(', ')
      + '. A lead found there lands on whoever adds it.</div>';
  }
  if (!data.mail_ready && canEdit) {
    html += '<div class="hs-warn" style="margin:0 0 12px">This server cannot '
      + 'send mail yet, so invitations will not go out. RESEND_API_KEY is not '
      + 'set.</div>';
  }
  // Nothing is said while the first mails are written as they should be: how
  // they are made is our plumbing, not something the floor needs on its Team
  // screen. Only the failure is shown, because five mails that are all
  // English and all alike is otherwise discovered by reading them.
  if (canEdit && data.drafter !== 'claude') {
    html += '<div class="hs-warn" style="margin:0 0 12px">First mails are coming out '
      + 'of the plain template, which only writes English: ANTHROPIC_API_KEY '
      + 'is not set or MAIL_AI is off.</div>';
  }

  html += '<div class="team-list">';
  (data.users || []).forEach(function (row) {
    var state_label = row.state === 'in'
      ? '<span class="stage-tag won">signed in</span>'
      : row.state === 'invited'
        ? '<span class="stage-tag nurture">invited, waiting</span>'
        : '<span class="stage-tag">no invitation yet</span>';
    // Whether a cold mail can leave from this person's own mailbox. "No
    // mailbox yet" only once they have signed in: before that it is the
    // invitation they are waiting on, not the mailbox.
    var mailbox_label = row.mailbox === 'on'
      ? ' <span class="stage-tag won" title="Cold mail leaves from '
        + esc(row.mailbox_email || '') + '">mailbox connected</span>'
      : row.mailbox === 'broken'
        ? ' <span class="stage-tag lost" title="' + esc(row.mailbox_problem || '')
          + '">mailbox needs reconnecting</span>'
        : row.mailbox === 'off' && row.state === 'in'
          ? ' <span class="stage-tag">no mailbox yet</span>'
          : '';
    html += '<div class="team-row' + (row.active ? '' : ' off') + '">'
      + '<span class="avatar" style="background:' + esc(row.color) + '">'
      + esc(row.initials) + '</span>'
      + '<div class="team-who">'
      + '<div class="co-name">' + esc(row.name)
      + (row.role === 'admin'
          ? ' <span class="stage-tag won">admin</span>'
          : row.role === 'manager'
            ? ' <span class="stage-tag">manager</span>'
            : '')
      + (row.active ? '' : ' <span class="stage-tag lost">switched off</span>')
      + '</div>'
      + '<div class="co-sub">' + esc(row.email)
      + (row.title ? ' <span class="sub-sep">&middot;</span> ' + esc(row.title) : '')
      + '</div>'
      + '<div class="co-sub">'
      + (row.region_labels.length
          ? row.region_labels.map(esc).join(', ')
          : 'no region, so no lead routes to them')
      + (row.segment_labels.length
          ? ' <span class="sub-sep">&middot;</span> '
            + row.segment_labels.map(esc).join(', ')
          : '')
      + ' <span class="sub-sep">&middot;</span> ' + state_label + mailbox_label
      + (row.needs_booking && row.state === 'in'
          ? ' <span class="stage-tag" title="Book a discovery call is left off their mails until they add one">no booking page</span>'
          : '')
      + '</div>'
      + (row.shared && row.shared.length
          ? '<div class="co-sub">Shares ' + row.shared.map(esc).join(', ')
            + ' with somebody else: the industries decide who gets the lead.</div>'
          : '')
      + '</div>';
    if (canEdit) {
      html += '<div class="team-acts">'
        + (row.can_invite
            // Three different moments, three different things to offer. A
            // button that still said "Send invitation" after it was sent left
            // whoever pressed it wondering whether anything had happened.
            ? (row.state === 'invited'
                ? '<span class="stage-tag won" style="align-self:center" title="'
                  + 'The invitation went to ' + esc(row.email) + '">Invitation sent'
                  + (row.invited_at ? ' ' + esc(inviteDay(row.invited_at)) : '')
                  + '</span> '
                  + '<button class="btn sm" data-act="user-invite" data-id="' + row.id
                  + '" data-again="1">Send again</button> '
                : '<button class="btn sm' + (row.state === 'in' ? '' : ' primary')
                  + '" data-act="user-invite" data-id="' + row.id + '">'
                  + (row.state === 'in' ? 'Reset password' : 'Send invitation')
                  + '</button> ')
            : '<span class="co-sub" style="margin:0;align-self:center">'
              + 'not a company address</span> ')
        + '<button class="btn sm" data-act="user-active" data-id="' + row.id
        + '" data-to="' + (row.active ? '0' : '1') + '">'
        + (row.active ? 'Switch off' : 'Switch on') + '</button>'
        + '</div>';
    }
    html += '</div>';
  });
  html += '</div>';

  if (canEdit) {
    html += '<div class="team-add">'
      + '<div class="mail-label">Add a colleague</div>'
      + '<div class="set-add">'
      + '<input id="u-name" class="set-inp" style="flex:1;min-width:150px" '
      + 'placeholder="Name">'
      + '<input id="u-email" class="set-inp" style="flex:1;min-width:190px" '
      + 'type="email" autocomplete="off" placeholder="name' + esc(domains[0] || '') + '">'
      + '</div>'
      + '<div class="set-add">'
      + '<select id="u-role" class="set-inp">'
      + '<option value="rep">Rep, covers regions</option>'
      + '<option value="manager">Manager, sees the whole floor</option>'
      + '</select>'
      + '<button class="btn primary" data-act="user-add">Send invitation</button>'
      + '</div>'
      + '<div class="mail-label" style="margin-top:6px">Their regions</div>'
      + '<div class="team-segs" id="u-regions">';
    (data.regions || []).forEach(function (row) {
      html += '<label class="seg-pick"><input type="checkbox" value="'
        + esc(row.key) + '"> ' + esc(row.label) + '</label>';
    });
    html += '</div>'
      + '<div class="mail-label">Their industries, to settle who takes a lead '
      + 'in a shared region</div>'
      + '<div class="team-segs" id="u-segs">';
    (data.segments || []).forEach(function (seg) {
      html += '<label class="seg-pick"><input type="checkbox" value="'
        + esc(seg.key) + '"> ' + esc(seg.label) + '</label>';
    });
    html += '</div>'
      + '<div class="co-sub">Only ' + domains.map(esc).join(' and ')
      + ' addresses can be invited: this is a login to your own pipeline. '
      + 'A lead goes to whoever covers its country; the industries only settle '
      + 'which of two people in the same country takes it.</div>'
      + '</div>';
  }

  return html + '</div>';
}

/* The customer's own CRM, connected by the customer, with the customer's own
   token.

   Nobody here ever sees that token: it is typed into this field, posted once,
   checked against HubSpot and stored. What comes back to this screen is which
   portal answered and the token's prefix and length, never the token. Two
   states, and each one says what to do next: not connected, with the recipe
   for making the private app, or connected and worth testing, because a
   customer can delete the app from their side and a stored token looks exactly
   like a live one until somebody asks. */
function hubspotPanel() {
  var hs = state.data.hubspot;
  if (!hs) return '';

  var body;
  if (!hs.connected) {
    body = '<div class="hs-state off"><strong>Not connected</strong>'
      + '<div class="co-sub">Make a private app inside your own HubSpot and '
      + 'paste its token here. It takes a minute and nobody outside your '
      + 'account ever sees the token, us included.</div></div>'
      + '<ol class="hs-steps">'
      + '<li>In HubSpot, open <strong>Settings</strong>, then '
      + '<strong>Integrations</strong>, then <strong>Private apps</strong>.</li>'
      + '<li>Press <strong>Create a private app</strong> and give it a name, '
      + 'for example Sabertask Sales.</li>'
      + '<li>On the <strong>Scopes</strong> tab, tick these:'
      + '<div class="hs-scopes">' + (hs.scopes || []).map(esc).join('<br>')
      + '</div></li>'
      + '<li>Create the app and press <strong>Show token</strong>, then copy '
      + 'it.</li>'
      + '<li>Paste it below. It starts with <code>pat-</code>.</li>'
      + '</ol>'
      + '<div class="set-add">'
      // A password field is what makes a browser think this page is a login
      // screen, and it then fills the nearest text input, the search box up in
      // the topbar, with the saved address. autocomplete="off" is ignored on a
      // password field on purpose; new-password is the one a password manager
      // honours, because it means "this is not the one you saved".
      + '<input type="password" id="hs-token" class="set-inp" '
      + 'style="flex:1;min-width:280px" autocomplete="new-password" '
      + 'name="hubspot-token" spellcheck="false" placeholder="pat-eu1-...">'
      + '<button class="btn primary" data-act="hubspot-connect">Connect '
      + 'HubSpot</button>'
      + '</div>'
      + '<div class="co-sub" style="margin-top:8px">The token is checked with '
      + 'HubSpot before it is stored, so a bad paste says so straight away '
      + 'instead of quietly failing later.</div>';
  } else {
    body = '<div class="hs-state on"><strong>Connected'
      + (hs.account ? ' to ' + esc(hs.account) : '') + '</strong>'
      + '<div class="co-sub">'
      + (hs.portal_id ? 'Portal ' + esc(hs.portal_id) + ' &middot; ' : '')
      + (hs.connected_at ? 'since ' + esc(String(hs.connected_at).slice(0, 10)) : '')
      + (hs.connected_by ? ' &middot; by ' + esc(hs.connected_by) : '')
      + (hs.token_hint ? ' &middot; token ' + esc(hs.token_hint) : '')
      + '</div>'
      + (hs.last_error
          ? '<div class="hs-warn">Last attempt failed: ' + esc(hs.last_error) + '</div>'
          : '')
      + '</div>'
      + (hs.sync_error
          ? '<div class="hs-warn">Last sync problem: ' + esc(hs.sync_error) + '</div>'
          : '')
      + '<div class="co-sub" style="margin:0 0 12px">A lead added to the '
      + 'pipeline and a deal that changes stage go across on their own. '
      + 'Existing companies in your CRM are matched on their website or name '
      + 'and updated, never duplicated, and a field somebody already filled in '
      + 'HubSpot is never overwritten.</div>'
      + '<button class="btn primary sm" data-act="hubspot-sync">Send everything now</button> '
      + '<button class="btn sm" data-act="hubspot-check">Test the connection</button> '
      + '<button class="btn sm" data-act="hubspot-disconnect">Disconnect</button>';
  }

  return '<div class="panel" id="panel-hubspot" style="margin-bottom:14px">'
    + '<h3 style="margin:0 0 4px">HubSpot</h3>'
    + '<div class="co-sub" style="margin-bottom:14px">Your own HubSpot, '
    + 'connected by you with a token you make yourself. Think Studio, who '
    + 'built this, never signs in to your account and never holds a key to '
    + 'it: you can delete the private app in HubSpot at any time and this '
    + 'stops working the moment you do.</div>'
    + body + '</div>';
}



/* Two settings, and they are different kinds of thing. The countries belong to
   the installation and decide where a search may look: add one here and the
   next search can use it, which is the point. The currency belongs to the
   person reading the screen and changes nothing anybody else sees. */
function viewSettings() {
  var data = state.data.settings;
  if (!data) return '<div class="view"><div class="empty">Loading</div></div>';
  var cur = data.currency;

  var html = '<div class="view">';

  // The two connections to the customer's own systems come first: their
  // mailboxes and their CRM. Both are made by them, with keys only they see.
  html += mailboxPanel();
  html += bookingPanel();
  // The CRM connection and the list of countries decide what everybody else
  // sees, so they belong to whoever runs the installation rather than to
  // anybody who happens to be a manager.
  if (isAdmin()) html += hubspotPanel();
  html += teamPanel();

  html += '<div class="panel" style="margin-bottom:14px">'
    + '<h3 style="margin:0 0 4px">Countries to search</h3>'
    + '<div class="co-sub" style="margin-bottom:14px">A search looks only in '
    + 'these. Add one and it works straight away, no restart and nothing to '
    + 'deploy. '
    + leadCapNote(data.lead_cap_per_country,
        'counted over every industry in that search, so the total grows with '
        + 'the number of countries you pick.')
    + '</div>'
    + '<div class="set-chips">';
  data.countries.forEach(function (row) {
    html += '<span class="set-chip">' + esc(row.flag) + ' ' + esc(row.label)
      + ' <span class="co-sub" style="margin:0">' + esc(row.key) + '</span>'
      + (row.in_use ? '<span class="chip-count">' + num(row.in_use) + '</span>' : '')
      + (row.register
          ? '<span class="chip-reg" title="Searched in the official business '
            + 'register">' + esc(row.register) + '</span>'
          : '')
      + (isAdmin()
          ? '<button class="chip-x" data-act="country-remove" data-code="'
            + esc(row.key) + '" title="Remove ' + esc(row.label) + '">&times;</button>'
          : '')
      + '</span>';
  });
  html += '</div>'
    // Everybody may see which countries are searched, because it explains why
    // a lead list looks the way it does. Changing the list is the
    // installation's business.
    + (isAdmin()
        ? '<div class="set-add">'
          + '<input id="c-code" class="set-inp" style="max-width:90px" placeholder="IE" maxlength="2">'
          + '<input id="c-name" class="set-inp" placeholder="Ireland">'
          + '<button class="btn primary sm" data-act="country-add">Add country</button>'
          + '</div>'
          + '<div class="co-sub">Two-letter country code. Records already found '
          + 'in a country stay when you remove it: they are real companies.</div>'
        : '')
    + '</div>';

  html += '<div class="panel">'
    + '<h3 style="margin:0 0 4px">Your reporting currency</h3>'
    + '<div class="co-sub" style="margin-bottom:14px">Everything is stored in '
    + esc(cur.base) + ' and converted for you here, so your colleagues keep '
    + 'reading the same pipeline in theirs.</div>'
    + '<div class="set-chips">';
  cur.options.forEach(function (option) {
    html += '<button class="set-chip' + (option.key === cur.current ? ' on' : '')
      + '" data-act="currency" data-code="' + esc(option.key) + '">'
      + esc(option.label) + ' <span class="co-sub" style="margin:0">'
      + esc(option.symbol) + '</span></button>';
  });
  html += '</div>'
    + '<div class="co-sub">Rates are fixed for the trial, as of '
    + esc(cur.as_of) + '. They are not live.</div>'
    + '</div>';

  return html + '</div>';
}

/* ------------------------------------------------------------- FIND LEADS */

/* A brief in plain words, then real companies off the map: name, address,
   website and phone as OpenStreetMap holds them. Nothing here touches the
   pipeline until a rep says so, because a search turns up names nobody has
   looked at yet and the floor's numbers should not move because a search ran. */
function viewLeads() {
  var data = state.data.leads;
  if (!data) return '<div class="view"><div class="empty">Loading</div></div>';
  var counts = data.counts;

  var html = '<div class="kpis">'
    + '<div class="kpi accent"><div class="k">To review</div><div class="v">' + num(counts.new)
    + '</div><div class="sub">found, not judged yet</div></div>'
    + '<div class="kpi"><div class="k">In the pipeline</div><div class="v">' + num(counts.added) + '</div></div>'
    + '<div class="kpi"><div class="k">Dismissed</div><div class="v">' + num(counts.dismissed) + '</div></div>'
    + '</div>';

  html += '<div class="view">';

  html += '<div class="lead-brief">'
    + '<label class="mail-label">What are you looking for?</label>'
    + '<div class="lead-brief-row">'
    + '<input id="lead-brief" class="mail-input" style="margin:0"'
    + ' placeholder="cleaning companies in Antwerp and Rotterdam with their own crews"'
    + ' value="' + esc(state.leadBrief) + '"' + (state.leadSearching ? ' disabled' : '') + '>'
    + '<button class="btn primary" data-act="lead-search"' + (state.leadSearching ? ' disabled' : '')
    + '>' + (state.leadSearching ? 'Searching' : 'Search') + '</button>'
    + '</div>'
    + '<div class="co-sub">Name an industry and a city or a country. '
    + 'Countries with an official business register are searched there and the '
    + 'rest off the open map. '
    + leadCapNote(data.cap_per_country, 'across all industries in that search.')
    + '</div>';
  if (state.leadResult) {
    var r = state.leadResult;
    html += '<div class="lead-result">' + num(r.shown) + ' on the list for '
      + esc((r.criteria.segments || []).join(', ')) + ' in '
      + esc((r.criteria.cities || []).join(', '))
      + (r.already_known ? ' &middot; ' + num(r.already_known) + ' already known' : '')
      // A rep sees their own patch. What the search found elsewhere is on the
      // list of whoever covers it, and said so rather than quietly missing.
      + (r.elsewhere
          ? ' &middot; ' + num(r.elsewhere) + ' outside your regions, on the list of '
            + 'whoever covers them'
          : '')
      + (r.criteria.sites_from_email
          ? ' &middot; ' + num(r.criteria.sites_from_email)
            + ' website found behind their mail address'
          : '')
      + (r.capped
          ? ' &middot; there were more: the trial stops at ' + num(r.limit)
            + ' per country'
          : '')
      + ((r.skipped && r.skipped.length)
          ? ' &middot; not reached in time: ' + esc(r.skipped.join(', '))
          : '')
      + '</div>';
    // Where each country's answer came from. The official register and the map
    // do not hold the same companies, so two searches that look alike can be
    // reading different sources, and a rep should be able to see which.
    if (r.sources && r.sources.length) {
      html += '<div class="lead-sources">' + r.sources.map(function (row) {
        return '<span class="lead-src' + (row.source === 'map' ? ' map' : '') + '">'
          + esc(row.country) + ': '
          + esc(row.source === 'map' ? 'open map' : row.source) + '</span>';
      }).join('') + '</div>';
    }
  }
  html += '</div>';

  // While a search runs, the middle of the screen says so. Anything else there
  // reads as the answer, and "nothing waiting" under a spinning button is the
  // one message a search must not give.
  if (state.leadSearching) {
    return html + '<div class="lead-searching">'
      + '<div class="spinner"></div>'
      + '<div class="lead-searching-main">Searching</div>'
      + '<div class="co-sub">' + esc(state.leadBrief) + '</div>'
      + '<div class="co-sub">Reading the brief, then looking the companies up. '
      + 'This takes a few seconds.</div>'
      + '</div></div>';
  }

  html += '<div class="filterbar">' + segFilter()
    + searchHistory()
    + '<select data-filter="leadStatus">'
    + '<option value="new"' + (state.leadStatus === 'new' ? ' selected' : '') + '>To review</option>'
    + '<option value="added"' + (state.leadStatus === 'added' ? ' selected' : '') + '>In the pipeline</option>'
    + '<option value="dismissed"' + (state.leadStatus === 'dismissed' ? ' selected' : '') + '>Dismissed</option>'
    + '</select>'
    // The country list is what this status actually holds, with the count, so
    // it doubles as an answer to "how much did we find in Denmark".
    + '<select data-filter="leadCountry">'
    + '<option value="">All countries</option>'
    + (data.countries || []).map(function (row) {
        return '<option value="' + esc(row.key) + '"'
          + (state.leadCountry === row.key ? ' selected' : '') + '>'
          + esc(row.flag) + ' ' + esc(row.label) + ' (' + num(row.count) + ')</option>';
      }).join('')
    + '</select>'
    + '<select data-filter="leadSize">'
    + '<option value="">Any size</option>'
    + (data.size_bands || []).map(function (band) {
        return '<option value="' + esc(band.key) + '"'
          + (state.leadSize === band.key ? ' selected' : '') + '>'
          + esc(band.label) + (band.key === 'unknown' ? '' : ' in the field')
          + '</option>';
      }).join('')
    + '</select>'
    + '<select data-filter="leadContact">'
    + '<option value="">Any contact</option>'
    + '<option value="site"' + (state.leadContact === 'site' ? ' selected' : '') + '>Has a website</option>'
    + '<option value="reach"' + (state.leadContact === 'reach' ? ' selected' : '') + '>Phone or mail</option>'
    + '<option value="both"' + (state.leadContact === 'both' ? ' selected' : '') + '>Website and a way to reach them</option>'
    + '<option value="none"' + (state.leadContact === 'none' ? ' selected' : '') + '>Nothing on file</option>'
    + '</select>'
    + '<input data-filter-input="leadQ" class="set-inp" style="min-width:150px" '
    + 'placeholder="Name, town or street" value="' + esc(state.leadQ || '') + '">'
    + ((state.leadCountry || state.leadSize || state.leadContact || state.leadQ
        || state.leadSearchId)
        ? '<button class="btn sm" data-act="lead-clear">Clear filters &times;</button>'
        : '')
    // Only offered on the review list, and it says how many it will take, so
    // nobody clicks it wondering what "all" covers.
    + (state.leadStatus === 'new' && data.rows.length
        ? '<button class="btn primary sm" data-act="lead-add-all">Add all '
          + num(data.matching) + '</button>'
        : '')
    + '</div>';

  if (data.rows.length) {
    var meer = data.matching > data.rows.length;
    html += '<div class="co-sub" style="margin:0 0 10px">'
      + (meer
          ? 'Showing the best ' + num(data.rows.length) + ' of ' + num(data.matching)
            + ' matches, highest fit first. Narrow with the filters to see the rest.'
          : num(data.rows.length) + ' on this list')
      + (data.sized
          ? ' &middot; ' + num(data.sized)
            + (data.sized === 1 ? ' carries' : ' carry') + ' a headcount'
          : ' &middot; none of these carry a headcount, so a size filter has '
            + 'nothing to work with here')
      + '</div>';
  }

  if (!data.rows.length) {
    return html + '<div class="empty">'
      + (state.leadStatus === 'new'
          ? (data.no_region
              ? 'No region is assigned to you yet, so no lead is yours. '
                + 'Ask a manager to give you a country.'
              : state.leadCountry || state.leadSize || state.leadContact || state.leadQ
              ? 'No lead matches these filters. Clear one and look again.'
              : 'Nothing waiting. Describe what you are after and search.')
          : 'Nothing here yet.') + '</div>'
      + (state.leadStatus === 'new' ? segProfiles() : '') + '</div>';
  }

  html += '<div class="list-wrap"><table class="list"><thead><tr>'
    + '<th>Industry</th><th class="col-grow">Company</th>'
    + '<th class="hide-sm col-where">Where</th>'
    + '<th class="hide-sm col-staff">Staff</th>'
    + '<th class="hide-sm col-contact">Contact</th>'
    + '<th class="num col-fit">Fit<button type="button" class="info-dot" '
    + 'aria-label="How the fit score is built" title="How the fit score is built">i</button>'
    + '</th><th class="act-col"></th></tr></thead><tbody>';
  data.rows.forEach(function (row) {
    html += '<tr>'
      + '<td><div class="seg-cell"><div class="seg-stripe" style="background:'
      + row.segment_color + '"></div>' + segTag(row) + '</div></td>'
      + '<td><div class="co-name">' + esc(row.name) + '</div>'
      + '<div class="co-sub">'
      + (row.website ? webLink(row.website) : 'no website on file')
      + ' <span class="sub-sep">&middot;</span> ' + mapsLink(row)
      + '</div></td>'
      + '<td class="hide-sm col-where">' + esc(row.flag) + ' ' + esc(row.city || '')
      + '<div class="co-sub">' + esc(row.street || '') + '</div></td>'
      + '<td class="hide-sm col-staff">' + (row.field_staff ? num(row.field_staff) : '-')
      + '<div class="co-sub">in the field</div></td>'
      + '<td class="hide-sm col-contact"><div class="co-sub" style="margin:0">'
      + esc(row.phone || '')
      + (row.email ? '<br>' + esc(row.email) : '') + '</div></td>'
      + '<td class="num col-fit"><strong>' + row.score + '</strong></td>'
      + '<td class="num act-col">' + (row.status === 'new'
          ? '<button class="btn sm" data-act="lead-dismiss" data-id="' + row.id + '">Not a fit</button> '
            + '<button class="btn primary sm" data-act="lead-add" data-id="' + row.id + '">Add</button>'
          : '<span class="stage-tag' + (row.status === 'added' ? ' won' : ' nurture') + '">'
            + (row.status === 'added' ? 'in the pipeline' : 'dismissed') + '</span>')
      + '</td></tr>';
  });
  return html + '</tbody></table></div></div>';
}

/* A lead leaves the list the moment it is judged, not when the server has
   finished with it. Working down a list is add, add, not a fit, add, and a
   row that sits there until a reply comes back makes the whole app feel slow
   for work that is not on this screen at all.

   `leadsGone` remembers what was judged in this sitting, so a reload that
   races a push cannot put a row back for half a second. If the server says no,
   the row returns and the reason is shown. */
function leadLeaves(id, status) {
  state.leadsGone = state.leadsGone || {};
  state.leadsGone[id] = true;
  var data = state.data.leads;
  if (data) {
    var before = data.rows.length;
    data.rows = data.rows.filter(function (row) { return String(row.id) !== String(id); });
    if (data.rows.length < before) {
      data.matching = Math.max(0, (data.matching || 0) - 1);
      data.counts.new = Math.max(0, (data.counts.new || 0) - 1);
      data.counts[status] = (data.counts[status] || 0) + 1;
    }
  }
  paint();
}

function leadComesBack(id, error) {
  if (state.leadsGone) delete state.leadsGone[id];
  toast(error && error.message ? error.message : 'That did not go through');
  load();
}

/* One quiet reload once the clicking stops, to pull the next rows up and put
   the counters right. Not one per click: that would redraw the list under the
   cursor of somebody halfway to the next button. */
function leadsSettle() {
  clearTimeout(state.leadsSettleTimer);
  state.leadsSettleTimer = setTimeout(function () {
    if (state.nav === 'leads') load();
  }, 1500);
}

/* Every brief that has been run, so two reps do not go looking for the same
   thing a week apart. The industry chips are the point: a search is read by
   what it was after, not by its wording. */
/* What has already been looked for, as one line in the filter bar.

   It was a card with a row per search, which read nicely with three searches
   and buried the list under forty-five. The brief is the only part worth
   reading at a glance; the industries and towns it names are in the brief
   anyway, and how many it found belongs next to it. */
function searchHistory() {
  var rows = (state.data.leadSearches && state.data.leadSearches.searches) || [];
  if (!rows.length) return '';
  return '<select data-filter="leadSearchId">'
    + '<option value="">Every search</option>'
    + rows.map(function (row) {
        var brief = row.brief.length > 54 ? row.brief.slice(0, 53) + '\u2026' : row.brief;
        return '<option value="' + row.id + '"'
          + (String(state.leadSearchId) === String(row.id) ? ' selected' : '') + '>'
          + esc(brief) + ' (' + num(row.kept)
          + (row.added ? ', ' + num(row.added) + ' added' : '') + ')</option>';
      }).join('')
    + '</select>';
}

/* -------------------------------------------------------------- COLD MAIL */

/* The mail no longer has a screen of its own: it is a tab on the deal, so the
   rep writes it on the card he is already working. mailState paints the state
   on that tab, mailEditor is the mail itself. Both are fed by
   GET /api/mail/{deal_id}, fetched together with the deal. */
/* The Mail tab acts on whichever deal the drawer is showing. After a change the
   deal is reopened on the same tab, and the board behind it is reloaded so the
   waiting-mail marker on the card follows along. */
function mailDeal() {
  return state.drawer && state.drawer.kind === 'deal' ? state.drawer.data.deal.id : null;
}

function afterMail() {
  var id = mailDeal();
  if (id) openDeal(id, true);
  load();
}

/* Whether a mail of mine carries the booking button: my own page, or the
   house page when there is one. Send waits for it. */
function canBook() {
  var me = (state.meta && state.meta.me) || {};
  return !!(me.can_book || me.booking_url);
}

/* "First mail", "Follow-up 1", "Follow-up 2": what the rep calls them. */
function mailName(step) {
  return step ? 'Follow-up ' + step : 'First mail';
}

function dayName(dateString) {
  if (!dateString) return '';
  var day = new Date(dateString.slice(0, 10) + 'T00:00:00');
  return day.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' });
}

function mailState(row) {
  if (row.stopped) return '<span class="stage-tag nurture">follow-ups stopped</span>';
  if (row.step && row.status === 'draft') {
    return '<span class="stage-tag trial">follow-up ' + row.step + ' of ' + row.follow_ups
      + (row.subject ? ' drafted' : '') + '</span>';
  }
  if (row.status === 'draft' && !row.subject) return '<span class="stage-tag">to write</span>';
  var map = {
    none: ['stage-tag', 'to write'], draft: ['stage-tag trial', 'drafted'],
    sent: ['stage-tag won', 'sent'], skipped: ['stage-tag nurture', 'skipped']
  };
  var pair = map[row.status] || map.none;
  return '<span class="' + pair[0] + '">' + pair[1] + '</span>';
}

function mailEditor(row) {
  var html = '<div class="mail-head">'
    + '<div><div class="mail-to">To ' + (row.to_name ? esc(row.to_name) : 'nobody yet')
    + '</div><div class="co-sub">' + (row.to_email ? esc(row.to_email) : 'This prospect has no contact mailbox, so it cannot go out.')
    + '</div></div>'
    + '<div style="text-align:right">' + mailState(row)
    + '<div class="mail-why">' + num(row.field_staff || 0) + ' field staff &middot; runs '
    + esc(row.current_tool || 'nothing we know of')
    + (row.language ? '<br>writes ' + esc(row.language) : '') + '</div></div></div>'
    // The floor template only speaks English. Saying so beats letting somebody
    // send an English mail to a Danish company without noticing.
    + (row.written_by === 'template-en'
        ? '<div class="hs-warn" style="margin:0 0 12px">This one came out of the '
          + 'plain template, which only writes English, and this company reads '
          + esc(row.language) + '. Draft it again once ANTHROPIC_API_KEY is set, '
          + 'or write it yourself.</div>'
        : '');

  if (row.status === 'skipped') {
    html += '<div class="mail-skipped">Skipped: ' + esc(row.skipped_reason || '')
      + '. Drafting again puts it back on the list.</div>';
  }

  // What already went, oldest first, each one open to read again.
  var history = row.history || [];
  if (history.length) {
    html += '<label class="mail-label">Sent so far</label><div class="mail-thread">';
    history.forEach(function (mail) {
      html += '<details class="mail-sent"><summary><strong>' + mailName(mail.step)
        + '</strong> &middot; ' + esc(dayName(mail.sent_at)) + ' &middot; '
        + esc(mail.subject) + '</summary>'
        + '<div class="mail-sent-body">' + esc(mail.body) + '</div>'
        + '<div class="co-sub">From ' + esc(mail.sent_from || '') + ' to '
        + esc(mail.to_email || '') + '</div></details>';
    });
    html += '</div>';
  }

  // Everything went: the thread above is the whole story, so the last mail
  // is not shown a second time as a greyed-out editor.
  if (row.status === 'sent' && history.length) {
    html += '<div class="mail-note">' + (history.length > 1
      ? 'All ' + history.length + ' mails have gone out. Next on this deal: the follow-up call.'
      : 'Sent' + (row.sent_from ? ' from ' + esc(row.sent_from) : '')
        + '. The reply comes back to that mailbox.') + '</div>';
    return html;
  }

  // A follow-up is a reply to somebody who has not answered. If they have
  // (the deal moved on), there is nothing left to write here.
  if (row.stopped) {
    html += '<div class="mail-note">This deal has moved past Contacted, so '
      + 'follow-up ' + row.step + ' and anything after it are not sent.</div>';
    return html;
  }
  if (row.step && row.status === 'draft') {
    html += '<div class="mail-next"><strong>Follow-up ' + row.step + ' of '
      + row.follow_ups + '</strong>'
      + (row.due_on ? ', planned for ' + esc(dayName(row.due_on)) + ' ' + dueTag(row.due_on) : '')
      + '<div class="co-sub">Goes as a reply under your first mail, in the same thread. '
      + (row.step >= row.follow_ups
          ? 'The last one: after it comes the call.'
          : 'If they answer before then, move the deal on and the follow-ups stop.')
      + '</div></div>';
  }

  // Writing takes the model a while. Until it is back the tab says so, and the
  // buttons are gone: a second press would only write it twice.
  if (state.mailWriting === row.deal_id) {
    html += '<div class="mail-writing"><div class="spinner sm"></div><div>'
      + '<strong>Writing ' + (row.step ? 'follow-up ' + row.step
        : row.subject ? 'the mail again' : 'the mail') + '</strong>'
      + '<div class="co-sub">' + (row.step ? 'It reads the mails above first. ' : '')
      + 'This can take up to half a minute. The mail appears here as soon as it is done.'
      + '</div></div></div>';
    return html;
  }

  if (!row.subject && row.preparing) {
    html += '<div class="mail-writing"><div class="spinner sm"></div><div>'
      + '<strong>' + (row.step ? 'Follow-up ' + row.step : 'The first mail')
      + ' is being written</strong><div class="co-sub">It will be here in a moment: '
      + 'reopen this tab to see it.</div></div></div>';
  } else if (!row.subject && row.step) {
    html += '<div class="empty">This follow-up is not written yet. It is argued '
      + 'from the mails above, so it writes itself.</div>';
  } else if (!row.subject) {
    html += '<div class="empty">No draft yet. The industry, the crew size and what '
      + 'they run today are already on file, so the first mail writes itself.</div>';
  } else {
    html += '<label class="mail-label">Subject</label>'
      + '<input id="mail-subject" class="mail-input" value="' + esc(row.subject) + '"'
      + (row.status === 'sent' ? ' disabled' : '') + '>'
      + '<label class="mail-label">Mail</label>'
      + '<textarea id="mail-body" class="mail-body"' + (row.status === 'sent' ? ' disabled' : '')
      + '>' + esc(row.body) + '</textarea>'
      + (row.sent_at ? '<div class="co-sub">Sent ' + esc(row.sent_at.slice(0, 10)) + '</div>' : '');
  }

  var box = myMailbox();
  html += '<div class="mail-actions">';
  if (row.status !== 'sent' && !(row.preparing && !row.subject)) {
    html += '<button class="btn sm" data-act="mail-draft">'
      + (row.subject ? 'Write it again' : row.step ? 'Draft the follow-up' : 'Draft the mail')
      + '</button>';
  }
  if (row.subject) {
    html += '<button class="btn sm" data-act="mail-preview">Preview</button>';
  }
  if (row.subject && row.status !== 'sent') {
    html += '<button class="btn sm" data-act="mail-save">Save edits</button>';
    if (box.connected && !canBook()) {
      // Every mail sends the prospect to a booking page, and the text says so.
      // Without one the mail would point at a button that is not there.
      html += '<button class="btn primary sm" data-act="setup-open" data-panel="booking">'
        + 'Add your booking page to send</button>';
    } else if (box.connected) {
      html += '<button class="btn primary sm" data-act="mail-send"'
        + (row.to_email ? '' : ' disabled title="No mailbox on file for this prospect"')
        + '>Send</button>';
    } else if (box.can_connect) {
      html += '<button class="btn primary sm" data-act="mail-connect">'
        + 'Connect your mailbox to send</button>';
    } else {
      html += '<button class="btn primary sm" disabled>Send</button>';
    }
  }
  html += '</div>';
  if (row.status === 'sent') {
    html += '<div class="mail-note">' + (row.sent_from
      ? 'Sent from ' + esc(row.sent_from) + '. The reply comes back to that mailbox.'
      : 'Sent and logged on the deal.') + '</div>';
  } else if (box.connected) {
    if (!canBook()) {
      html += '<div class="hs-warn" style="margin:0 0 10px">A prospect books the call '
        + 'through the button under your mail, so a mail only goes once there is a '
        + 'booking page of yours. <a href="#settings" data-act="setup-open" '
        + 'data-panel="booking">Add it under Settings</a>: one link, once.</div>';
    }
    html += '<div class="mail-note">Send leaves from your own mailbox, '
      + esc(box.email) + ': it is in your Sent folder and the reply comes back '
      + 'to you. Once it has gone, '
      + (row.step >= row.follow_ups
          ? 'the follow-up call is planned on the deal.</div>'
          : 'follow-up ' + (row.step + 1) + ' is written for you and planned.</div>');
  } else if (box.can_connect) {
    // A mail only ever leaves from here, from the mailbox of whoever presses
    // Send. Connecting it is one Google screen, and it brings you back here.
    html += '<div class="mail-note">A mail leaves from your own mailbox, '
      + 'straight from here. Connect it once: Google asks for one permission, '
      + 'and you come back to this mail.</div>';
  } else if (!box.configured) {
    html += '<div class="mail-note">Sending from the platform is not switched '
      + 'on yet. An admin does it once under Settings, and after that everybody '
      + 'connects their own mailbox.</div>';
  } else {
    // Signed in from outside the company, for example the account of the
    // people who built this: a prospect should never get a mail from there.
    html += '<div class="mail-note">A mail to a prospect leaves from a '
      + ((box.domains || []).length ? box.domains.map(esc).join(' or ') : 'company')
      + ' mailbox, and this account signs in from elsewhere. Sign in with '
      + 'your own company account to send it.</div>';
  }
  return html;
}

/* Whether this user can send from here, and as whom. Read off /api/meta, so
   it is the same answer on every screen. */
function myMailbox() {
  return (state.meta && state.meta.mailbox) || {};
}

/* What to say when the browser comes back from Google. Codes, not sentences,
   travel in the address, so nobody's mail address ends up in a URL. */
var MAILBOX_SAID = {
  connected: 'Mailbox connected. You can send from a deal now.',
  declined: 'Nothing connected: the Google screen was closed or cancelled.',
  expired: 'That took too long. Press Connect again.',
  wrong_domain: 'That is not a company mailbox. Pick your work account.',
  no_permission: 'Google gave no permission to send. Try again and allow it.',
  unavailable: 'Sending from your own mailbox is not set up here yet.',
  reconnect: 'The connection has to be made again.',
  failed: 'The mailbox could not be connected. Try again.'
};

/* The steps and the two fields for the customer's own Google client. Shown
   to an admin when nothing is set up yet, or when they ask to replace it. It
   is built like the HubSpot panel on purpose: the customer makes the thing in
   their own account and pastes it here, and nobody at Think Studio sees it. */
function mailboxSetupForm(box) {
  return '<ol class="hs-steps">'
    + '<li>Open <strong>console.cloud.google.com</strong>, signed in with your '
    + 'work account, and create a project. Call it Sabertask Sales, for '
    + 'example.</li>'
    + '<li>Search for <strong>Gmail API</strong> at the top of the page, open '
    + 'it and press <strong>Enable</strong>.</li>'
    + '<li>Open <strong>Google Auth Platform</strong> (also called OAuth '
    + 'consent screen) and press <strong>Get started</strong>. Give it a name '
    + 'and your own address, and choose <strong>Internal</strong> as the '
    + 'audience, so only your own colleagues can use it.</li>'
    + '<li>Under <strong>Clients</strong>, press <strong>Create client</strong> '
    + 'and choose <strong>Web application</strong>. Under <strong>Authorised '
    + 'redirect URIs</strong> add exactly this address:'
    + '<div class="hs-scopes">' + esc(box.redirect_uri || '')
    + ' <button class="btn sm" data-act="copy-text" data-text="'
    + esc(box.redirect_uri || '') + '">Copy</button></div></li>'
    + '<li>Press <strong>Create</strong>. Google shows a <strong>Client '
    + 'ID</strong> and a <strong>Client secret</strong>. Paste both below.</li>'
    + '</ol>'
    + '<div class="set-add">'
    + '<input type="text" id="gc-id" class="set-inp" style="flex:1 1 420px;max-width:640px" '
    + 'autocomplete="off" name="google-client-id" spellcheck="false" '
    + 'placeholder="Client ID, ends in .apps.googleusercontent.com">'
    + '</div>'
    + '<div class="set-add" style="margin-top:8px">'
    // new-password for the same reason as on the HubSpot field: it stops the
    // browser treating this page as a login and filling the search box.
    + '<input type="password" id="gc-secret" class="set-inp" '
    + 'style="flex:1 1 280px;max-width:420px" autocomplete="new-password" '
    + 'name="google-client-secret" spellcheck="false" placeholder="Client secret">'
    + '<button class="btn primary" data-act="mailbox-setup">Save and switch on</button>'
    + (box.configured
        ? '<button class="btn" data-act="mailbox-setup-close">Cancel</button>' : '')
    + '</div>'
    + '<div class="co-sub" style="margin-top:8px">Both are checked with Google '
    + 'before they are stored, so a wrong paste says so straight away. The '
    + 'secret is kept encrypted and is never shown again, here or anywhere '
    + 'else.</div>';
}

/* The page behind "Book a discovery call" in every mail this person sends.
   Their own calendar, so a prospect who wants to talk books with whoever
   wrote to them. */
function bookingPanel() {
  var me = (state.meta && state.meta.me) || {};
  var link = me.booking_url || '';
  return '<div class="panel" id="panel-booking" style="margin-bottom:14px">'
    + '<h3 style="margin:0 0 4px">Your booking page</h3>'
    + '<div class="co-sub" style="margin-bottom:14px">Every mail you send ends with two '
    + 'buttons: <strong>Book a discovery call</strong>, which opens this page, and '
    + '<strong>Discover more</strong>, which opens sabertask.com. A prospect who presses '
    + 'either one moves to Engaged and the follow-up mails stop, so you know to call.</div>'
    + (link
        ? '<div class="hs-state on"><strong>Your booking page is set</strong>'
          + '<div class="co-sub"><a href="' + esc(link) + '" target="_blank" rel="noopener">'
          + esc(link) + '</a></div></div>'
        : '<div class="hs-state off"><strong>No booking page yet</strong>'
          + '<div class="co-sub">Until there is one, your mails carry only Discover more. '
          + 'Make one in Google Calendar: Create, then Appointment schedule, a 30-minute '
          + 'discovery call, and copy its booking link. Calendly works too.</div></div>')
    + '<div class="set-add" style="margin-top:12px">'
    + '<input type="url" id="booking-url" class="set-inp" style="flex:1 1 420px;max-width:640px" '
    + 'autocomplete="off" spellcheck="false" placeholder="https://calendar.app.google/..." '
    + 'value="' + esc(link) + '">'
    + '<button class="btn primary" data-act="booking-save">Save</button>'
    + (link ? '<button class="btn" data-act="booking-clear">Remove</button>' : '')
    + '</div></div>';
}

/* Sending from your own mailbox, on the Settings screen. Two things live
   here. The personal one, which everybody sees: is my own mailbox connected.
   And, for an admin, the installation's one: the Google client all of those
   connections go through. */
function mailboxPanel() {
  var box = myMailbox();
  var setup = box.setup || {};
  var intro = '<div class="co-sub" style="margin-bottom:14px">A first mail '
    + 'leaves from the mailbox of whoever presses Send: your own address, a '
    + 'copy in your Sent folder, and the reply back to you. It goes through '
    + 'your own Google Workspace, set up by you. Think Studio, who built this, '
    + 'never holds a key to it. This platform can send as you and see who a '
    + 'mail is from and its subject, so it can tell when a prospect answered. It '
    + 'never sees the text of any mail.</div>';

  if (!box.configured) {
    // Only an admin can do anything about it, so only an admin is told.
    if (!box.can_setup) return '';
    return '<div class="panel" id="panel-mailbox" style="margin-bottom:14px">'
      + '<h3 style="margin:0 0 4px">Sending from your own mailbox</h3>' + intro
      + '<div class="hs-state off"><strong>Not switched on</strong>'
      + '<div class="co-sub">It needs a sign-in client made once in your own '
      + 'Google Workspace. It takes about five minutes. Until then nobody can '
      + 'send a mail from a deal.</div></div>'
      + mailboxSetupForm(box) + '</div>';
  }

  var body;
  if (box.connected) {
    body = '<div class="hs-state on"><strong>Your mailbox is connected: '
      + esc(box.email) + '</strong>'
      + '<div class="co-sub">A first mail you send from a deal leaves from this '
      + 'address.</div></div>'
      + (box.problem
          ? '<div class="hs-warn" style="margin:10px 0 0">' + esc(box.problem) + '</div>'
          : '')
      + (box.sees_replies ? ''
          : '<div class="hs-warn" style="margin:10px 0 0"><strong>Connect once more, '
            + 'and tick both permissions.</strong> Google now also asks to see who '
            + 'your mails are from and their subject, never the text. That is how the '
            + 'platform will know a prospect answered, so no follow-up goes to '
            + 'somebody who already did. Sending keeps working in the meantime.</div>')
      + '<div class="set-add" style="margin-top:12px">'
      + '<a class="btn sm' + (box.sees_replies ? '' : ' primary') + '" href="/api/mailbox/connect">Connect again</a>'
      + '<button class="btn sm" data-act="mailbox-disconnect">Disconnect</button>'
      + '</div>';
  } else if (!box.can_connect) {
    body = '<div class="hs-state off"><strong>This account cannot send</strong>'
      + '<div class="co-sub">A mail to a prospect leaves from a '
      + ((box.domains || []).length ? box.domains.map(esc).join(' or ') : 'company')
      + ' mailbox, and this account signs in from elsewhere. Sign in with your '
      + 'own company account to connect a mailbox and send.</div></div>';
  } else {
    body = '<div class="hs-state off"><strong>Your mailbox is not connected</strong>'
      + '<div class="co-sub">Connect it once and you can send a first mail '
      + 'straight from a deal, as yourself. Google asks for two permissions: '
      + 'to send mail on your behalf, and to see who a mail is from and its '
      + 'subject (never the text), so the platform can tell when a prospect '
      + 'answered. Tick both.' + ((box.domains || []).length
          ? ' Only a mailbox at ' + box.domains.map(esc).join(' or ') + ' can be connected.'
          : '') + '</div></div>'
      + '<div class="set-add" style="margin-top:12px">'
      + '<a class="btn primary sm" href="/api/mailbox/connect">Connect my mailbox</a>'
      + '</div>';
  }

  // The installation's side of it, for whoever runs the installation.
  var admin = '';
  if (box.can_setup) {
    admin = '<div class="mailbox-admin">';
    if (setup.source === 'server') {
      admin += '<div class="co-sub" style="margin:0">The Google client is set '
        + 'on the server itself.</div>';
    } else if (state.mailboxSetupOpen) {
      admin += '<div class="co-sub" style="margin:0 0 6px"><strong>Replace the '
        + 'Google client.</strong> Everybody who connected their mailbox '
        + 'through the old one connects again.</div>' + mailboxSetupForm(box);
    } else {
      admin += '<div class="co-sub" style="margin:0 0 8px">Google client set up'
        + (setup.set_by ? ' by ' + esc(setup.set_by) : '')
        + (setup.set_at ? ' on ' + esc(String(setup.set_at).slice(0, 10)) : '')
        + '. Its ID and secret are stored encrypted and are not shown.</div>'
        + '<button class="btn sm" data-act="mailbox-setup-open">Replace</button> '
        + '<button class="btn sm" data-act="mailbox-setup-remove">Remove</button>';
    }
    admin += '</div>';
  }

  return '<div class="panel" id="panel-mailbox" style="margin-bottom:14px">'
    + '<h3 style="margin:0 0 4px">Sending from your own mailbox</h3>' + intro
    + body + admin + '</div>';
}

function viewClients() {
  var data = state.data.clients;
  if (!data) return '<div class="view"><div class="empty">Loading</div></div>';
  var stats = data.stats;

  var html = '<div class="kpis">'
    + '<div class="kpi accent"><div class="k">Live MRR</div><div class="v">' + money(stats.mrr)
    + '</div><div class="sub">' + money(stats.arr) + ' a year</div></div>'
    + '<div class="kpi"><div class="k">Clients</div><div class="v">' + num(stats.count)
    + '</div><div class="sub">' + num(stats.seats) + ' users live</div></div>'
    + '<div class="kpi"><div class="k">Check-in due</div><div class="v">' + num(stats.due_now) + '</div></div>'
    + '<div class="kpi"><div class="k">At risk</div><div class="v">' + num(stats.at_risk)
    + '</div><div class="sub">' + num(stats.watch) + ' on watch</div></div>'
    + '<div class="kpi"><div class="k">Retention</div><div class="v">' + stats.retention + '%'
    + '</div><div class="sub">' + num(stats.churned) + ' churned</div></div>'
    + '</div>';

  html += '<div class="filterbar">' + segFilter()
    + '<select data-filter="clientStatus">'
    + '<option value="active"' + (state.clientStatus === 'active' ? ' selected' : '') + '>Active</option>'
    + '<option value="churned"' + (state.clientStatus === 'churned' ? ' selected' : '') + '>Churned</option>'
    + '<option value="all"' + (state.clientStatus === 'all' ? ' selected' : '') + '>All</option>'
    + '</select></div>';

  html += '<div class="view"><div class="list-wrap"><table class="list"><thead><tr>'
    + '<th>Industry</th><th>Client</th><th>Health</th><th class="hide-sm">Next check-in</th>'
    + '<th class="hide-sm">Live since</th><th class="hide-sm">Owner</th>'
    + '<th class="num">MRR</th></tr></thead><tbody>';
  data.clients.forEach(function (client) {
    html += '<tr data-client="' + client.id + '">'
      + '<td><div class="seg-cell"><div class="seg-stripe" style="background:' + client.segment_color
      + '"></div>' + segTag(client) + '</div></td>'
      + '<td><div class="co-name">' + esc(client.company) + '</div>'
      + '<div class="co-sub">' + esc(client.flag) + ' ' + esc(client.city || '') + ' &middot; '
      + num(client.seats) + ' users</div></td>'
      + '<td><span class="health" style="background:' + client.health_color + '"></span> '
      + esc(client.health_label) + '</td>'
      + '<td class="hide-sm">' + (client.status === 'churned'
        ? '<span class="stage-tag lost">churned</span>' : dueTag(client.next_meeting_date)) + '</td>'
      + '<td class="hide-sm">' + num(client.months_live) + ' months</td>'
      + '<td class="hide-sm"><div class="owner-cell">' + avatar(client.owner)
      + '<span>' + esc(client.owner ? client.owner.name.split(' ')[0] : '') + '</span></div></td>'
      + '<td class="num"><strong>' + money(client.mrr) + '</strong></td></tr>';
  });
  if (!data.clients.length) html += '<tr><td colspan="7"><div class="empty">No clients in this view.</div></td></tr>';
  return html + '</tbody></table></div></div>';
}

/* ---------------------------------------------------------------- REPORTS */

function viewReports() {
  var data = state.data.reports;
  if (!data) return '<div class="view"><div class="empty">Loading</div></div>';
  var head = data.headline;

  var html = '<div class="kpis">'
    + '<div class="kpi accent"><div class="k">Open pipeline</div><div class="v">' + money(head.open_mrr)
    + '</div><div class="sub">' + num(head.open_count) + ' deals</div></div>'
    + '<div class="kpi"><div class="k">Weighted</div><div class="v">' + money(head.weighted) + '</div></div>'
    + '<div class="kpi"><div class="k">Live MRR</div><div class="v">' + money(head.live_mrr)
    + '</div><div class="sub">' + num(head.won_count) + ' deals won</div></div>'
    + '<div class="kpi"><div class="k">Win rate</div><div class="v">'
    + (head.win_rate === null ? '-' : head.win_rate + '%') + '</div></div>'
    + '<div class="kpi"><div class="k">Days to win</div><div class="v">'
    + (head.avg_days_to_win === null ? '-' : head.avg_days_to_win) + '</div><div class="sub">average</div></div>'
    + '</div>';

  html += '<div class="view"><div class="cards-grid">';

  /* Two cuts of the same deals, because this floor is organised both ways.
     Industry is what the product is sold into; region is who runs it. What
     used to sit here was one owner per industry, which is a sentence nobody at
     Sabertask would say: an industry spans regions, so it spans people. The
     column now counts them. */
  html += '<div class="panel wide"><h3>By industry</h3>'
    + '<table class="list"><thead><tr><th>Industry</th>'
    + '<th class="num">People</th><th class="num">Open</th>'
    + '<th class="num">Open MRR</th><th class="num">Weighted</th><th class="num">Won</th>'
    + '<th class="num">Won MRR</th><th class="num">Win rate</th></tr></thead><tbody>';
  data.by_segment.forEach(function (row) {
    html += '<tr style="cursor:default">'
      + '<td><div class="seg-cell"><div class="seg-stripe" style="background:' + row.color + '"></div>'
      + '<strong>' + esc(row.label) + '</strong></div></td>'
      + '<td class="num">' + (row.people ? num(row.people) : '-') + '</td>'
      + '<td class="num">' + num(row.open_count) + '</td>'
      + '<td class="num"><strong>' + money(row.open_mrr) + '</strong></td>'
      + '<td class="num">' + money(row.weighted) + '</td>'
      + '<td class="num">' + num(row.won_count) + '</td>'
      + '<td class="num">' + money(row.won_mrr) + '</td>'
      + '<td class="num">' + (row.win_rate === null ? '-' : row.win_rate + '%') + '</td></tr>';
  });
  html += '</tbody></table></div>';

  html += '<div class="panel wide"><h3>By region</h3>'
    + '<div class="co-sub" style="margin:-6px 0 12px">Country for now: that is '
    + 'the region this app knows. A finer split needs the province on the '
    + 'company rather than guessed from the town.</div>'
    + '<table class="list"><thead><tr><th>Region</th>'
    + '<th class="num">People</th><th class="num">Open</th>'
    + '<th class="num">Open MRR</th><th class="num">Weighted</th><th class="num">Won</th>'
    + '<th class="num">Won MRR</th><th class="num">Win rate</th></tr></thead><tbody>';
  (data.by_country || []).forEach(function (row) {
    html += '<tr style="cursor:default">'
      + '<td><strong>' + esc(row.flag) + ' ' + esc(row.label) + '</strong></td>'
      + '<td class="num">' + (row.people ? num(row.people) : '-') + '</td>'
      + '<td class="num">' + num(row.open_count) + '</td>'
      + '<td class="num"><strong>' + money(row.open_mrr) + '</strong></td>'
      + '<td class="num">' + money(row.weighted) + '</td>'
      + '<td class="num">' + num(row.won_count) + '</td>'
      + '<td class="num">' + money(row.won_mrr) + '</td>'
      + '<td class="num">' + (row.win_rate === null ? '-' : row.win_rate + '%') + '</td></tr>';
  });
  if (!(data.by_country || []).length) {
    html += '<tr><td colspan="8"><div class="empty">No deals yet, so no region '
      + 'has numbers.</div></td></tr>';
  }
  html += '</tbody></table></div>';

  // Funnel
  html += '<div class="panel"><h3>Funnel</h3>';
  var top = Math.max.apply(null, data.funnel.map(function (r) { return r.ever_reached; }).concat([1]));
  data.funnel.forEach(function (row) {
    var width = Math.round(100 * row.ever_reached / top);
    html += '<div class="funnel-row"><span class="nm">' + esc(row.label) + '</span>'
      + '<span class="track"><span class="fill" style="width:' + width + '%">'
      + (row.ever_reached || '') + '</span></span>'
      + '<span class="pc" title="Share of everything that ever reached Lead">'
      + row.conversion + '%</span>'
      // The step on its own, which is the number that says where the leak is.
      + '<span class="pc step"'
      + (row.step_conversion === null || row.step_conversion === undefined
          ? '>&middot;'
          : ' title="Of those that reached the stage above">'
            + row.step_conversion + '%')
      + '</span></div>';
  });
  html += '</div>';

  // Team
  html += '<div class="panel"><h3>Team</h3><table class="list"><thead><tr>'
    + '<th>Rep</th><th class="num">Open</th><th class="num">Won MRR</th><th class="num">Win</th>'
    + '</tr></thead><tbody>';
  data.team.forEach(function (row) {
    html += '<tr style="cursor:default"><td><div class="owner-cell">' + avatar(row.user)
      + '<div><div style="font-weight:600">' + esc(row.user.name) + '</div>'
      + '<div style="margin-top:3px;display:flex;gap:4px">'
      + (row.segments.length
        ? row.segments.map(function (s) {
          return '<span class="seg-tag" style="background:' + s.color + '18;color:' + s.color
            + '"><span class="dot" style="background:' + s.color + '"></span>' + esc(s.short) + '</span>';
        }).join('')
        : '<span class="co-sub" style="margin:0">all industries</span>')
      + '</div></div></div></td>'
      + '<td class="num">' + num(row.open_count) + '<div class="co-sub">' + moneyShort(row.open_mrr) + '</div></td>'
      + '<td class="num">' + money(row.won_mrr) + '</td>'
      + '<td class="num">' + (row.win_rate === null ? '-' : row.win_rate + '%') + '</td></tr>';
  });
  html += '</tbody></table></div>';

  // Channels
  html += '<div class="panel"><h3>Where deals come from</h3><table class="list"><thead><tr>'
    + '<th>Source</th><th class="num">Deals</th><th class="num">Engaged</th><th class="num">Won MRR</th>'
    + '</tr></thead><tbody>';
  data.channels.forEach(function (row) {
    html += '<tr style="cursor:default"><td>' + esc(row.label) + '</td>'
      + '<td class="num">' + num(row.count) + '</td>'
      + '<td class="num">' + row.engage_rate + '%</td>'
      + '<td class="num">' + money(row.won_mrr) + '</td></tr>';
  });
  html += '</tbody></table></div>';

  // Why we lose
  html += '<div class="panel"><h3>Why we lose</h3>';
  if (!data.lost.length) html += '<div class="co-sub">Nothing lost yet.</div>';
  data.lost.forEach(function (row) {
    html += '<div style="margin-bottom:13px"><div style="display:flex;justify-content:space-between">'
      + '<strong>' + esc(row.label) + '</strong><span>' + num(row.count) + ' &middot; ' + money(row.mrr) + '</span></div>';
    row.notes.forEach(function (note) {
      html += '<div class="co-sub" style="margin-top:4px">' + esc(note.company) + ': ' + esc(note.note) + '</div>';
    });
    html += '</div>';
  });
  html += '</div>';

  // New MRR trend
  html += '<div class="panel wide"><h3>New MRR won, last 12 months</h3><div class="bars">';
  var peak = Math.max.apply(null, data.months.map(function (m) { return m.mrr; }).concat([1]));
  data.months.forEach(function (month) {
    var height = Math.round(100 * month.mrr / peak);
    html += '<div class="b" style="height:' + Math.max(height, 1) + '%" title="' + esc(month.label) + ' '
      + money(month.mrr) + '"><span>' + esc(month.label) + '</span></div>';
  });
  html += '</div><div style="height:22px"></div></div>';

  return html + '</div></div>';
}

/* ----------------------------------------------------------------- DRAWER */

function openDeal(id, keepTab) {
  // The cold mail travels with the deal, so the drawer never has to go and
  // fetch it when somebody opens the Mail tab. keepTab is for the actions on
  // that tab: they reopen the deal and must not throw you back to Overview.
  Promise.all([
    api('/api/deals/' + id),
    api('/api/mail/' + id)
  ]).then(function (both) {
    var data = both[0];
    data.mail = both[1];
    state.drawer = { kind: 'deal', data: data };
    if (!keepTab) state.drawerTab = 'overview';
    paintDrawer();
  }).catch(function (error) { toast(error.message); });
}

function openClient(id) {
  api('/api/clients/' + id).then(function (data) {
    state.drawer = { kind: 'client', data: data };
    state.drawerTab = 'overview';
    paintDrawer();
  }).catch(function (error) { toast(error.message); });
}

function openCompany(id) {
  api('/api/companies/' + id).then(function (data) {
    if (data.deals.length) { openDeal(data.deals[0].id); return; }
    state.drawer = { kind: 'company', data: data };
    state.drawerTab = 'overview';
    paintDrawer();
  }).catch(function (error) { toast(error.message); });
}

function closeDrawer() {
  state.drawer = null;
  document.getElementById('drawer').classList.remove('on');
  document.getElementById('scrim').classList.remove('on');
}

function paintDrawer() {
  var drawer = document.getElementById('drawer');
  if (!state.drawer) { closeDrawer(); return; }
  drawer.innerHTML = state.drawer.kind === 'deal' ? dealDrawer(state.drawer.data)
    : state.drawer.kind === 'client' ? clientDrawer(state.drawer.data)
      : companyDrawer(state.drawer.data);
  drawer.classList.add('on');
  document.getElementById('scrim').classList.add('on');
}

function dealDrawer(payload) {
  var deal = payload.deal;
  var mail = payload.mail || { status: 'none' };
  // Counted like the other tabs: how many mails this deal holds, written or
  // sent. Where it stands is on the tab itself, not on its label.
  var mailLabel = 'Mail (' + ((mail.history || []).length
    + ((mail.subject && mail.status === 'draft' && !mail.stopped) ? 1 : 0)) + ')';
  var tabs = [['overview', 'Overview'], ['mail', mailLabel],
    ['activity', 'Activity (' + payload.notes.length + ')'],
    ['contacts', 'Contacts (' + payload.contacts.length + ')'], ['quotes', 'Quotes (' + payload.quotes.length + ')']];

  var html = '<header><div class="top">'
    + '<div class="seg-bar" style="background:' + deal.segment_color + ';min-height:46px"></div>'
    + '<div style="flex:1"><h2>' + esc(deal.company) + '</h2>'
    + '<div class="sub">' + segTag(deal) + '<span>' + esc(deal.flag) + ' ' + esc(deal.city || '') + '</span>'
    + '<span>&middot;</span><span>' + esc(deal.title) + '</span>'
    + '<span>&middot;</span><span>'
    + (deal.website ? webLink(deal.website) + ' ' : '')
    + mapsLink({ name: deal.company, city: deal.city })
    + hubspotLink(deal.hubspot_id) + '</span></div></div>'
    + '<div class="drawer-acts">'
    + (deal.stage === 'won' ? '' : '<button class="btn ghost sm danger" data-act="deal-delete" '
      + 'data-id="' + deal.id + '" data-name="' + esc(deal.company || deal.title || '') + '">Delete</button>')
    + '<button class="btn ghost sm" data-act="close-drawer">Close</button></div></div>'
    + '<div class="sub" style="margin:12px 0 0;align-items:center">'
    + '<select data-act="stage" style="padding:6px 10px;border:1px solid var(--line);border-radius:8px">'
    + option(state.meta.stages.concat(state.meta.extra_stages), deal.stage) + '</select>'
    + '<span>owned by</span>' + avatar(deal.owner) + '<span>' + esc(deal.owner ? deal.owner.name : '') + '</span>'
    + '<span class="count-pill">' + deal.days_in_stage + 'd in stage</span>'
    + (deal.trial_day !== null && deal.trial_day !== undefined
      ? '<span class="count-pill">trial day ' + deal.trial_day + ' of ' + state.meta.app.trial_days + '</span>' : '')
    + '</div>'
    + '<div class="tabs">' + tabs.map(function (tab) {
      return '<button data-tab="' + tab[0] + '" class="' + (state.drawerTab === tab[0] ? 'on' : '') + '">'
        + tab[1] + '</button>';
    }).join('') + '</div></header><div class="content">';

  if (state.drawerTab === 'overview') {
    html += '<div class="money-box"><div class="lbl">Monthly recurring</div>'
      + '<div class="big">' + money(deal.mrr) + '</div>';
    deal.seat_lines.forEach(function (line) {
      html += '<div class="seat-row"><div><strong>' + num(line.seats) + '</strong> &times; ' + esc(line.label)
        + '<div class="who">' + (line.rate_missing ? 'price still to agree'
          : money(line.rate) + ' per user / month') + '</div></div>'
        + '<div><strong>' + (line.rate_missing ? '-' : money(line.mrr)) + '</strong></div></div>';
    });
    if (deal.rate_missing) {
      // Without this the only chance to price a negotiated tier is at creation,
      // which is the one moment nobody has negotiated anything yet.
      html += '<div class="seat-warn">Those seats are not in the monthly figure yet. '
        + 'Set what was agreed and the forecast stops reading low.'
        + deal.seat_lines.filter(function (line) { return line.rate_missing; })
          .map(function (line) {
            return '<div class="seat-warn-row"><label>' + esc(line.label) + ' per user / month</label>'
              + '<input id="d-rate-' + line.key + '" type="number" min="0" step="1" placeholder="0">'
              + '<button class="btn sm primary" data-act="save-rate" data-tier="' + line.key
              + '" data-id="' + deal.id + '">Save</button></div>';
          }).join('')
        + '</div>';
    }
    if (deal.onboarding_fee) {
      html += '<div class="seat-row"><div>Onboarding<div class="who">one-off</div></div>'
        + '<div><strong>' + money(deal.onboarding_fee) + '</strong></div></div>';
    }
    html += '<div class="seat-row" style="border-top-width:2px"><div><strong>Over '
      + deal.contract_months + ' months</strong></div><div><strong>' + money(deal.acv)
      + '</strong></div></div></div>';

    html += '<dl class="kv">'
      + '<dt>Industry</dt><dd>' + segTag(deal) + ' ' + esc(deal.segment_label) + '</dd>'
      + '<dt>Plan</dt><dd>' + esc(deal.plan_label) + '</dd>'
      + '<dt>Users</dt><dd>' + num(deal.seats) + ' of ' + (deal.field_staff ? num(deal.field_staff) : '?')
        + (deal.seats_estimated && deal.field_staff ? ' employees' : ' field staff')
      + (deal.seats_estimated
          ? '<div class="hs-warn" style="margin-top:4px">'
            + (deal.field_staff
              ? 'An estimate: ' + num(deal.field_staff) + ' is the whole organisation, '
                + 'not the people who would carry the app. Ask how many work in '
                + 'the field and set the seats.'
              : 'A starter figure, not a count: nobody has their headcount yet. '
                + 'Ask them, or look for it on their site from the Contacts tab, '
                + 'and set the seats.') + '</div>'
          : '') + '</dd>'
      + '<dt>Probability</dt><dd>' + deal.probability + '%, weighted ' + money(deal.weighted) + '</dd>'
      + '<dt>Source</dt><dd>' + esc(deal.channel_label) + '</dd>'
      + '<dt>Touches</dt><dd>' + deal.touch_count
      + (deal.days_since_touch !== null ? ', last ' + num(deal.days_since_touch) + ' days ago' : '') + '</dd>'
      + '<dt>Expected close</dt><dd>' + esc(deal.expected_close_date || 'not set') + '</dd>'
      + '</dl>';

    html += '<div style="margin-top:18px" class="field"><label>Next step</label>'
      + '<div class="step-row">'
      + '<input id="d-step" value="' + esc(deal.next_action || '') + '" placeholder="What happens next">'
      + '<input id="d-step-date" type="date" value="' + esc(deal.next_action_date || '') + '" style="max-width:160px">'
      + '<button class="btn sm primary" data-act="save-step">Save</button></div></div>';

    if (deal.lost_reason) {
      html += '<div class="field"><label>Lost because</label><div>' + esc(deal.lost_reason_label)
        + (deal.lost_reason_note ? ' - ' + esc(deal.lost_reason_note) : '') + '</div></div>';
    }
    if (deal.notes) {
      html += '<div class="field"><label>Account note</label><div style="line-height:1.65">'
        + esc(deal.notes) + '</div></div>';
    }

    html += '<h3 style="font-size:13px;margin:22px 0 10px">Stage history</h3><div class="timeline">';
    payload.history.slice().reverse().forEach(function (step) {
      html += '<div class="step"><strong>' + esc(step.to_label) + '</strong>'
        + (step.from_label ? ' <span style="color:var(--muted)">from ' + esc(step.from_label) + '</span>' : '')
        + '<div class="co-sub">' + step.at.slice(0, 10) + '</div></div>';
    });
    html += '</div>';
  }

  if (state.drawerTab === 'mail') {
    html += '<div class="mail-editor in-drawer">' + mailEditor(mail) + '</div>';
  }

  if (state.drawerTab === 'activity') {
    html += '<div class="field"><label>Log something</label>'
      + '<select id="n-kind" style="margin-bottom:8px">' + option(state.meta.note_kinds, 'call') + '</select>'
      + '<textarea id="n-body" placeholder="What happened"></textarea>'
      + '<button class="btn primary sm" data-act="add-note" style="margin-top:8px">Add to the log</button></div>';
    payload.notes.forEach(function (note) {
      html += '<div class="note ' + esc(note.kind) + '"><div class="h">'
        + '<span class="kind-tag">' + esc(note.kind_label) + '</span>'
        + '<span>' + note.created_at.slice(0, 10) + '</span>'
        + '<span>' + esc(note.author ? note.author.name : '') + '</span></div>'
        + '<div class="b">' + esc(note.body) + '</div></div>';
    });
    if (!payload.notes.length) html += '<div class="empty">Nothing logged yet.</div>';
  }

  if (state.drawerTab === 'contacts') {
    /* A lead arrives with a mailbox, not a person. Most companies publish the
       person on their own contact or team page, so this reads that page. On a
       button rather than on every push: measured on twelve of these very
       companies, their sites published nobody at all while the reading cost up
       to eight seconds, so automatic it would slow every push down to nearly
       always add nothing. Here a rep spends it on the one that matters. */
    html += '<button class="btn sm" data-act="find-contact" data-company="'
      + deal.company_id + '" style="margin-bottom:12px">'
      + 'Find the right person on their site</button>'
      + '<div class="co-sub" style="margin:-6px 0 14px">Reads their contact and '
      + 'team pages for a name with a job title next to it, and how many people '
      + 'they say they are. What it finds is a suggestion: check the name '
      + 'against the page before you write to them. Finds nothing if they '
      + 'publish nothing.</div>';
    payload.contacts.forEach(function (contact) {
      html += '<div class="card" style="padding:13px;margin-bottom:9px">'
        + '<div style="font-weight:650">' + esc(contact.name)
        + (contact.is_primary ? ' <span class="count-pill">primary</span>' : '') + '</div>'
        + '<div class="co-sub">' + esc(contact.role_title || '') + '</div>'
        + '<div class="co-sub">' + (contact.email ? '<a href="mailto:' + esc(contact.email) + '">'
          + esc(contact.email) + '</a>' : '') + (contact.phone ? ' &middot; ' + esc(contact.phone) : '') + '</div>'
        + (contact.notes ? '<div class="co-sub">' + esc(contact.notes) + '</div>' : '')
        + '</div>';
    });
    if (!payload.contacts.length) html += '<div class="empty">No contacts yet.</div>';
  }

  if (state.drawerTab === 'quotes') {
    html += '<button class="btn primary sm" data-act="new-quote" style="margin-bottom:14px">'
      + 'Freeze a quote from this deal</button>';
    html += '<div class="co-sub" style="margin-bottom:14px">A quote copies the seats, rates and term as '
      + 'they are now. Editing the deal afterwards never changes a document the customer already has.</div>';
    payload.quotes.forEach(function (quote) {
      html += '<div class="card" style="padding:13px;margin-bottom:9px;display:flex;'
        + 'justify-content:space-between;align-items:center">'
        + '<div><div style="font-weight:700">' + esc(quote.number)
        + ' <span class="stage-tag' + (quote.status === 'accepted' ? ' won' : '') + '">'
        + esc(quote.status) + '</span></div>'
        + '<div class="co-sub">' + money(quote.mrr) + ' / mo &middot; ' + num(quote.seats) + ' users &middot; '
        + quote.contract_months + ' months &middot; ' + money(quote.acv) + ' total</div></div>'
        + '<a class="btn sm" href="' + esc(quote.url) + '" target="_blank">Open</a></div>';
    });
    if (!payload.quotes.length) html += '<div class="empty">No quotes on this deal yet.</div>';
  }

  return html + '</div>';
}

function clientDrawer(payload) {
  var client = payload.client;
  var html = '<header><div class="top">'
    + '<div class="seg-bar" style="background:' + client.segment_color + ';min-height:46px"></div>'
    + '<div style="flex:1"><h2>' + esc(client.company) + '</h2>'
    + '<div class="sub">' + segTag(client) + '<span>' + esc(client.flag) + ' ' + esc(client.city || '') + '</span>'
    + '<span class="health" style="background:' + client.health_color + '"></span>'
    + '<span>' + esc(client.health_label) + '</span></div></div>'
    + '<button class="btn ghost sm" data-act="close-drawer">Close</button></div>'
    + '<div class="tabs"><button class="on">Post-sale</button></div></header><div class="content">';

  html += '<div class="money-box"><div class="lbl">Live monthly recurring</div>'
    + '<div class="big">' + money(client.mrr) + '</div>'
    + '<div class="seat-row"><div>' + num(client.seats) + ' users live</div>'
    + '<div>' + money(client.arr) + ' a year</div></div></div>';

  html += '<dl class="kv">'
    + '<dt>Industry</dt><dd>' + segTag(client) + ' ' + esc(client.segment_label) + '</dd>'
    + '<dt>Live since</dt><dd>' + esc(client.started_on || '-') + ' (' + client.months_live + ' months)</dd>'
    + '<dt>Go live</dt><dd>' + esc(client.go_live_on || '-') + '</dd>'
    + '<dt>Next check-in</dt><dd>' + (client.next_meeting_date
      ? esc(client.next_meeting_date) + ' ' + dueTag(client.next_meeting_date) : 'none') + '</dd>'
    + '<dt>Owner</dt><dd>' + esc(client.owner ? client.owner.name : '') + '</dd>'
    + '<dt>Status</dt><dd>' + esc(client.status)
    + (client.churned_on ? ' on ' + esc(client.churned_on) : '') + '</dd>'
    + '</dl>';

  if (client.churn_reason) {
    html += '<div class="field" style="margin-top:14px"><label>Churn reason</label><div>'
      + esc(client.churn_reason) + '</div></div>';
  }
  if (client.notes) {
    html += '<div class="field"><label>Account note</label><div style="line-height:1.65">'
      + esc(client.notes) + '</div></div>';
  }

  if (client.status === 'active') {
    html += '<div class="field" style="margin-top:18px"><label>Health</label>'
      + '<select data-act="health">' + option(state.meta.health_states, client.health) + '</select></div>'
      + '<button class="btn primary sm" data-act="log-meeting">Log a check-in</button>';
  }

  html += '<h3 style="font-size:13px;margin:24px 0 10px">Check-in history</h3>';
  payload.meetings.forEach(function (meeting) {
    html += '<div class="note"><div class="h"><span class="kind-tag">' + esc(meeting.held_on) + '</span>'
      + '<span>' + esc(meeting.health_label) + '</span>'
      + '<span>' + esc(meeting.author ? meeting.author.name : '') + '</span></div>'
      + '<div class="b">' + esc(meeting.summary || '') + '</div>'
      + (meeting.actions ? '<div class="co-sub" style="margin-top:5px"><strong>Actions:</strong> '
        + esc(meeting.actions) + '</div>' : '') + '</div>';
  });
  if (!payload.meetings.length) html += '<div class="empty">No check-ins logged yet.</div>';

  return html + '</div>';
}

function companyDrawer(payload) {
  var company = payload.company;
  return '<header><div class="top">'
    + '<div class="seg-bar" style="background:' + company.segment_color + ';min-height:46px"></div>'
    + '<div style="flex:1"><h2>' + esc(company.name) + '</h2>'
    + '<div class="sub">' + segTag(company) + '<span>' + esc(company.flag) + ' '
    + esc(company.city || '') + '</span></div></div>'
    + '<button class="btn ghost sm" data-act="close-drawer">Close</button></div></header>'
    + '<div class="content"><dl class="kv">'
    + '<dt>Industry</dt><dd>' + esc(company.segment_label) + '</dd>'
    + '<dt>Field staff</dt><dd>' + (company.field_staff ? num(company.field_staff) : '-') + '</dd>'
    + '<dt>Sites</dt><dd>' + (company.sites || '-') + '</dd>'
    + '<dt>Runs today</dt><dd>' + esc(company.current_tool || '-') + '</dd>'
    + '<dt>Website</dt><dd>'
    + (company.website ? webLink(company.website) : 'none on file')
    + ' <span class="sub-sep">&middot;</span> ' + mapsLink(company) + '</dd>'
    + '<dt>Owner</dt><dd>' + esc(company.owner ? company.owner.name : '') + '</dd>'
    + '</dl><div style="margin-top:16px;line-height:1.65">' + esc(company.notes || '') + '</div>'
    + '<button class="btn primary sm" data-act="new-deal-for" data-company="' + company.id
    + '" style="margin-top:18px">Open a deal on this company</button></div>';
}

/* ------------------------------------------------------------------ MODAL */

function modal(html) {
  document.getElementById('modal').innerHTML = html;
  document.getElementById('modal-wrap').classList.add('on');
}
function closeModal() { document.getElementById('modal-wrap').classList.remove('on'); }

function newDealModal(companyId) {
  modal('<h3>New deal</h3>'
    + '<div class="hint">Leave the owner alone and the deal goes to whoever owns that industry.</div>'
    + '<div class="body">'
    + '<div class="field"><label>Company</label><input id="m-company" placeholder="Organisation name"></div>'
    + '<div class="grid2">'
    + '<div class="field"><label>Industry</label><select id="m-segment">'
    + option(state.meta.segments, state.segments[0] || 'cleaning') + '</select></div>'
    + '<div class="field"><label>Country</label><select id="m-country">'
    + option(state.meta.countries, 'BE') + '</select></div></div>'
    + '<div class="field"><label>City</label><input id="m-city"></div>'
    + '<div class="grid4">'
    + state.meta.seat_tiers.map(function (tier) {
      return '<div class="field"><label>' + esc(tier.label) + '</label>'
        + '<input id="m-' + tier.key + '" type="number" min="0" value="0">'
        + '<div class="co-sub">' + (tier.custom ? 'Custom price' : money(tier.rate) + ' / user')
        + '</div></div>';
    }).join('') + '</div>'
    + customRateField()
    + '<div class="grid2">'
    + '<div class="field"><label>Term (months)</label><input id="m-months" type="number" value="12"></div>'
    + '<div class="field"><label>Source</label><select id="m-channel">'
    + option(state.meta.channels, 'outbound_mail') + '</select></div></div>'
    + '</div><div class="foot"><button class="btn" data-act="close-modal">Cancel</button>'
    + '<button class="btn primary" data-act="save-deal" data-company="' + (companyId || '') + '">Create</button></div>');
}

function customRateField() {
  // Enterprise is "Custom" on Sabertask's price list, so the rep types what was
  // negotiated. Left empty it stays 0, and the deal says its MRR reads short.
  var custom = (state.meta.seat_tiers || []).filter(function (tier) { return tier.custom; });
  if (!custom.length) return '';
  return custom.map(function (tier) {
    return '<div class="field"><label>' + esc(tier.label) + ' rate per user / month</label>'
      + '<input id="m-rate-' + tier.key + '" type="number" min="0" step="1" placeholder="Negotiated">'
      + '<div class="co-sub">Only needed if you sold ' + esc(tier.label) + ' seats</div></div>';
  }).join('');
}

function completeModal(itemId, title) {
  modal('<h3>Done: ' + esc(title) + '</h3>'
    + '<div class="hint">What happens next on this deal? A deal with no next step is a deal going quiet, '
    + 'so say so deliberately if there really is nothing.</div>'
    + '<div class="body">'
    + '<div class="field"><label>What did you do</label><textarea id="c-note" '
    + 'placeholder="Optional, goes into the activity log"></textarea></div>'
    + '<div class="field"><label>Next step</label><input id="c-step" placeholder="The next thing"></div>'
    + '<div class="field"><label>By when</label><input id="c-date" type="date"></div>'
    + '</div><div class="foot">'
    + '<button class="btn" data-act="complete-nothing" data-id="' + esc(itemId) + '">Nothing planned</button>'
    + '<button class="btn primary" data-act="complete-next" data-id="' + esc(itemId) + '">Save</button></div>');
}

function lostModal(dealId) {
  modal('<h3>Why did we lose it?</h3>'
    + '<div class="hint">The reason is the only thing a lost deal is still worth.</div>'
    + '<div class="body">'
    + '<div class="field"><label>Reason</label><select id="l-reason">'
    + option(state.meta.lost_reasons, 'price') + '</select></div>'
    + '<div class="field"><label>What actually happened</label><textarea id="l-note"></textarea></div>'
    + '</div><div class="foot"><button class="btn" data-act="close-modal">Cancel</button>'
    + '<button class="btn primary" data-act="save-lost" data-id="' + dealId + '">Mark lost</button></div>');
}

function meetingModal(clientId) {
  modal('<h3>Log a check-in</h3>'
    + '<div class="hint">The next check-in moves one month on from the date you held this one.</div>'
    + '<div class="body">'
    + '<div class="field"><label>Held on</label><input id="mt-date" type="date" value="'
    + new Date().toISOString().slice(0, 10) + '"></div>'
    + '<div class="field"><label>Health</label><select id="mt-health">'
    + option(state.meta.health_states, 'green') + '</select></div>'
    + '<div class="field"><label>Summary</label><textarea id="mt-summary"></textarea></div>'
    + '<div class="field"><label>Actions</label><textarea id="mt-actions"></textarea></div>'
    + '</div><div class="foot"><button class="btn" data-act="close-modal">Cancel</button>'
    + '<button class="btn primary" data-act="save-meeting" data-id="' + clientId + '">Log it</button></div>');
}

function taskModal() {
  modal('<h3>New task</h3><div class="body">'
    + '<div class="field"><label>What</label><input id="t-title"></div>'
    + '<div class="grid2">'
    + '<div class="field"><label>Kind</label><select id="t-kind">' + option(state.meta.task_kinds, 'todo') + '</select></div>'
    + '<div class="field"><label>Priority</label><select id="t-priority">'
    + option(state.meta.priorities, 'normal') + '</select></div></div>'
    + '<div class="field"><label>Due</label><input id="t-due" type="date" value="'
    + new Date().toISOString().slice(0, 10) + '"></div>'
    + '</div><div class="foot"><button class="btn" data-act="close-modal">Cancel</button>'
    + '<button class="btn primary" data-act="save-task">Create</button></div>');
}

function importModal() {
  modal('<h3>Import prospects from CSV</h3>'
    + '<div class="hint">Columns are guessed from the header row. Every row becomes a company, a primary '
    + 'contact and a lead, routed to the rep who owns that industry. A prospecting export works as it '
    + 'comes: the city and the country are read out of a one-line address, and a SIC code picks the '
    + 'industry over the one below.</div>'
    + '<div class="body"><div class="field"><label>File</label>'
    + '<input id="i-file" type="file" accept=".csv,text/csv"></div>'
    + '<div class="field"><label>Industry if the file does not say</label>'
    + '<select id="i-segment">' + option(state.meta.segments, 'cleaning') + '</select></div>'
    + '<div id="i-preview"></div></div>'
    + '<div class="foot"><button class="btn" data-act="close-modal">Cancel</button>'
    + '<button class="btn primary" data-act="do-import">Analyse and import</button></div>');
}

/* ------------------------------------------------------------------- data */

function load() {
  var jobs = [];
  if (state.nav === 'today') {
    jobs.push(api('/api/today' + qs('scope=' + state.scope)).then(function (data) {
      state.data.today = data;
    }));
  }
  if (state.nav === 'pipeline') {
    var extra = [];
    if (state.owner) extra.push('owner_id=' + state.owner);
    if (state.channel) extra.push('channel=' + state.channel);
    jobs.push(api('/api/deals' + qs(extra.join('&'))).then(function (data) {
      state.data.deals = data;
    }));
  }
  if (state.nav === 'companies') {
    jobs.push(api('/api/companies' + qs('scope=nurture'
      + (state.owner ? '&owner_id=' + state.owner : ''))).then(function (data) {
      state.data.companies = data;
    }));
  }
  if (state.nav === 'leads') {
    jobs.push(api('/api/leads' + qs('status=' + state.leadStatus
      + (state.leadSearchId ? '&search_id=' + state.leadSearchId : '')
      + (state.leadCountry ? '&country=' + encodeURIComponent(state.leadCountry) : '')
      + (state.leadSize ? '&size=' + encodeURIComponent(state.leadSize) : '')
      + (state.leadContact ? '&contact=' + encodeURIComponent(state.leadContact) : '')
      + (state.leadQ ? '&q=' + encodeURIComponent(state.leadQ) : ''))).then(function (data) {
      // A lead judged a moment ago may still be on its way through the
      // server; it does not come back onto the list in the meantime.
      var gone = state.leadsGone || {};
      data.rows = data.rows.filter(function (row) {
        return !(gone[row.id] && row.status === 'new');
      });
      state.data.leads = data;
    }));
    jobs.push(api('/api/leads/searches').then(function (data) {
      state.data.leadSearches = data;
    }));
  }
  if (state.nav === 'clients') {
    jobs.push(api('/api/clients' + qs('status=' + state.clientStatus)).then(function (data) {
      state.data.clients = data;
    }));
  }
  if (state.nav === 'settings') {
    jobs.push(api('/api/settings').then(function (data) { state.data.settings = data; }));
    jobs.push(api('/api/hubspot').then(function (data) { state.data.hubspot = data; }));
    jobs.push(api('/api/users').then(function (data) { state.data.users = data; }));
  }
  if (state.nav === 'reports') {
    jobs.push(api('/api/reports').then(function (data) { state.data.reports = data; }));
  }
  // Today's badge should be right whichever view is open.
  if (state.nav !== 'today') {
    jobs.push(api('/api/today?scope=mine').then(function (data) { state.data.today = data; }));
  }
  return Promise.all(jobs).then(paint).catch(function (error) {
    if (error.message !== 'auth') toast(error.message);
  });
}

function paint() {
  var views = {
    today: viewToday, pipeline: viewPipeline, companies: viewCompanies,
    leads: viewLeads, clients: viewClients, reports: viewReports,
    settings: viewSettings
  };
  document.getElementById('view-name').textContent =
    (NAV.filter(function (n) { return n.key === state.nav; })[0] || {}).label || '';
  document.getElementById('body').innerHTML = views[state.nav]();
  renderRail();
  renderDesk();
  markScrollers();
  if (state.nav === 'pipeline' && state.pipelineView === 'board') wireDragDrop();
  // Arrived from a setup task on Today: bring the panel it is about into view
  // and mark it for a moment, so nobody has to look for it.
  if (state.nav === 'settings' && state.focusPanel && state.data.settings) {
    var panel = document.getElementById('panel-' + state.focusPanel);
    state.focusPanel = '';
    if (panel) {
      panel.scrollIntoView({ block: 'start' });
      panel.classList.add('focus-flash');
      setTimeout(function () { panel.classList.remove('focus-flash'); }, 1800);
    }
  }
}

/* Which tables are currently too wide for their card. The sticky action column
   only casts a shadow while there is something sliding under it, and a table
   that fits should look like a plain table. Width is not knowable from the
   markup, so it is measured after drawing and again when the window changes. */
function markScrollers() {
  [].forEach.call(document.querySelectorAll('.list-wrap'), function (wrap) {
    wrap.classList.toggle('scrolls', wrap.scrollWidth > wrap.clientWidth + 1);
  });
}

window.addEventListener('resize', markScrollers);

/* Both settings live in /api/meta as well: the country list drives filters
   everywhere and the currency drives every amount on screen, so a change to
   either is pulled back before anything is drawn again. */
function takeMeta(meta) {
  state.meta = meta;
  // Taking the whole prospect list out as a file is off during a trial: the
  // list is the thing being trialled. The endpoint refuses either way; this
  // keeps the button off the screen rather than letting somebody press it
  // and read a refusal. Done here so it holds from the very first paint and
  // not only after a setting was changed.
  if (!meta.export_enabled) {
    var knop = document.getElementById('btn-export');
    if (knop) knop.remove();
  }
}

function refreshMeta() {
  return api('/api/meta').then(function (meta) {
    takeMeta(meta);
    return load();
  });
}

/* Which screen is open is kept in the address, after the #. A reload, a
   bookmark or a link pasted to a colleague then opens the same screen, where
   it used to drop everybody back on Today. It replaces the address and does
   not add to the history, so Back still leaves the app as it always did. */
function navFromAddress() {
  var wanted = (window.location.hash || '').replace(/^#/, '');
  return NAV.some(function (n) { return n.key === wanted; }) ? wanted : null;
}

function rememberNav() {
  try {
    if (navFromAddress() !== state.nav) {
      window.history.replaceState(null, '', window.location.pathname + '#' + state.nav);
    }
  } catch (error) { /* an address that cannot be written is not worth a failure */ }
}

function go(nav) {
  state.nav = nav;
  rememberNav();
  document.getElementById('body').innerHTML = '<div class="view"><div class="empty">Loading</div></div>';
  load();
}

// Somebody typed or pasted another screen into the address by hand.
window.addEventListener('hashchange', function () {
  var wanted = navFromAddress();
  if (wanted && wanted !== state.nav) go(wanted);
});

/* -------------------------------------------------------------- drag drop */

function wireDragDrop() {
  var dragged = null;
  document.querySelectorAll('.deal-card').forEach(function (card) {
    card.addEventListener('dragstart', function () {
      dragged = card.dataset.deal;
      card.classList.add('dragging');
    });
    card.addEventListener('dragend', function () { card.classList.remove('dragging'); });
  });
  document.querySelectorAll('.col').forEach(function (col) {
    col.addEventListener('dragover', function (event) {
      event.preventDefault();
      col.classList.add('drop');
    });
    col.addEventListener('dragleave', function () { col.classList.remove('drop'); });
    col.addEventListener('drop', function (event) {
      event.preventDefault();
      col.classList.remove('drop');
      if (!dragged) return;
      moveStage(dragged, col.dataset.stage);
      dragged = null;
    });
  });
}

function moveStage(dealId, stage) {
  if (stage === 'lost') { lostModal(dealId); return; }
  api('/api/deals/' + dealId, { method: 'PATCH', body: { stage: stage } })
    .then(function () {
      toast('Moved to ' + (state.meta.stages.concat(state.meta.extra_stages)
        .filter(function (s) { return s.key === stage; })[0] || {}).label);
      if (state.drawer && state.drawer.kind === 'deal') openDeal(dealId);
      load();
    })
    .catch(function (error) { toast(error.message); });
}

/* --------------------------------------------------------------- handlers */

document.addEventListener('click', function (event) {
  // A row opens a drawer, and some rows carry a link to the prospect's own
  // site. Without this the link opened the drawer as well, so the rep got a
  // new tab and a drawer he did not ask for, on top of each other.
  if (event.target.closest('a[href]')) return;

  var target = event.target.closest('[data-nav],[data-act],[data-seg],[data-view],[data-tab],'
    + '[data-deal],[data-company],[data-client],[data-complete],[data-open-deal],'
    + '[data-region]');
  if (!target) return;

  if (target.dataset.nav) { go(target.dataset.nav); return; }

  if (target.dataset.region !== undefined && !target.dataset.act) {
    // The same pill a second time lets go of the region. `Clear` carries an
    // empty code, so it lands on the same line.
    state.country = state.country === target.dataset.region
      ? '' : target.dataset.region;
    load();
    return;
  }

  if (target.dataset.seg !== undefined && !target.dataset.act) {
    var key = target.dataset.seg;
    if (!key) state.segments = [];
    else {
      var at = state.segments.indexOf(key);
      if (at >= 0) state.segments.splice(at, 1); else state.segments.push(key);
    }
    load();
    return;
  }

  if (target.dataset.search && !target.dataset.act) {
    var picked = parseInt(target.dataset.search, 10);
    state.leadSearchId = state.leadSearchId === picked ? null : picked;
    load();
    return;
  }


  if (target.dataset.view) { state.pipelineView = target.dataset.view; paint(); return; }
  if (target.dataset.tab) { state.drawerTab = target.dataset.tab; paintDrawer(); return; }

  if (target.dataset.complete) {
    event.stopPropagation();
    var item = target.closest('.feed-item');
    var title = item ? item.querySelector('.t').textContent : 'this';
    if (target.dataset.complete.indexOf('deal-') === 0) {
      completeModal(target.dataset.complete, title);
    } else {
      api('/api/today/' + target.dataset.complete + '/complete', { method: 'POST', body: {} })
        .then(function () { toast('Done'); load(); })
        .catch(function (error) { toast(error.message); });
    }
    return;
  }

  if (target.dataset.openDeal) { openDeal(target.dataset.openDeal); return; }
  if (target.dataset.openClient && !target.dataset.openDeal) { openClient(target.dataset.openClient); return; }

  if (target.dataset.deal && !target.dataset.act) { openDeal(target.dataset.deal); return; }
  if (target.dataset.client && !target.dataset.act) { openClient(target.dataset.client); return; }
  if (target.dataset.company && !target.dataset.act) { openCompany(target.dataset.company); return; }

  var act = target.dataset.act;
  if (!act) return;

  if (act === 'logout') {
    api('/api/logout', { method: 'POST' }).then(function () { window.location.href = '/login'; });
  }
  if (act === 'close-drawer') closeDrawer();
  if (act === 'close-modal') closeModal();
  if (act === 'new-task') taskModal();
  if (act === 'new-company' || act === 'new-deal') newDealModal();
  if (act === 'new-deal-for') newDealModal(target.dataset.company);
  if (act === 'log-meeting') meetingModal(state.drawer.data.client.id);
  if (act === 'import') importModal();

  if (act === 'save-step') {
    api('/api/deals/' + state.drawer.data.deal.id, {
      method: 'PATCH',
      body: {
        next_action: document.getElementById('d-step').value || null,
        next_action_date: document.getElementById('d-step-date').value || null
      }
    }).then(function () {
      toast('Next step saved');
      openDeal(state.drawer.data.deal.id);
      load();
    }).catch(function (error) { toast(error.message); });
  }

  if (act === 'add-note') {
    var body = document.getElementById('n-body').value.trim();
    if (!body) { toast('Write something first'); return; }
    api('/api/deals/' + state.drawer.data.deal.id + '/notes', {
      method: 'POST',
      body: { kind: document.getElementById('n-kind').value, body: body }
    }).then(function () {
      toast('Logged');
      openDeal(state.drawer.data.deal.id);
      load();
    }).catch(function (error) { toast(error.message); });
  }

  if (act === 'country-add') {
    var code = document.getElementById('c-code').value.trim();
    var label = document.getElementById('c-name').value.trim();
    if (code.length !== 2) { toast('A country code is two letters'); return; }
    api('/api/settings/countries', { method: 'POST', body: { code: code, label: label || code } })
      .then(function (row) {
        toast(row.flag + ' ' + row.label + ' added, searchable now');
        return refreshMeta();
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'country-remove') {
    api('/api/settings/countries/' + target.dataset.code, { method: 'DELETE' })
      .then(function () { toast('Removed from the search'); return refreshMeta(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'user-add') {
    var naam = document.getElementById('u-name').value.trim();
    var adres = document.getElementById('u-email').value.trim();
    var rol = document.getElementById('u-role').value;
    var vakken = [].map.call(
      document.querySelectorAll('#u-segs input:checked'),
      function (b) { return b.value; });
    var landen = [].map.call(
      document.querySelectorAll('#u-regions input:checked'),
      function (b) { return b.value; });
    if (naam.length < 2) { toast('Give them a name'); return; }
    if (!adres) { toast('An email address is how they sign in'); return; }
    toast('Inviting ' + naam);
    api('/api/users', { method: 'POST', body: {
      name: naam, email: adres, role: rol, segments: vakken.join(','),
      regions: landen.join(',')
    } }).then(function (out) {
      // The account is made before the mail goes out, so a mail that fails
      // leaves somebody to invite again rather than half a user. Say which
      // happened instead of a cheerful "done".
      toast(out.invited
        ? 'Invitation sent to ' + out.user.email
        : 'Account made, but the mail did not go: ' + out.problem);
      return refreshMeta();
    }).catch(function (error) { toast(error.message); });
  }

  if (act === 'user-invite') {
    var inviteLabel = target.textContent;
    target.disabled = true;
    target.textContent = 'Sending';
    api('/api/users/' + target.dataset.id + '/invite', { method: 'POST' })
      .then(function (out) {
        toast((target.dataset.again ? 'Sent again to ' : 'Invitation sent to ')
          + out.user.email);
        return load();
      }).catch(function (error) {
        toast(error.message);
        target.disabled = false;
        target.textContent = inviteLabel;
      });
  }

  if (act === 'user-active') {
    var aan = target.dataset.to === '1';
    if (!aan && !window.confirm('Switch this account off? They cannot sign in '
        + 'any more. Their name stays on everything they worked on.')) return;
    api('/api/users/' + target.dataset.id, { method: 'PATCH',
      body: { active: aan } })
      .then(function () { toast(aan ? 'Switched on' : 'Switched off'); return refreshMeta(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'hubspot-connect') {
    var field = document.getElementById('hs-token');
    var token = field ? field.value.trim() : '';
    if (!token) { toast('Paste the token from your private app first'); return; }
    toast('Checking the token with HubSpot');
    api('/api/hubspot/connect', { method: 'POST', body: { token: token } })
      .then(function (data) {
        // Out of the field the moment it is stored, so it is not left sitting
        // in a form on a screen somebody walks away from.
        if (field) field.value = '';
        toast('Connected to ' + (data.account || ('portal ' + data.portal_id)));
        load();
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'hubspot-sync') {
    toast('Sending everything to HubSpot');
    api('/api/hubspot/sync', { method: 'POST' })
      .then(function (data) {
        toast(num(data.synced) + ' in HubSpot'
          + (data.failed ? ', ' + num(data.failed) + ' failed' : ''));
        load();
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'hubspot-check') {
    toast('Asking HubSpot');
    api('/api/hubspot/check', { method: 'POST' })
      .then(function (data) {
        toast('Connected to ' + (data.account || ('portal ' + data.portal_id)));
        load();
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'hubspot-disconnect') {
    if (!window.confirm('Disconnect HubSpot? Nothing will be sent to your CRM '
        + 'until somebody connects it again.')) return;
    api('/api/hubspot/disconnect', { method: 'POST' })
      .then(function () { toast('HubSpot disconnected'); load(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'currency') {
    api('/api/settings/currency', { method: 'PATCH', body: { currency: target.dataset.code } })
      .then(function (block) {
        toast('Reading in ' + block.current);
        return refreshMeta();
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'lead-search') {
    var brief = document.getElementById('lead-brief').value.trim();
    if (brief.length < 4) { toast('Say what you are looking for'); return; }
    state.leadBrief = brief;
    state.leadSearching = true;
    state.leadStatus = 'new';
    paint();
    api('/api/leads/search', { method: 'POST', body: { brief: brief } })
      .then(function (result) {
        state.leadSearching = false;
        state.leadResult = result;
        state.leadSearchId = result.search_id;
        toast(num(result.shown) + ' on the list');
        load();
      }).catch(function (error) {
        state.leadSearching = false;
        state.leadResult = null;
        toast(error.message);
        paint();
      });
  }

  if (act === 'lead-clear') {
    state.leadCountry = '';
    state.leadSize = '';
    state.leadContact = '';
    state.leadQ = '';
    state.leadSearchId = '';
    load();
  }

  if (act === 'lead-add-all') {
    // Every filter on screen goes with it, or the button adds something other
    // than what it says. And it asks first: on an unfiltered list this is
    // thousands of companies in the pipeline at once.
    var hoeveel = (state.data.leads && state.data.leads.matching) || 0;
    if (hoeveel > 50 && !window.confirm('Add all ' + num(hoeveel) + ' of these to the '
        + 'pipeline? They each become a company and a deal, routed to whoever '
        + 'covers their country.')) return;
    toast('Adding ' + hoeveel);
    api('/api/leads/add-all', {
      method: 'POST',
      body: {
        segment: state.segments.join(','), search_id: state.leadSearchId,
        country: state.leadCountry, size: state.leadSize,
        contact: state.leadContact, q: state.leadQ
      }
    }).then(function (result) {
      var desks = Object.keys(result.owners).map(function (name) {
        return num(result.owners[name]) + ' to ' + name;
      }).join(', ');
      toast(num(result.added) + ' added' + (desks ? ': ' + desks : ''));
      load();
    }).catch(function (error) { toast(error.message); });
  }

  if (act === 'lead-add') {
    var addId = target.dataset.id;
    // The request goes out first. Whatever the screen does next, the lead is
    // on its way: a row must never vanish without having been sent.
    var adding = api('/api/leads/' + addId + '/add', { method: 'POST', body: {} });
    leadLeaves(addId, 'added');
    toast('Added to the pipeline');
    adding
      .then(function (result) {
        toast('Added, routed to ' + (result.owner || 'you')
          + (result.preparing ? '. The first mail is being written.' : ''));
        leadsSettle();
      }).catch(function (error) { leadComesBack(addId, error); });
  }

  if (act === 'lead-dismiss') {
    var dropId = target.dataset.id;
    var dropping = api('/api/leads/' + dropId + '/dismiss', { method: 'POST', body: {} });
    leadLeaves(dropId, 'dismissed');
    toast('Left alone');
    dropping
      .then(leadsSettle)
      .catch(function (error) { leadComesBack(dropId, error); });
  }

  if (act === 'mail-draft-all') {
    if (state.draftingAll) return;
    state.draftingAll = true;
    target.disabled = true;
    target.classList.add('busy');
    target.innerHTML = '<span class="spinner inline"></span>Writing the open mails';
    toast('Writing the open ones. This takes a while with many deals.');
    api('/api/mail/draft-all?scope=team', { method: 'POST', body: {} })
      .then(function (result) {
        state.draftingAll = false;
        toast(result.written ? result.written + ' drafted' : 'Nothing left to draft');
        load();
      }).catch(function (error) {
        state.draftingAll = false;
        toast(error.message);
        load();
      });
  }

  if (act === 'mail-draft') {
    // The flag lives in state, not on the button, so a repaint of the drawer
    // while the model writes still shows that it is writing.
    var writingId = mailDeal();
    if (!writingId || state.mailWriting === writingId) return;
    var writingRow = (state.drawer.data && state.drawer.data.mail) || {};
    state.mailWriting = writingId;
    paintDrawer();
    api('/api/mail/' + writingId + '/draft', { method: 'POST', body: {} })
      .then(function () {
        state.mailWriting = null;
        toast(writingRow.step ? 'Follow-up ' + writingRow.step + ' drafted' : 'Drafted');
        // Back on the same deal if it is still open; somebody who moved on to
        // another deal meanwhile is left where they are.
        if (mailDeal() === writingId) openDeal(writingId, true);
        load();
      })
      .catch(function (error) {
        state.mailWriting = null;
        if (mailDeal() === writingId) paintDrawer();
        toast(error.message);
      });
  }

  if (act === 'mail-save') {
    api('/api/mail/' + mailDeal(), {
      method: 'PATCH',
      body: {
        subject: document.getElementById('mail-subject').value,
        body: document.getElementById('mail-body').value
      }
    }).then(function () { toast('Saved'); afterMail(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'deal-delete') {
    if (!window.confirm('Delete ' + (target.dataset.name || 'this deal') + '?\n\n'
        + 'The deal goes, with its mail, notes and tasks. The company goes too '
        + 'when nothing else hangs on it, and the lead is marked as not a fit, '
        + 'so a search does not offer it again. This cannot be undone.')) return;
    api('/api/deals/' + target.dataset.id, { method: 'DELETE' })
      .then(function () {
        toast('Deleted');
        state.drawer = null;
        closeDrawer();
        load();
      }).catch(function (error) { toast(error.message); });
    return;
  }

  if (act === 'setup-open') {
    state.focusPanel = target.dataset.panel || '';
    go('settings');
    return;
  }

  if (act === 'mail-preview') {
    var previewSubject = document.getElementById('mail-subject');
    var previewBody = document.getElementById('mail-body');
    api('/api/mail/' + mailDeal() + '/render', { method: 'POST', body: {
      subject: previewSubject ? previewSubject.value : null,
      body: previewBody ? previewBody.value : null
    } }).then(function (out) {
      var me = (state.meta && state.meta.me) || {};
      var pop = document.createElement('div');
      pop.className = 'mail-preview-scrim';
      pop.innerHTML = '<div class="mail-preview" role="dialog" aria-label="Preview of the mail">'
        + '<div class="mp-bar"><span>Preview: how ' + esc(out.to || 'the prospect')
        + ' sees it</span><button class="btn sm" data-act="mail-preview-close">Close</button></div>'
        + '<div class="mp-head">'
        + '<div class="mp-subject">' + esc(out.subject || '(no subject)') + '</div>'
        + '<div class="mp-from"><span class="avatar" style="background:' + esc(me.color || '#4462f8')
        + '">' + esc(me.initials || '') + '</span><div><strong>' + esc(out.from_name) + '</strong> '
        + '<span class="mp-addr">&lt;' + esc(out.from_address) + '&gt;</span>'
        + '<div class="mp-addr">to ' + esc(out.to || '') + '</div></div></div></div>'
        + '<iframe class="mp-frame" title="The mail" sandbox="allow-same-origin allow-popups"></iframe>'
        + (out.from_connected ? '' : '<div class="mp-note">Your mailbox is not connected '
          + 'yet. Connect it and this mail leaves from there, exactly as shown.</div>')
        + (out.has_booking ? '' : '<div class="mp-note">No Book a discovery call button: '
          + 'add your booking page under Settings and it appears here.</div>')
        + '</div>';
      document.body.appendChild(pop);
      var frame = pop.querySelector('.mp-frame');
      frame.srcdoc = out.html;
      // As tall as the mail, so it reads like an inbox and not a box in a box.
      frame.addEventListener('load', function () {
        try {
          frame.style.height = (frame.contentDocument.body.scrollHeight + 8) + 'px';
        } catch (error) { /* a sandboxed frame may refuse; the default height stands */ }
      });
    }).catch(function (error) { toast(error.message); });
  }

  if (act === 'mail-preview-close') {
    var openPreview = document.querySelector('.mail-preview-scrim');
    if (openPreview) openPreview.remove();
  }

  if (act === 'mail-send') {
    var box = myMailbox();
    var subjectEl = document.getElementById('mail-subject');
    var bodyEl = document.getElementById('mail-body');
    var toEl = document.querySelector('.mail-head .co-sub');
    var toAddress = toEl ? toEl.textContent.trim() : '';
    if (!box.connected) {
      // The button is not there without a mailbox; this is for a screen that
      // was open while the mailbox was let go somewhere else.
      toast('Connect your mailbox first, under Settings');
      return;
    }
    // It cannot be taken back, so it asks once and names both ends.
    var onDesk = (state.drawer && state.drawer.data && state.drawer.data.mail) || {};
    var early = onDesk.due_on && onDesk.due_on > new Date().toISOString().slice(0, 10);
    if (!window.confirm((onDesk.step ? 'Send follow-up ' + onDesk.step + ' now?' : 'Send this mail now?')
        + '\n\nFrom: ' + box.email + '\nTo: ' + toAddress
        + (onDesk.step ? '\n\nIt goes as a reply under your first mail.' : '')
        + (early ? '\nIt is planned for ' + dayName(onDesk.due_on) + ', so this is earlier than planned.' : '')
        + '\n\nIt leaves straight away and cannot be recalled.')) return;
    target.disabled = true;
    target.textContent = 'Sending';
    api('/api/mail/' + mailDeal() + '/send', {
      method: 'POST',
      body: { subject: subjectEl ? subjectEl.value : '', body: bodyEl ? bodyEl.value : '' }
    }).then(function (row) {
      toast('Sent from ' + (row.sent_from || box.email));
      afterMail();
    }).catch(function (error) {
      toast(error.message);
      refreshMeta().then(function () { var id = mailDeal(); if (id) openDeal(id, true); });
    });
    return;
  }

  if (act === 'mail-connect') {
    // Off to Google and back. What was typed is kept first, and the deal is
    // remembered for this tab only, so the way back lands on this very mail.
    var connectDeal = mailDeal();
    var connectSubject = document.getElementById('mail-subject');
    var connectBody = document.getElementById('mail-body');
    var onFile = (state.drawer && state.drawer.data && state.drawer.data.mail) || {};
    var changes = {};
    if (connectSubject && connectSubject.value !== onFile.subject) changes.subject = connectSubject.value;
    if (connectBody && connectBody.value !== onFile.body) changes.body = connectBody.value;
    target.disabled = true;
    // Only what was changed is saved, so an untouched draft is not marked as
    // rewritten by hand just for going to Google.
    (Object.keys(changes).length
      ? api('/api/mail/' + connectDeal, { method: 'PATCH', body: changes })
      : Promise.resolve(null)
    ).catch(function () { return null; }).then(function () {
      try {
        window.sessionStorage.setItem('mailboxReturn',
          JSON.stringify({ deal: connectDeal, nav: state.nav }));
      } catch (error) { /* then it lands on Settings, which is fine too */ }
      window.location.href = '/api/mailbox/connect';
    });
    return;
  }

  if (act === 'booking-save' || act === 'booking-clear') {
    var bookingValue = act === 'booking-clear' ? ''
      : (document.getElementById('booking-url').value || '').trim();
    target.disabled = true;
    api('/api/me/booking', { method: 'PATCH', body: { booking_url: bookingValue } })
      .then(function () {
        toast(bookingValue ? 'Booking page saved' : 'Booking page removed');
        return refreshMeta();
      }).catch(function (error) { toast(error.message); target.disabled = false; });
    return;
  }

  if (act === 'mailbox-setup') {
    var gcId = document.getElementById('gc-id').value;
    var gcSecret = document.getElementById('gc-secret').value;
    target.disabled = true;
    target.textContent = 'Checking with Google';
    api('/api/mailbox/setup', {
      method: 'POST', body: { client_id: gcId, client_secret: gcSecret }
    }).then(function () {
      state.mailboxSetupOpen = false;
      toast('Switched on. Everybody can connect their mailbox now.');
      return refreshMeta();
    }).catch(function (error) {
      toast(error.message);
      target.disabled = false;
      target.textContent = 'Save and switch on';
    });
  }

  if (act === 'mailbox-setup-open') { state.mailboxSetupOpen = true; paint(); }
  if (act === 'mailbox-setup-close') { state.mailboxSetupOpen = false; paint(); }

  if (act === 'mailbox-setup-remove') {
    if (!window.confirm('Remove the Google client? Nobody can send from the '
        + 'platform any more, and every connected mailbox is let go.')) return;
    api('/api/mailbox/setup/remove', { method: 'POST', body: {} })
      .then(function () { toast('Removed'); return refreshMeta(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'copy-text') {
    var wanted = target.dataset.text || '';
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(wanted)
        .then(function () { toast('Copied'); })
        .catch(function () { toast('Could not copy, select the text instead'); });
    } else {
      toast('Could not copy, select the text instead');
    }
  }

  if (act === 'mailbox-disconnect') {
    if (!window.confirm('Disconnect your mailbox? You cannot send a mail from '
        + 'a deal until you connect it again.')) return;
    api('/api/mailbox/disconnect', { method: 'POST', body: {} })
      .then(function () { toast('Mailbox disconnected'); return refreshMeta(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'mail-skip') {
    api('/api/mail/' + mailDeal() + '/skip', { method: 'POST', body: { reason: null } })
      .then(function () { toast('Left alone'); afterMail(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'find-contact') {
    toast('Reading their site');
    api('/api/companies/' + target.dataset.company + '/find-contact',
        { method: 'POST' })
      .then(function (out) {
        var bits = [];
        if (out.added.length) {
          bits.push(num(out.added.length) + ' suggested: '
            + out.added.map(function (c) { return c.name; }).join(', '));
        }
        if (out.field_staff) bits.push(num(out.field_staff) + ' people, seats recounted');
        toast(bits.length ? bits.join(' \u00b7 ')
          : 'Nothing found' + (out.reason ? ': ' + out.reason : ''));
        if (bits.length) { openDeal(state.drawer.data.deal.id); load(); }
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'new-quote') {
    api('/api/deals/' + state.drawer.data.deal.id + '/quotes', { method: 'POST', body: {} })
      .then(function (quote) {
        toast('Quote ' + quote.number + ' frozen');
        openDeal(state.drawer.data.deal.id);
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'save-deal') {
    var seats = {};
    state.meta.seat_tiers.forEach(function (tier) {
      seats[tier.key + '_seats'] = parseInt(document.getElementById('m-' + tier.key).value, 10) || 0;
      var rateBox = document.getElementById('m-rate-' + tier.key);
      if (rateBox) seats[tier.key + '_rate'] = parseFloat(rateBox.value) || 0;
    });
    api('/api/deals', {
      method: 'POST',
      body: Object.assign({
        company_id: target.dataset.company ? parseInt(target.dataset.company, 10) : null,
        company_name: document.getElementById('m-company').value,
        segment: document.getElementById('m-segment').value,
        country: document.getElementById('m-country').value,
        city: document.getElementById('m-city').value,
        contract_months: parseInt(document.getElementById('m-months').value, 10) || 12,
        channel: document.getElementById('m-channel').value
      }, seats)
    }).then(function (deal) {
      closeModal();
      toast('Deal created, routed to ' + (deal.owner ? deal.owner.name : 'you'));
      load();
    }).catch(function (error) { toast(error.message); });
  }

  if (act === 'save-rate') {
    var tier = target.dataset.tier;
    var body = {};
    body[tier + '_rate'] = parseFloat(document.getElementById('d-rate-' + tier).value) || 0;
    api('/api/deals/' + target.dataset.id, { method: 'PATCH', body: body })
      .then(function () {
        toast('Rate saved');
        openDeal(parseInt(target.dataset.id, 10));
        load();
      }).catch(function (error) { toast(error.message); });
  }

  if (act === 'save-lost') {
    api('/api/deals/' + target.dataset.id, {
      method: 'PATCH',
      body: {
        stage: 'lost',
        lost_reason: document.getElementById('l-reason').value,
        lost_reason_note: document.getElementById('l-note').value || null
      }
    }).then(function () { closeModal(); toast('Marked lost'); load(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'complete-next' || act === 'complete-nothing') {
    var nothing = act === 'complete-nothing';
    api('/api/today/' + target.dataset.id + '/complete', {
      method: 'POST',
      body: {
        log_note: document.getElementById('c-note').value || null,
        next_step: nothing ? null : (document.getElementById('c-step').value || null),
        next_step_date: nothing ? null : (document.getElementById('c-date').value || null),
        nothing_planned: nothing
      }
    }).then(function () { closeModal(); toast('Done'); load(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'save-task') {
    api('/api/tasks', {
      method: 'POST',
      body: {
        title: document.getElementById('t-title').value,
        kind: document.getElementById('t-kind').value,
        priority: document.getElementById('t-priority').value,
        due_date: document.getElementById('t-due').value || null
      }
    }).then(function () { closeModal(); toast('Task added'); load(); })
      .catch(function (error) { toast(error.message); });
  }

  if (act === 'save-meeting') {
    api('/api/clients/' + target.dataset.id + '/meetings', {
      method: 'POST',
      body: {
        held_on: document.getElementById('mt-date').value || null,
        health: document.getElementById('mt-health').value,
        summary: document.getElementById('mt-summary').value || null,
        actions: document.getElementById('mt-actions').value || null
      }
    }).then(function () {
      closeModal();
      toast('Check-in logged, next one scheduled');
      openClient(target.dataset.id);
      load();
    }).catch(function (error) { toast(error.message); });
  }

  if (act === 'do-import') {
    var fileInput = document.getElementById('i-file');
    if (!fileInput.files.length) { toast('Pick a file first'); return; }
    var form = new FormData();
    form.append('file', fileInput.files[0]);
    fetch('/api/import/analyze', { method: 'POST', body: form })
      .then(function (res) { return res.json(); })
      .then(function (analysis) {
        if (analysis.detail) throw new Error(analysis.detail);
        return api('/api/import/commit', {
          method: 'POST',
          body: {
            rows: analysis.rows,
            mapping: analysis.mapping,
            default_segment: document.getElementById('i-segment').value
          }
        });
      })
      .then(function (result) {
        closeModal();
        toast(num(result.created) + ' imported, ' + num(result.skipped) + ' skipped');
        load();
      })
      .catch(function (error) { toast(error.message); });
  }
});

/* The text filter waits for a pause rather than firing on every keystroke: it
   reads four thousand leads server side, and a request per letter would have
   the list flickering behind the typing. */
var filterTimer = null;
document.addEventListener('input', function (event) {
  var key = event.target.dataset.filterInput;
  if (!key) return;
  state[key] = event.target.value;
  window.clearTimeout(filterTimer);
  filterTimer = window.setTimeout(function () {
    load().then(function () {
      var again = document.querySelector('[data-filter-input="' + key + '"]');
      if (again) { again.focus(); again.selectionStart = again.value.length; }
    });
  }, 350);
});

document.addEventListener('change', function (event) {
  var target = event.target;
  if (target.dataset.filter) {
    var key = target.dataset.filter;
    state[key] = target.value;
    load();
    return;
  }
  if (target.dataset.act === 'stage') {
    moveStage(state.drawer.data.deal.id, target.value);
    return;
  }
  if (target.dataset.act === 'health') {
    api('/api/clients/' + state.drawer.data.client.id, {
      method: 'PATCH', body: { health: target.value }
    }).then(function () {
      toast('Health updated');
      openClient(state.drawer.data.client.id);
      load();
    }).catch(function (error) { toast(error.message); });
  }
});

document.getElementById('scrim').addEventListener('click', closeDrawer);
document.getElementById('modal-wrap').addEventListener('click', function (event) {
  if (event.target.id === 'modal-wrap') closeModal();
});
document.addEventListener('keydown', function (event) {
  if (event.key === 'Escape') { closeDrawer(); closeModal(); }
});

var searchTimer;
document.getElementById('q').addEventListener('input', function (event) {
  clearTimeout(searchTimer);
  var value = event.target.value;
  searchTimer = setTimeout(function () {
    state.q = value;
    if (state.nav === 'today' || state.nav === 'reports') { state.nav = 'pipeline'; rememberNav(); }
    load();
  }, 280);
});

document.getElementById('btn-new').addEventListener('click', function () { newDealModal(); });
document.getElementById('btn-import').addEventListener('click', function () { importModal(); });
var exportButton = document.getElementById('btn-export');
if (exportButton) exportButton.addEventListener('click', function () {
  window.location.href = '/api/export/contacts.csv'
    + (state.segments.length ? '?segment=' + state.segments.join(',') : '');
});

/* ------------------------------------------------------------------ start */

api('/api/meta').then(function (meta) {
  takeMeta(meta);
  // A manager owns no deals of their own, so "my desk" would open empty for
  // them. They start on the whole floor instead.
  if (meta.me.role === 'manager') state.scope = 'team';
  // The screen that was open before the reload, if the address names one.
  state.nav = navFromAddress() || state.nav;
  // Back from Google after connecting a mailbox: say how it went, land on the
  // screen where it shows, and take the code out of the address so a reload
  // does not say it again.
  var back = /[?&]mailbox=([a-z_]+)/.exec(window.location.search);
  var returnTo = null;
  if (back) {
    state.nav = 'settings';
    try {
      returnTo = JSON.parse(window.sessionStorage.getItem('mailboxReturn') || 'null');
      window.sessionStorage.removeItem('mailboxReturn');
    } catch (error) { returnTo = null; }
    if (returnTo && returnTo.deal) {
      state.nav = NAV.some(function (n) { return n.key === returnTo.nav; })
        ? returnTo.nav : 'pipeline';
    }
    window.history.replaceState(null, '', window.location.pathname);
    setTimeout(function () { toast(MAILBOX_SAID[back[1]] || MAILBOX_SAID.failed); }, 400);
  }
  rememberNav();
  return load().then(function () {
    if (returnTo && returnTo.deal) {
      state.drawerTab = 'mail';
      openDeal(returnTo.deal, true);
    }
  });
}).catch(function (error) {
  if (error.message !== 'auth') {
    document.getElementById('body').innerHTML = '<div class="view"><div class="empty">'
      + esc(error.message) + '</div></div>';
  }
});


// ------------------------------------------------- the fit score, explained ---
// The number decides which leads a rep sees first, so the people looking at it
// are owed how it is made. These are the same points `leadfinder._score` adds
// up on the server; change one and change the other.
var FIT_INFO = '<h4>How the fit score is built</h4>'
  + '<p>A score out of 100, added up from what is known about a company before '
  + 'anybody has spoken to them. No person and no model judges a lead: the same '
  + 'facts always give the same score.</p>'
  + '<table>'
  + '<tr><td>Every lead starts at</td><td>10</td></tr>'
  + '<tr><td>Listed under this industry on the map or in the business register</td><td>+10</td></tr>'
  + '<tr><td>An industry word in the company name</td><td>+12</td></tr>'
  + '<tr><td>Has a website</td><td>+20</td></tr>'
  + '<tr><td>Has a mail address</td><td>+12</td></tr>'
  + '<tr><td>Has a phone number</td><td>+8</td></tr>'
  + '<tr><td>Has a street address</td><td>+8</td></tr>'
  + '<tr><td>Team size</td><td></td></tr>'
  + '<tr class="sub"><td>10 to 60 people</td><td>+30</td></tr>'
  + '<tr class="sub"><td>61 to 200</td><td>+24</td></tr>'
  + '<tr class="sub"><td>201 to 1,000</td><td>+20</td></tr>'
  + '<tr class="sub"><td>over 1,000</td><td>+16</td></tr>'
  + '<tr class="sub"><td>under 10</td><td>+12</td></tr>'
  + '<tr class="sub"><td>not known</td><td>+5</td></tr>'
  + '</table>'
  + '<p class="foot">Team size scores highest in the band where Sabertask\'s own '
  + 'best clients sit. The total stops at 100.</p>';

function closeInfo() {
  var open = document.querySelector('.info-pop');
  if (open) open.remove();
}

document.addEventListener('click', function (event) {
  if (event.target.classList && event.target.classList.contains('mail-preview-scrim')) {
    event.target.remove();
    return;
  }
  var dot = event.target.closest('.info-dot');
  var open = document.querySelector('.info-pop');
  if (!dot) {
    if (open && !event.target.closest('.info-pop')) closeInfo();
    return;
  }
  if (open) { closeInfo(); return; }
  var pop = document.createElement('div');
  pop.className = 'info-pop';
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', 'How the fit score is built');
  pop.innerHTML = FIT_INFO;
  document.body.appendChild(pop);
  // Fixed to the window and not to the table: the list clips whatever hangs
  // out of it, and a panel cut off at the table's edge explains nothing.
  var box = dot.getBoundingClientRect();
  var width = Math.min(330, window.innerWidth - 24);
  pop.style.width = width + 'px';
  pop.style.left = Math.min(Math.max(12, box.right - width),
                            window.innerWidth - width - 12) + 'px';
  // Below the title when it fits there, above it when the list sits low on
  // the page, and scrolling inside itself only when neither side has room.
  var tall = pop.offsetHeight;
  var below = window.innerHeight - box.bottom - 20;
  var above = box.top - 20;
  if (tall <= below || below >= above) {
    pop.style.top = (box.bottom + 8) + 'px';
    pop.style.maxHeight = Math.max(160, below) + 'px';
  } else {
    pop.style.maxHeight = Math.max(160, above) + 'px';
    pop.style.top = Math.max(12, box.top - 8 - Math.min(tall, above)) + 'px';
  }
});

document.addEventListener('keydown', function (event) {
  if (event.key === 'Escape') {
    closeInfo();
    var openPreview = document.querySelector('.mail-preview-scrim');
    if (openPreview) openPreview.remove();
  }
});
window.addEventListener('resize', closeInfo);
window.addEventListener('scroll', function (event) {
  // Scrolling inside the panel itself is reading it, not leaving it.
  if (event.target && event.target.classList
      && event.target.classList.contains('info-pop')) return;
  closeInfo();
}, true);
