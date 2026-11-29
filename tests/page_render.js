/* Run the page's OWN renderers and report what they produced.
 *
 *     node tests/page_render.js <scenario.json>
 *
 * The script under test is read out of web/index.html and evaluated as it ships, so
 * what these scenarios exercise is the renderer itself and not a second copy
 * of it that could be escaped correctly while the page is not.
 *
 * The DOM here is the smallest one that script will run against. It matters
 * that it does NOT parse markup: `innerHTML` keeps the exact string the page
 * assigned, which is the thing an escaping check has to look at, and
 * `textContent` keeps text as text. A real parser would hide the difference.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const HUB = path.join(__dirname, '..', 'web', 'index.html');
const html = fs.readFileSync(HUB, 'utf8');
const script = html.slice(html.indexOf('<script>') + '<script>'.length,
                          html.lastIndexOf('</script>'));

class El {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.childNodes = [];
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.listeners = {};
    this.parentElement = null;
    this._html = null;
    this._classes = new Set();
    const self = this;
    this.classList = {
      add: (...c) => c.forEach(x => self._classes.add(x)),
      remove: (...c) => c.forEach(x => self._classes.delete(x)),
      contains: c => self._classes.has(c),
      toggle: (c, on) => {
        const want = on === undefined ? !self._classes.has(c) : !!on;
        if (want) self._classes.add(c); else self._classes.delete(c);
        return want;
      },
    };
  }
  get className() { return [...this._classes].join(' '); }
  set className(v) {
    this._classes = new Set(String(v).split(/\s+/).filter(Boolean));
  }
  // The string the page assigned, kept verbatim. Nothing parses it.
  set innerHTML(v) { this._html = String(v); this.childNodes = []; }
  get innerHTML() { return this._html == null ? '' : this._html; }
  set textContent(v) {
    this._html = null;
    this.childNodes = String(v) === '' ? [] : [String(v)];
  }
  get textContent() {
    return this.childNodes
      .map(n => (typeof n === 'string' ? n : n.textContent)).join('');
  }
  append(...nodes) {
    this._html = null;
    for (const n of nodes) {
      if (n && n.tagName) n.parentElement = this;
      this.childNodes.push(n);
    }
  }
  appendChild(n) { this.append(n); return n; }
  remove() {
    const p = this.parentElement;
    if (p) p.childNodes = p.childNodes.filter(n => n !== this);
  }
  addEventListener(ev, fn) {
    (this.listeners[ev] = this.listeners[ev] || []).push(fn);
  }
  removeEventListener() {}
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k]; }
  // A canvas's drawing context, inert: a renderer is read here, not drawn.
  getContext() { return new Proxy({}, { get: () => () => 0, set: () => true }); }
  // An element lies nowhere here, as nothing here is laid out.
  getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  fire(ev) {
    for (const fn of this.listeners[ev] || []) fn({ type: ev, target: this });
    const inline = this['on' + ev];
    if (typeof inline === 'function') inline({ type: ev, target: this });
  }
}

const byId = new Map();
function pick(sel) {
  if (!byId.has(sel)) byId.set(sel, new El('div'));
  return byId.get(sel);
}

const scenario = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const routes = scenario.routes || {};
const calls = [];
// Every question the page asks a person before it acts, word for word.
const confirms = [];

/* feedbackStandIn() stands in for the address reports of an issue go to,
   and for any other address outside the page's own. It keeps every request
   it is sent and answers each as the scenario's `feedback_answers` tell it,
   in turn, and with status 200 and {"ok": true} once they run out. An
   answer is {status, body}, {status, text} for a body that is not JSON,
   "never" for none at all, or "unreachable" for an address that cannot be
   reached. */
const feedbackCalls = [];
function feedbackStandIn(url, init) {
  feedbackCalls.push({ url, init: init || {}, body: init && init.body !== undefined ? String(init.body) : null });
  const told = (scenario.feedback_answers || []).shift();
  const a = told === undefined ? { status: 200, body: { ok: true } } : told;
  if (a === 'never') return new Promise(() => {});
  if (a === 'unreachable') return Promise.reject(new TypeError('Failed to fetch'));
  const text = a.text !== undefined ? a.text : JSON.stringify(a.body);
  return Promise.resolve({ ok: a.status >= 200 && a.status < 300, status: a.status,
                           json: async () => JSON.parse(text), text: async () => text });
}

function fetchShim(url, init) {
  if (/^[a-z]+:/i.test(String(url))) return feedbackStandIn(String(url), init);
  calls.push({ url, body: init && init.body ? String(init.body) : null });
  // A GET about one device carries ?device=; its answer is the route's.
  const bare = url.split('?')[0];
  const has = k => Object.prototype.hasOwnProperty.call(routes, k);
  // An analysis answers by its name where the scenario gives `answers`,
  // and one it gives no answer for is refused.
  if (bare === '/api/analyze' && scenario.answers) {
    const answer = scenario.answers[JSON.parse(String(init.body)).analysis];
    if (answer === undefined) {
      return Promise.resolve({ ok: false, status: 400, json: async () => ({}), text: async () => 'not answered here' });
    }
    return Promise.resolve({ ok: true, json: async () => JSON.parse(JSON.stringify(answer)),
                             text: async () => JSON.stringify(answer) });
  }
  // A route the scenario names in `refused` answers 409 with its words.
  if (scenario.refused && Object.prototype.hasOwnProperty.call(scenario.refused, bare)) {
    const text = scenario.refused[bare];
    return Promise.resolve({ ok: false, status: 409, json: async () => ({}), text: async () => text });
  }
  const hit = has(url) ? routes[url] : has(bare) ? routes[bare] : (scenario.fallback === undefined ? [] : scenario.fallback);
  return Promise.resolve({
    ok: true,
    json: async () => JSON.parse(JSON.stringify(hit)),
    text: async () => JSON.stringify(hit),
  });
}

class WebSocketShim {
  constructor(url) { this.url = url; WebSocketShim.last = this; WebSocketShim.made += 1; }
  send() {}
  close() {}
}
WebSocketShim.made = 0;

const windowListeners = {}, documentListeners = {}, reloads = [];
const sandbox = {
  document: {
    createElement: t => new El(t),
    createTextNode: t => String(t),
    querySelector: sel => (sel.startsWith('#') || sel === 'header' || sel === 'footer' ? pick(sel) : null),
    // The root element's style holds the page's own variables.
    documentElement: Object.assign(new El('html'), { style: { setProperty(k, v) { this[k] = String(v); } } }),
    querySelectorAll: () => [],
    addEventListener: (ev, fn) => { (documentListeners[ev] = documentListeners[ev] || []).push(fn); },
    removeEventListener: (ev, fn) => { documentListeners[ev] = (documentListeners[ev] || []).filter(f => f !== fn); },
    body: new El('body'),
  },
  localStorage: {
    _d: {},
    getItem(k) { return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null; },
    setItem(k, v) { this._d[k] = String(v); },
  },
  // A load of the page again is counted, as the page asks for it.
  location: { host: '127.0.0.1:8080', origin: 'http://127.0.0.1:8080', reload() { reloads.push(true); } },
  fetch: fetchShim,
  WebSocket: WebSocketShim,
  // Timers are inert. A renderer is being read, not a page that lives.
  setInterval: () => 0,
  clearInterval: () => {},
  setTimeout: () => 0,
  clearTimeout: () => {},
  confirm: msg => { confirms.push(String(msg)); return true; },
  // The window's own events, kept so a scenario can fire them.
  addEventListener: (ev, fn) => { (windowListeners[ev] = windowListeners[ev] || []).push(fn); },
  removeEventListener: (ev, fn) => { windowListeners[ev] = (windowListeners[ev] || []).filter(f => f !== fn); },
  URL: { createObjectURL: () => 'blob:none', revokeObjectURL() {} },
  Blob: class { constructor(p) { this.parts = p; } },
  // The browser's own, for counting a name in the bytes the air counts,
  // for a report's id, and for a request given up on.
  TextEncoder,
  crypto: require('crypto').webcrypto,
  AbortController,
  // A file a person chose, read as the browser reads one, from the bytes a
  // scenario gives it.
  FileReader: class {
    readAsArrayBuffer(f) { this.result = new Uint8Array(f.bytes).buffer; setImmediate(() => this.onload()); }
    readAsText(f) { this.result = Buffer.from(f.bytes).toString('utf8'); setImmediate(() => this.onload()); }
  },
  console,
};

/* The screen's wake lock, for the scenario that holds the page to it: a
   browser that has one, recording each time it is taken and let go, and a
   window whose visibility and focus the scenario sets, or a browser with
   none. */
const wake = { log: [], visible: true, focused: true };
if (scenario.scenario === 'wake') {
  sandbox.document.visibilityState = 'visible';
  sandbox.document.hasFocus = () => wake.focused;
  sandbox.navigator = scenario.no_wake_lock ? {} : { wakeLock: { request: async kind => {
    wake.log.push('take ' + kind);
    return { release: async () => { wake.log.push('let go'); }, addEventListener() {} };
  } } };
}
/* For reporting an issue, the timers keep what they are given until the
   scenario lets time pass, and the browser says what the scenario says of
   itself. */
const timers = [];
if (['feedback', 'program_update'].includes(scenario.scenario)) {
  sandbox.setTimeout = (fn, ms) => { timers.push({ fn, ms, cleared: false, ran: false }); return timers.length; };
  sandbox.clearTimeout = id => { if (timers[id - 1]) timers[id - 1].cleared = true; };
  sandbox.navigator = { userAgent: scenario.user_agent || '', platform: scenario.platform || '',
                        ...(scenario.ua_platform ? { userAgentData: { platform: scenario.ua_platform } } : {}) };
}
/* For the program's own update, the tab's own storage, which keeps what a
   scenario says this tab kept before it was loaded. */
const tabStore = { _d: { ...(scenario.tab || {}) } };
if (scenario.scenario === 'program_update') {
  sandbox.sessionStorage = {
    getItem: k => (Object.prototype.hasOwnProperty.call(tabStore._d, k) ? tabStore._d[k] : null),
    setItem: (k, v) => { tabStore._d[k] = String(v); },
    removeItem: k => { delete tabStore._d[k]; },
  };
}
/* BCI settings, for the scenario about its tabs: the tabs and the blocks as
   the page's markup writes them, each with its tab, its classes, whether it
   starts hidden and, for a block, its heading, and the page's own queries
   for them, and for the level's classes, answered with them. A tab takes
   the focus as a browser gives it. */
const settings = { tabs: [], blocks: [] };
/* For the scenario about levels, every element of the section with an id
   as well, as its markup writes it, with the element with an id it lies
   in, so what shows is read as a browser shows it, and the level's classes
   are answered with every one of them that has one. */
const within = new Map();
if (scenario.scenario === 'settings_tabs' || scenario.scenario === 'levels') {
  const attrs = s => Object.fromEntries([...s.matchAll(/([\w-]+)(?:=("[^"]*"|[^\s>]+))?/g)]
    .map(([, k, v]) => [k, v === undefined ? '' : v.replace(/^"|"$/g, '')]));
  const made = a => {
    const el = new El(a.tag);
    el.dataset.tab = a['data-tab'];
    el.className = a.class || '';
    el.hidden = 'hidden' in a;
    if (a.id) byId.set('#' + a.id, el);
    return el;
  };
  const bar = html.slice(html.indexOf('<nav id=setBar'), html.indexOf('</nav>', html.indexOf('<nav id=setBar')));
  for (const [, a, text] of bar.matchAll(/<button ([^>]*)>([^<]*)<\/button>/g)) {
    const el = made({ tag: 'button', ...attrs(a) });
    el.textContent = text;
    el.focus = () => { sandbox.document.activeElement = el; };
    settings.tabs.push(el);
  }
  const box = html.slice(html.indexOf('<div id=settings>'), html.indexOf('<main id=main>'));
  for (const m of box.matchAll(/<div ((?:[^>]*\s)?class=(?:setcol|"setcol [^"]*")[^>]*)>\s*<h4>([^<]*)<\/h4>/g)) {
    const el = made({ tag: 'div', ...attrs(m[1]) });
    el.heading = m[2];
    settings.blocks.push(el);
  }
  const answers = { '#setTabs button': settings.tabs, '#settings .setcol': settings.blocks };
  sandbox.document.querySelectorAll = sel => answers[sel]
    || (/^\.tier-[a-z]+$/.test(sel) ? settings.blocks.filter(b => b.classList.contains(sel.slice(1))) : []);
  if (scenario.scenario === 'levels') {
    const stack = [], VOID = new Set(['input', 'br', 'img', 'hr', 'meta', 'link']);
    let nth = 0;
    for (const [, close, tag, rest] of box.replace(/<!--[\s\S]*?-->/g, '').matchAll(/<(\/?)([a-zA-Z][a-zA-Z0-9]*)([^>]*)>/g)) {
      if (close) { stack.pop(); continue; }
      const a = attrs(rest);
      // A block is the one the tabs' scenario made of it, with an id or none.
      const el = /(?:^|\s)class=(?:setcol(?:\s|$)|"setcol[\s"])/.test(rest) ? settings.blocks[nth++]
        : a.id ? byId.get('#' + a.id) || made({ tag, ...a }) : null;
      if (el) within.set(el, stack.filter(Boolean).pop() || null);
      if (!VOID.has(tag.toLowerCase())) stack.push(el);
    }
    const marked = [...within.keys()];
    sandbox.document.querySelectorAll = sel => answers[sel]
      || (/^\.tier-[a-z]+$/.test(sel) ? marked.filter(e => e.classList.contains(sel.slice(1))) : []);
  }
}
/* The main area, as wide as a window that has room for both side panels
   beside the live signal: the page measures it as its script starts. */
pick('#main').clientWidth = 1400;
vm.createContext(sandbox);
vm.runInContext('globalThis.window=globalThis;', sandbox);
vm.runInContext(script, sandbox, { filename: 'index.html' });

const tick = () => new Promise(r => setImmediate(r));

/* A pop-up card opened as a person opens it, by its press: the device list
   by Connect's, and Report an issue or request a feature by the footer's
   link. A card is closed by its own Close, and the report by Cancel. */
const tagged = n => (n && n.childNodes ? n.childNodes.filter(c => c && c.tagName) : []);
const all = n => tagged(n).flatMap(c => [c, ...all(c)]);
const named = (root, name) => all(root).find(c => c.dataset.fb === name) || null;
async function openCard(id) {
  if (id === 'picker') return sandbox.openPicker();
  if (id === 'feedback') return pick('#fbLink').onclick({ preventDefault() {} });
}
async function closeCard(id) {
  if (id === 'feedback') return named(pick('#fbBody'), 'cancel').fire('click');
  return pick({ picker: '#pickClose' }[id]).onclick();
}

function describe(el) {
  return {
    tag: el.tagName,
    text: el.textContent,
    html: el.innerHTML,
    className: el.className,
    attributes: el.attributes,
    inline_handlers: Object.keys(el).filter(k => /^on[a-z]+$/.test(k)
                                            && typeof el[k] === 'function'),
    listeners: Object.keys(el.listeners),
  };
}

async function main() {
  // Let the page's own start-up finish: it fetches its experiments, formats
  // and analyses before anything is rendered.
  for (let i = 0; i < 8; i++) await tick();

  const out = {};
  const what = scenario.scenario;

  if (what === 'captures') {
    await sandbox.loadCaps();
    for (let i = 0; i < 4; i++) await tick();
    out.caps = describe(pick('#caps'));
  } else if (what === 'error_message') {
    sandbox.log(scenario.text, 'err');
    const t = sandbox.toast('Run failed', scenario.text, 'err');
    out.log = describe(pick('#log'));
    out.log_children = pick('#log').childNodes
      .map(n => (typeof n === 'string' ? { tag: '#text', text: n } : describe(n)));
    out.toast = describe(t);
    out.toast_children = t.childNodes
      .map(n => (typeof n === 'string' ? { tag: '#text', text: n } : describe(n)));
  } else if (what === 'markers') {
    // A run's markers reach the run's own panel, and each button marks that run.
    WebSocketShim.last.onmessage(
      { data: JSON.stringify({ type: 'markers', run: scenario.run, devices: ['d1'], names: scenario.names }) });
    const box = vm.runInContext('RUNS', sandbox).get(scenario.run).marks;
    out.markers = describe(box);
    out.buttons = box.childNodes.map(b => describe(b));
    out.clicked = [];
    for (const b of box.childNodes) {
      const before = calls.length;
      b.fire('click');
      out.clicked.push(calls.slice(before));
    }
  } else if (what === 'params') {
    pick('#exp').value = scenario.experiment;
    sandbox.applyTier(scenario.tier || 'advanced');
    for (let i = 0; i < 4; i++) await tick();
    out.params = describe(pick('#params'));
    out.marker_edit = describe(pick('#markerEdit'));
  } else if (what === 'picker') {
    // A page opened with nothing connected: it lists what is on the air.
    sandbox.onStatus(scenario.status);
    for (let i = 0; i < 4; i++) await tick();
    out.picker_open = pick('#picker').classList.contains('show');
    out.link = describe(pick('#linkBtn'));
    out.list = describe(pick('#pickList'));
    out.state = describe(pick('#pickState'));
    // A person clicks the second device listed.
    const before = calls.length;
    await pick('#pickList').onclick({ target: { closest: () => ({ dataset: { a: scenario.click } }) } });
    out.clicked = calls.slice(before);
  } else if (what === 'device_status') {
    // A status as the server sends it, at the level the scenario names, then
    // the model panel it loads.
    if (scenario.tier) { sandbox.applyTier(scenario.tier); for (let i = 0; i < 4; i++) await tick(); }
    sandbox.onStatus(scenario.status);
    for (let i = 0; i < 6; i++) await tick();
    out.name_col_hidden = !!pick('#nameCol').hidden;
    out.name_in = pick('#nameIn').value;
    out.adj_in = pick('#adjIn').value;
    out.preview = describe(pick('#namePreview'));
    out.source = describe(pick('#srcNote'));
    out.devinfo = describe(pick('#devinfo'));
    out.model = describe(pick('#modelBody'));
    out.predict = describe(pick('#predict'));
    out.place_hidden = !!pick('#placeBox').hidden;
    out.devices_note = pick('#devicesNote').textContent;
    out.traces = pick('#traces').childNodes.map(t => ({ head: t.childNodes[0].textContent, canvases: t.childNodes.filter(n => n.tagName === 'CANVAS').length }));
    out.run_disabled = !!pick('#run').disabled;
    if (scenario.typed) {
      // What a person types, one pair at a time, as the page sees it.
      out.typed = [];
      for (const [name, adjective] of scenario.typed) {
        pick('#nameIn').value = name;
        pick('#adjIn').value = adjective;
        pick('#nameIn').fire('input');
        const before = calls.length;
        const disabled = !!pick('#nameApply').disabled;
        if (!disabled) await pick('#nameApply').onclick();
        out.typed.push({ preview: describe(pick('#namePreview')), disabled,
                         fetches: calls.slice(before) });
      }
    }
  } else if (what === 'placement') {
    // A device whose wiring the library knows: the picker, then two runs.
    sandbox.onStatus(scenario.status);
    for (let i = 0; i < 8; i++) await tick();
    out.box_hidden = !!pick('#placeBox').hidden;
    out.options = describe(pick('#placeSel'));
    out.wait_before = pick('#placeWait').textContent;
    out.run_disabled_before = !!pick('#run').disabled;
    // The field for a place in a person's words, hidden or not as the page sets it.
    out.other_hidden_before = !!pick('#placeOtherBox').hidden;
    pick('#exp').value = scenario.experiment;
    pick('#placeSel').value = 'CPz';
    await pick('#placeSel').onchange();
    for (let i = 0; i < 4; i++) await tick();
    out.under = describe(pick('#placeUnder'));
    out.run_disabled_chosen = !!pick('#run').disabled;
    out.other_hidden_named = !!pick('#placeOtherBox').hidden;
    let before = calls.length;
    await pick('#run').onclick();
    out.run_cpz = calls.slice(before).filter(c => c.url === '/api/run');
    pick('#placeSel').value = 'other';
    await pick('#placeSel').onchange();
    for (let i = 0; i < 4; i++) await tick();
    out.run_disabled_other = !!pick('#run').disabled;
    out.wait_other = pick('#placeWait').textContent;
    out.other_hidden_other = !!pick('#placeOtherBox').hidden;
    pick('#placeOther').value = 'the left forearm';
    pick('#placeOther').fire('input');
    pick('#placeNotes').value = 'held with a strap';
    pick('#placeNotes').fire('input');
    out.run_disabled_described = !!pick('#run').disabled;
    before = calls.length;
    await pick('#run').onclick();
    out.run_other = calls.slice(before).filter(c => c.url === '/api/run');
    out.kept = sandbox.localStorage._d;
  } else if (what === 'units') {
    // The page as either link drives it: the statuses the scenario gives,
    // each listing every device in `linked`, the device added last shown.
    // The link here answers routes from the scenario and records which
    // device a press asked to connect, and the runs' messages reach their
    // own panels.
    sandbox.CHOSEN = [];
    vm.runInContext(`LINK={kind:'${scenario.link || 'browser'}',fetch:(u,i)=>fetch(u,i),listen(){},choose(u){CHOSEN.push(u===undefined?null:u);return Promise.resolve()}};`, sandbox);
    for (const [k, v] of Object.entries(scenario.kept || {})) sandbox.localStorage.setItem(k, v);
    for (const m of scenario.statuses) sandbox.onMessage(m);
    for (let i = 0; i < 8; i++) await tick();
    const tabs = pick('#devTabs');
    out.tabs_hidden = tabs.classList.contains('hidden');
    // Each device in the list: its words, its class, its parts in order, the
    // light, the battery and the name, and its battery, or null for none.
    const battery = el => !el || el.hidden ? null : { text: el.textContent, role: el.getAttribute('role'),
      label: el.getAttribute('aria-label'), charge: el.childNodes[0].childNodes[0].style.width,
      cell_hidden: el.childNodes[0].getAttribute('aria-hidden') === 'true' };
    const listed = () => tabs.childNodes.map(b => ({ text: b.textContent, className: b.className,
      parts: (b.childNodes || []).map(c => (c.className || 'name').split(' ')[0]),
      battery: battery((b.childNodes || []).find(c => c.className === 'batt')) }));
    out.tabs = listed();
    out.add_hidden = pick('#addDev').classList.contains('hidden');
    out.led = pick('#ledtxt').textContent;
    // The battery beside the light, for one device.
    out.led_battery = battery(pick('#ledbatt'));
    out.traces = pick('#traces').childNodes.map(t => ({ head: t.childNodes[0].textContent, canvases: t.childNodes.filter(n => n.tagName === 'CANVAS').length }));
    // The line each trace block shows above its canvases, or null where it is hidden.
    out.trace_lines = pick('#traces').childNodes.map(t => {
      const w = t.childNodes.find(n => n.classList && n.classList.contains('warn'));
      return w && !w.classList.contains('hidden') ? w.textContent : null;
    });
    out.load_note = pick('#loadNote').textContent;
    out.load_note_hidden = pick('#loadNote').classList.contains('hidden');
    const rows = () => pick('#recFrom').childNodes.filter(n => n.tagName === 'LABEL')
      .map(l => ({ text: l.textContent, checked: !!l.childNodes[0].checked, disabled: !!l.childNodes[0].disabled,
        wearer: l.childNodes[2].value || '', placeholder: l.childNodes[2].placeholder }));
    out.record_from = rows();
    out.run_disabled_one = !!pick('#run').disabled;
    const RUNS = vm.runInContext('RUNS', sandbox);
    const panels = () => [...RUNS.values()].map(r => ({ id: r.id, title: r.title.textContent, cue: r.cue.textContent,
      bar: r.fill.style.width || '', markers: r.marks.childNodes.filter(n => n.tagName === 'BUTTON').map(b => b.textContent) }));
    out.panels_from_status = panels();
    const boxes = pick('#recFrom').childNodes.filter(n => n.tagName === 'LABEL');
    if (boxes.length) {
      // Record from both: the first device has no position yet.
      boxes[0].childNodes[0].checked = true;
      boxes[0].childNodes[0].fire('change');
      out.wait_both = pick('#placeWait').textContent;
      out.run_disabled_both = !!pick('#run').disabled;
      sandbox.localStorage.setItem(scenario.first_key, JSON.stringify({ position: 'O1', other: '', notes: '', over: null }));
      sandbox.updateRunGate();
      out.run_disabled_placed = !!pick('#run').disabled;
      // Who wears each, typed beside it.
      for (const [i, who] of (scenario.wearers || []).entries()) { boxes[i].childNodes[2].value = who; boxes[i].childNodes[2].fire('input'); }
    }
    pick('#exp').value = scenario.experiment;
    let before = calls.length;
    await pick('#run').onclick();
    out.run = calls.slice(before).filter(c => c.url.startsWith('/api/run'));
    // What the runs say, step by step: each message reaches its own panel,
    // and a press in a panel is Stop, or one of its markers.
    out.steps = [];
    for (const step of scenario.steps || []) {
      for (const m of step.send || []) sandbox.onMessage(m);
      for (let i = 0; i < 4; i++) await tick();
      const s = { panels: panels(), cue: pick('#cue').textContent, cue_hidden: pick('#cue').classList.contains('hidden'),
        run_disabled: !!pick('#run').disabled, wait: pick('#placeWait').textContent, record_from: rows(), led: pick('#ledtxt').textContent,
        tabs: listed(), led_battery: battery(pick('#ledbatt')) };
      if (step.press) {
        const r = RUNS.get(step.press.run);
        before = calls.length;
        if (step.press.marker !== undefined) r.marks.childNodes.filter(n => n.tagName === 'BUTTON')[step.press.marker].fire('click');
        else r.box.childNodes[0].childNodes[1].fire('click');
        for (let i = 0; i < 4; i++) await tick();
        s.pressed = calls.slice(before);
      }
      out.steps.push(s);
    }
    // Show the first device, then connect another.
    if (pick('#devTabs').childNodes.length) {
      pick('#devTabs').childNodes[0].fire('click');
      for (let i = 0; i < 4; i++) await tick();
      out.devinfo_first = describe(pick('#devinfo'));
    }
    pick('#addDev').onclick();
    out.chosen = sandbox.CHOSEN;
    out.picker_open = pick('#picker').classList.contains('show');
    out.fetches_about = calls.filter(c => c.url.startsWith('/api/model')).map(c => c.url);
  } else if (what === 'own_file') {
    // A file of the person's own: offered only when the page reaches the
    // devices itself, loaded through the link, which answers the lists
    // afresh after, and a status then marks what it registered as theirs.
    // A load that fails is said beside the picker.
    sandbox.LOADED_FILES = [];
    sandbox.afterLoad = () => Object.assign(routes, scenario.after_load || {});
    vm.runInContext(`LINK={kind:'${scenario.link || 'browser'}',fetch:(u,i)=>fetch(u,i),listen(){},choose(){return Promise.resolve()},`
      + `load(f){LOADED_FILES.push(f.name);afterLoad();return ${scenario.load_fails ? `Promise.reject(new Error(${JSON.stringify(scenario.load_fails)}))` : 'Promise.resolve()'}}};`, sandbox);
    sandbox.syncLinkKind();
    out.box_hidden = pick('#ownBox').classList.contains('hidden');
    out.docs_site_hidden = pick('#docsSite').classList.contains('hidden');
    pick('#ownFile').files = [{ name: scenario.file || 'mine.js' }];
    const before = calls.length;
    await pick('#ownFile').onchange();
    for (let i = 0; i < 6; i++) await tick();
    out.loaded = sandbox.LOADED_FILES;
    out.fetched = calls.slice(before).map(c => c.url);
    out.error = pick('#ownErr').textContent;
    out.exp_options = pick('#exp').innerHTML;
    out.ana_options = pick('#ana').innerHTML;
    if (scenario.status) {
      sandbox.onStatus(scenario.status);
      for (let i = 0; i < 4; i++) await tick();
      out.lines = pick('#loadedBox').childNodes.map(n => ({ text: n.textContent, className: n.className }));
      out.exp_options_marked = pick('#exp').innerHTML;
      out.ana_options_marked = pick('#ana').innerHTML;
    }
  } else if (what === 'analysis') {
    // Several recordings selected: what the list offers, and every result shown.
    vm.runInContext('sel=' + JSON.stringify(scenario.selected), sandbox);
    sandbox.setSel();
    pick('#ana').value = scenario.analysis;
    if (scenario.form) {
      // The analysis's form as a browser builds it from what the page
      // rendered: each select's value the value of its selected option, or
      // of the one whose text the scenario picks, and each box what is typed.
      sandbox.renderAnaParams();
      const plain = t => t.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[e]);
      const made = pick('#afilters').innerHTML + pick('#aparams').innerHTML, fields = [];
      for (const [, name, inner] of made.matchAll(/<select data-a="([^"]*)">(.*?)<\/select>/gs)) {
        const options = [...inner.matchAll(/<option([^>]*)>([^<]*)<\/option>/g)].map(([, attrs, text]) => ({
          value: (/value="([^"]*)"/.exec(attrs) || [null, plain(text).trim()])[1], selected: /\bselected\b/.test(attrs), text: plain(text) }));
        const want = scenario.form[plain(name)];
        const chosen = want === undefined ? (options.filter(o => o.selected).pop() || options[0]) : options.find(o => o.text === want);
        if (!chosen) throw new Error(`the form offers no ${JSON.stringify(want)} for ${name}`);
        fields.push({ tagName: 'SELECT', dataset: { a: plain(name) }, value: chosen.value });
      }
      for (const [, name, value] of made.matchAll(/<input data-a="([^"]*)" value="([^"]*)">/g))
        fields.push({ tagName: 'INPUT', dataset: { a: plain(name) }, value: scenario.form[plain(name)] ?? plain(value) });
      out.form = fields.map(f => ({ tag: f.tagName, name: f.dataset.a, value: f.value }));
      sandbox.document.querySelectorAll = s => (s === '[data-a]' ? fields : []);
    }
    await sandbox.runAnalysis();
    for (let i = 0; i < 6; i++) await tick();
    out.options = pick('#ana').innerHTML;
    out.result = describe(pick('#result'));
    out.error = pick('#anaerr').textContent;
    out.asked = calls.filter(c => c.url === '/api/analyze').map(c => JSON.parse(c.body));
  } else if (what === 'trace_readout') {
    // What each trace writes on itself, from the data messages given: the
    // page's own draw, on canvases that keep what is written on them.
    for (const m of scenario.messages) sandbox.onMessage(m);
    pick('#scale').value = 'auto';
    const V = sandbox.viewOf(scenario.device);
    out.readouts = [];
    for (let ch = 0; ch < scenario.channels; ch++) {
      const texts = [], cv = new El('canvas');
      cv.clientWidth = 400; cv.height = 185;
      cv.getContext = () => new Proxy({}, { get: (_, k) => (k === 'fillText' ? t => { texts.push(String(t)); } : () => 0), set: () => true });
      sandbox.draw(cv, V, ch, 'ch' + (ch + 1));
      out.readouts.push(texts);
    }
  } else if (what === 'export_summary') {
    // The line the page shows after an export, for each summary given as
    // an export answers it.
    out.lines = scenario.summaries.map(x => sandbox.exportSummary(x));
  } else if (what === 'loaded') {
    // What the program loaded, and what failed, as the status says it.
    sandbox.onStatus(scenario.status);
    for (let i = 0; i < 4; i++) await tick();
    out.box_hidden = pick('#loadedBox').classList.contains('hidden');
    out.lines = pick('#loadedBox').childNodes.map(n => ({ text: n.textContent, className: n.className }));
    out.exp_options = pick('#exp').innerHTML;
    out.ana_options = pick('#ana').innerHTML;
  } else if (what === 'training') {
    // Head training chosen on a device describing fewer than every window,
    // at the level the scenario names, then the run's results as the server
    // sends them, and an upload.
    if (scenario.tier) { sandbox.applyTier(scenario.tier); for (let i = 0; i < 4; i++) await tick(); }
    pick('#exp').value = 'head_training';
    sandbox.onStatus(scenario.status);
    for (let i = 0; i < 6; i++) await tick();
    sandbox.renderParams();
    out.interval_hidden = !!pick('#intervalBox').hidden;
    out.interval_why = pick('#intervalWhy').textContent;
    out.tools_hidden = !!pick('#headTools').hidden;
    out.model = describe(pick('#modelBody'));
    let before = calls.length;
    await pick('#intervalBtn').onclick();
    out.interval_fetches = calls.slice(before);
    sandbox.onStatus(scenario.status_after);
    out.interval_hidden_after = !!pick('#intervalBox').hidden;
    out.shown = [];
    for (const m of scenario.messages) {
      WebSocketShim.last.onmessage({ data: JSON.stringify(m) });
      for (let i = 0; i < 6; i++) await tick();
      out.shown.push({ hidden: !!pick('#headBox').hidden, title: pick('#headTitle').textContent,
        score: pick('#headScore').textContent, put_hidden: !!pick('#headPut').hidden,
        slots: pick('#headSlot').innerHTML, data_hidden: !!pick('#headData').hidden });
    }
    pick('#headSlot').value = '2';
    pick('#headSelect').checked = true;
    before = calls.length;
    await pick('#headUpload').onclick();
    out.upload = calls.slice(before);
    out.after = pick('#headOut').textContent;
    out.model_after = describe(pick('#modelBody'));
  } else if (what === 'operations') {
    // Every operation a device declares, as the device panel, the update,
    // the Advanced lens and the model panel render it from the statuses
    // given, and what each press sends and asks first, naming the device.
    sandbox.applyTier(scenario.tier || 'basic');
    for (let i = 0; i < 4; i++) await tick();
    for (const m of scenario.statuses) sandbox.onMessage(m);
    for (let i = 0; i < 10; i++) await tick();
    out.devinfo = describe(pick('#devinfo'));
    out.reads = describe(pick('#devReads'));
    out.acts_hidden = !!pick('#devActs').hidden;
    out.bonds_note_hidden = !!pick('#bondsNote').hidden;
    out.bonds_note = pick('#bondsNote').textContent;
    out.devcfg = describe(pick('#devcfg'));
    out.contact = { col_hidden: !!pick('#contactCol').hidden, btn_hidden: !!pick('#contactBtn').hidden,
      out_hidden: !!pick('#contactOut').hidden, why_hidden: !!pick('#contactWhy').hidden,
      why: pick('#contactWhy').textContent };
    out.update = { col_hidden: !!pick('#updateCol').hidden, now: pick('#updateNow').textContent,
      model: pick('#updateModel').textContent, model_hidden: !!pick('#updateModel').hidden,
      source: describe(pick('#updateSource')), check_hidden: !!pick('#updCheck').hidden,
      check_disabled: !!pick('#updCheck').disabled, check_text: pick('#updCheck').textContent,
      app_hidden: !!pick('#updApp').hidden, app_disabled: !!pick('#updApp').disabled, app_text: pick('#updApp').textContent,
      weights_hidden: !!pick('#updWeights').hidden, weights_disabled: !!pick('#updWeights').disabled,
      weights_text: pick('#updWeights').textContent,
      out: pick('#updateOut').textContent, bar: pick('#updBar').style.width || '',
      head: pick('#updateHead').hidden ? '' : pick('#updateHead').textContent,
      app_note: pick('#updAppNote').hidden ? '' : pick('#updAppNote').textContent,
      model_note: pick('#updModelNote').hidden ? '' : pick('#updModelNote').textContent };
    out.diag = { col_hidden: !!pick('#diagCol').hidden, reg_hidden: !!pick('#regBox').hidden,
      bias_hidden: !!pick('#biasBox').hidden, catalog_hidden: !!pick('#catalogBox').hidden };
    out.pin = { hidden: !!pick('#pinBox').hidden, now: pick('#pinNow').innerHTML, options: pick('#pinSel').innerHTML,
      chain_hidden: !!pick('#pinChain').hidden };
    out.model_col_hidden = !!pick('#modelCol').hidden;
    out.model = describe(pick('#modelBody'));
    // The heads from the update site, beside a head file of your own: the
    // line over them, and each by its name, what it gives, and whether its
    // button is held.
    const siteHeads = () => ({ hidden: !!pick('#siteHeads').hidden, tools_hidden: !!pick('#headTools').hidden,
      from: pick('#siteHeadsFrom').textContent,
      rows: pick('#siteHeadList').childNodes.map(r => [r.childNodes[0].textContent, r.childNodes[1].textContent, !!r.childNodes[0].disabled]) });
    out.site_heads = siteHeads();
    const headBox = () => ({ hidden: !!pick('#headBox').hidden, title: pick('#headTitle').textContent,
      score: pick('#headScore').textContent, put_hidden: !!pick('#headPut').hidden, slots: pick('#headSlot').innerHTML,
      in_tools: pick('#headTools').childNodes.includes(pick('#headBox')), out: pick('#headOut').textContent,
      tool_err: pick('#toolErr').textContent });
    out.source_note = describe(pick('#srcNote'));
    out.tabs = pick('#devTabs').childNodes.map(b => ({ text: b.textContent, title: b.title, led: b.childNodes[0].className }));
    out.traces = pick('#traces').childNodes.map(t => t.childNodes[0].textContent);
    out.led = { text: pick('#ledtxt').textContent, className: pick('#led').className };
    out.presses = {};
    const press = async (name, fn) => {
      const before = calls.length, asked = confirms.length;
      await fn();
      for (let i = 0; i < 6; i++) await tick();
      out.presses[name] = { fetches: calls.slice(before), confirms: confirms.slice(asked) };
    };
    for (const p of scenario.press || []) {
      if (p === 'bonds') { await press(p, () => pick('#bondsBtn').onclick()); out.dev_err = pick('#devErr').textContent; }
      else if (p === 'again') { await press(p, () => pick('#readAgain').onclick()); out.reads_again = describe(pick('#devReads')); }
      else if (p === 'bias') { await press(p, () => pick('#biasBtn').onclick()); out.bias = describe(pick('#biasOut')); out.bias_err = pick('#biasErr').textContent; }
      else if (p === 'catalog') { await press(p, () => pick('#catalogBtn').onclick()); out.catalog = describe(pick('#catalogOut')); }
      else if (p === 'registers') { await press(p, () => pick('#regBtn').onclick()); out.registers = describe(pick('#regOut')); }
      else if (p === 'app') { await press(p, () => pick('#updApp').onclick()); out.update_err = pick('#updateErr').textContent; }
      else if (p === 'weights') await press(p, () => pick('#updWeights').onclick());
      else if (p === 'check') await press(p, () => pick('#updCheck').onclick());
      else if (p.startsWith('site:')) {
        // A head from the update site chosen by its name, then the box it
        // goes in, as a head file of your own goes in.
        const row = pick('#siteHeadList').childNodes.find(r => r.childNodes[0].textContent === p.slice(5));
        await press(p, () => row.childNodes[0].onclick());
        out.head_box = headBox();
      } else if (p.startsWith('file:')) {
        // A head file of your own, of the bytes given as hex, chosen.
        const bytes = Buffer.from(p.slice(5), 'hex');
        pick('#headFile').files = [{ name: 'mine.imh', bytes }];
        await press(p, () => pick('#headFile').onchange());
        out.head_box = headBox();
      } else if (p.startsWith('upload:')) {
        // Put it in the slot given, selected, with Upload.
        pick('#headSlot').value = p.slice(7);
        pick('#headSelect').checked = true;
        await press(p, () => pick('#headUpload').onclick());
        out.head_box = headBox();
      }
      else if (p.startsWith('apply:')) {
        // The settings' boxes as a browser builds them from what the page
        // drew: each a select with the options its markup gives, the one
        // marked selected its default, and its value that option's, or
        // where none is marked the first it may show, until a person picks
        // another, by its value, as the JSON after `apply:` names them.
        // Then Apply, and what it sent and said.
        const plain = t => t.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[e]);
        const picks = JSON.parse(p.slice(6)), boxes = [];
        for (const [, name, inner] of pick('#devcfg').innerHTML.matchAll(/<select data-k="([^"]*)">(.*?)<\/select>/gs)) {
          const options = [...inner.matchAll(/<option([^>]*)>([^<]*)<\/option>/g)].map(([, attrs]) => {
            const rest = attrs.replace(/value="[^"]*"/, '');
            return { value: plain((/value="([^"]*)"/.exec(attrs) || [null, ''])[1]),
              defaultSelected: /\bselected\b/.test(rest), disabled: /\bdisabled\b/.test(rest) };
          });
          const drawn = options.find(o => o.defaultSelected) || options.find(o => !o.disabled) || { value: '' };
          const want = picks[plain(name)];
          if (want !== undefined && !options.some(o => o.value === String(want))) throw new Error(`the box for ${name} offers no ${JSON.stringify(want)}`);
          boxes.push({ tagName: 'SELECT', dataset: { k: plain(name) }, options, value: want === undefined ? drawn.value : String(want) });
        }
        const logged = pick('#log').childNodes.length, noticed = pick('#notices').childNodes.length;
        sandbox.document.querySelectorAll = s => (s === '#devcfg select[data-k]' ? boxes : []);
        await press(p, () => pick('#cfgApply').onclick());
        sandbox.document.querySelectorAll = () => [];
        out.apply = { boxes: boxes.map(b => [b.dataset.k, b.value]),
          sent: out.presses[p].fetches.filter(c => c.url === '/api/config').map(c => JSON.parse(c.body)),
          error: pick('#cfgErr').textContent,
          logged: pick('#log').childNodes.slice(logged).filter(n => typeof n !== 'string').map(n => n.textContent),
          notices: pick('#notices').childNodes.slice(noticed).map(n => n.textContent) };
      }
      else if (p === 'natural') { pick('#pinSel').value = 'natural'; await press(p, () => pick('#pinSel').onchange()); out.pin_after = pick('#pinNow').innerHTML; }
      else if (p === 'own') {
        pick('#pinSel').value = 'own_chain';
        await press('own_open', () => pick('#pinSel').onchange());
        out.pin_chain_open = !pick('#pinChain').hidden;
        pick('#pinHp').value = '1'; pick('#pinLp').value = '40'; pick('#pinNotch').value = '48-52';
        await press(p, () => pick('#pinApply').onclick());
      } else throw new Error('unknown press: ' + p);
    }
  } else if (what === 'update_hold') {
    // A device taking an update, or one whose update has ended, as either
    // link says it: which of the controls that would ask something of it
    // are disabled, what Disconnect asks, and whether the page alone asks
    // before it is left.
    vm.runInContext("LINK={kind:'browser',fetch:(u,i)=>fetch(u,i),listen(){},choose(){return Promise.resolve()}};", sandbox);
    for (const m of scenario.statuses) sandbox.onMessage(m);
    for (let i = 0; i < 6; i++) await tick();
    out.disabled = {};
    for (const id of vm.runInContext('HELD_IDS', sandbox)) out.disabled[id] = !!pick(id).disabled;
    out.disabled['#run'] = !!pick('#run').disabled;
    // Each head from the update site, by its name, and whether its button is held.
    out.site_heads = pick('#siteHeadList').childNodes.map(r => [r.childNodes[0].textContent, !!r.childNodes[0].disabled]);
    const asked = confirms.length;
    await pick('#linkBtn').onclick();
    out.confirms = confirms.slice(asked);
    let prevented = false;
    for (const fn of windowListeners.beforeunload || []) fn({ preventDefault() { prevented = true; }, returnValue: undefined });
    out.leave_asked = prevented;
  } else if (what === 'wake') {
    // Visible and focused at the start, then each change a window goes
    // through, each followed by the events a browser fires for it.
    const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };
    await settle();
    out.steps = [['start', [...wake.log]]];
    const fire = async (name, list) => { for (const fn of list[name] || []) fn({ type: name }); await settle(); };
    for (const [step, set, event, list] of [
      ['blur', () => { wake.focused = false; }, 'blur', windowListeners],
      ['focus', () => { wake.focused = true; }, 'focus', windowListeners],
      ['hidden', () => { sandbox.document.visibilityState = 'hidden'; }, 'visibilitychange', documentListeners],
      ['visible', () => { sandbox.document.visibilityState = 'visible'; }, 'visibilitychange', documentListeners]]) {
      const before = wake.log.length;
      set();
      await fire(event, list);
      out.steps.push([step, wake.log.slice(before)]);
    }
  } else if (what === 'settings_tabs') {
    // BCI settings as a person meets them: the level, then the statuses,
    // then each step, a press on a tab, the focus, a key, a level or a
    // status, and after each what the row and the section show. A press is
    // read back with no wait, as the DOM holds it the moment it is made, and
    // a level both at once and once the status it asks for has come.
    const tab = name => settings.tabs.find(t => t.textContent === name);
    const shows = b => !b.hidden && !b.classList.contains('hidden');
    const seen = () => ({
      tabs: settings.tabs.filter(t => !t.hidden).map(t => t.textContent),
      open: settings.tabs.filter(t => t.classList.contains('open')).map(t => t.textContent),
      expanded: settings.tabs.filter(t => t.attributes['aria-expanded'] === 'true').map(t => t.textContent),
      section_open: pick('#settings').classList.contains('open'),
      blocks: settings.blocks.filter(b => shows(b) && !b.classList.contains('offtab')).map(b => b.heading),
      focus: (sandbox.document.activeElement || {}).textContent || null,
    });
    // A key pressed where the focus is: on the row, or inside the section.
    const key = (k, inside) => {
      let prevented = false;
      const on = inside ? pick('#settings') : pick('#setBar');
      const target = inside ? pick('#nameIn') : sandbox.document.activeElement;
      for (const fn of on.listeners.keydown || []) fn({ key: k, target, preventDefault() { prevented = true; } });
      return prevented;
    };
    sandbox.applyTier(scenario.tier || 'basic');
    for (let i = 0; i < 4; i++) await tick();
    for (const m of scenario.statuses || []) sandbox.onMessage(m);
    for (let i = 0; i < 10; i++) await tick();
    out.start = seen();
    out.steps = [];
    for (const s of scenario.steps || []) {
      let more = {};
      if (s.press) tab(s.press).onclick();
      else if (s.focus) tab(s.focus).focus();
      else if (s.key) more = { prevented: key(s.key, s.in === 'section') };
      else if (s.tier) { sandbox.applyTier(s.tier); more = { at_once: seen() }; for (let i = 0; i < 6; i++) await tick(); }
      else if (s.status) { sandbox.onMessage(s.status); for (let i = 0; i < 6; i++) await tick(); }
      else throw new Error('unknown step: ' + JSON.stringify(s));
      out.steps.push({ ...seen(), ...more });
    }
  } else if (what === 'levels') {
    // BCI settings at each level the scenario names, from its statuses, with
    // the answers its routes give, as the program answers the status the
    // page asks for when the level changes: the tabs that show, and in each
    // the blocks, the elements with an id, the rows, the settings and the
    // notes that show, read as a browser shows them. Then the lines above
    // the signal.
    const shows = el => { for (let e = el; e; e = within.get(e)) if (e.hidden || e.classList.contains('hidden')) return false; return true; };
    const inTab = el => { for (let e = el; e; e = within.get(e)) if (e.classList.contains('offtab')) return false; return true; };
    const rows = el => (shows(el) && inTab(el) ? [...el.innerHTML.matchAll(/<span class=k>(.*?)<\/span><span class=v>(.*?)<\/span>/g)].map(m => [m[1], m[2]]) : []);
    const notes = el => (shows(el) && inTab(el) ? [...el.innerHTML.matchAll(/<div class="?note[^>]*>(.*?)<\/div>/g)].map(m => m[1]) : []);
    out.levels = {};
    let fed = false;
    for (const level of scenario.levels || ['basic', 'intermediate', 'advanced']) {
      sandbox.applyTier(level);
      for (let i = 0; i < 4; i++) await tick();
      if (!fed) { for (const m of scenario.statuses) sandbox.onMessage(m); fed = true; }
      for (let i = 0; i < 12; i++) await tick();
      const at = { tabs: settings.tabs.filter(t => !t.hidden).map(t => t.textContent) };
      for (const tab of settings.tabs.filter(t => !t.hidden)) {
        if (!tab.classList.contains('open')) tab.onclick();
        for (let i = 0; i < 2; i++) await tick();
        const blocks = settings.blocks.filter(b => shows(b) && inTab(b));
        at[tab.textContent] = {
          blocks: blocks.map(b => b.heading),
          ids: [...within.keys()].filter(e => shows(e) && inTab(e) && e !== pick('#settings')
            && blocks.some(b => { for (let x = e; x; x = within.get(x)) if (x === b) return true; return false; }))
            .map(e => ([...byId.entries()].find(([, v]) => v === e) || [''])[0].slice(1)).filter(Boolean),
          rows: [...rows(pick('#devinfo')), ...rows(pick('#devReads')), ...rows(pick('#modelBody')), ...rows(pick('#pinNow'))],
          settings: shows(pick('#devcfg')) && inTab(pick('#devcfg')) ? [...pick('#devcfg').innerHTML.matchAll(/<select data-k="([^"]+)"/g)].map(m => m[1]) : [],
          stated: rows(pick('#devcfg')).map(r => r[0]),
          applies: shows(pick('#devcfg')) && inTab(pick('#devcfg')) && pick('#devcfg').innerHTML.includes('id=cfgApply'),
          notes: [...notes(pick('#devcfg')), ...notes(pick('#modelBody'))],
          model: shows(pick('#modelBody')) && inTab(pick('#modelBody')) ? ['cadIn', 'headSel', 'predSel', 'data-remove', 'In your slots']
            .filter(w => pick('#modelBody').innerHTML.includes(w)) : [],
          reads: shows(pick('#pinSel')) && inTab(pick('#pinSel')) ? [...pick('#pinSel').innerHTML.matchAll(/<option value="([^"]*)"([^>]*)>/g)]
            .map(m => [m[1], / disabled/.test(m[2]), / selected/.test(m[2])]) : [],
        };
      }
      const open = settings.tabs.find(t => t.classList.contains('open'));
      if (open) open.onclick();
      at.lines = { source: pick('#srcNote').classList.contains('hidden') ? null : pick('#srcNote').textContent,
        detection: pick('#traces').childNodes.map(t => { const w = t.childNodes.find(n => n.classList && n.classList.contains('warn'));
          return w && !w.classList.contains('hidden') ? w.textContent : null; }) };
      out.levels[level] = at;
    }
  } else if (what === 'settings_room') {
    // The room the section's blocks get, for each height the section and the
    // live area hold between them as the scenario gives them.
    out.live_min = vm.runInContext('LIVE_MIN', sandbox);
    out.rooms = scenario.heights.map(([section, live]) => {
      pick('#settings').clientHeight = section;
      pick('#main').offsetHeight = live;
      sandbox.fitSettings();
      return pick('#settings .setwrap').style.maxHeight;
    });
    // The section's padding above and below its blocks, for the last height.
    const wrap = pick('#settings .setwrap');
    out.padding = [wrap.style.paddingTop, wrap.style.paddingBottom];
  } else if (what === 'side_tabs') {
    // The side tabs as the page starts them, then each pressed, twice: the
    // arrow before each one's word, and whether its panel is open and its
    // strip says so.
    for (let i = 0; i < 6; i++) await tick();
    const seen = () => ({ left: pick('#edgeLArrow').textContent, right: pick('#edgeRArrow').textContent,
      left_open: pick('#edgeL').classList.contains('open'), right_open: pick('#edgeR').classList.contains('open'),
      left_expanded: pick('#edgeL').getAttribute('aria-expanded'),
      right_expanded: pick('#edgeR').getAttribute('aria-expanded') });
    out.steps = [seen()];
    for (const side of ['#edgeL', '#edgeR', '#edgeL', '#edgeR']) { pick(side).onclick(); out.steps.push(seen()); }
  } else if (what === 'cards') {
    // The pop-up cards, step by step: a card a person opens or closes by
    // its press, or a status, which opens the connected card by itself for
    // a device that joins. After each step, the cards that show.
    vm.runInContext("LINK={kind:'server',fetch:(u,i)=>fetch(u,i),listen(){},choose(){return Promise.resolve()}};", sandbox);
    const cards = ['picker', 'connect', 'feedback'];
    const shown = () => cards.filter(id => pick('#' + id).classList.contains('show'));
    out.steps = [];
    for (const s of scenario.steps) {
      if (s.open) await openCard(s.open);
      else if (s.close) await closeCard(s.close);
      else if (s.status) sandbox.onMessage(s.status);
      else throw new Error('unknown step: ' + JSON.stringify(s));
      for (let i = 0; i < 8; i++) await tick();
      out.steps.push({ step: s.open ? 'open ' + s.open : s.close ? 'close ' + s.close : 'status', shown: shown() });
    }
  } else if (what === 'feedback') {
    // This scenario reports an issue. It runs each step the scenario gives,
    // on the card or on the last notice, and after each it reads what the
    // card, the footer's link and every notice show, and what reached the
    // stand-in in the step.
    if (scenario.link) vm.runInContext(`LINK={kind:'${scenario.link}',fetch:(u,i)=>fetch(u,i),listen(){},choose(){return Promise.resolve()}};`, sandbox);
    const inputOf = e => (e.tagName === 'LABEL' ? tagged(e).find(c => c.tagName === 'INPUT') : e);
    // shown() says whether a person sees an element: neither it nor anything
    // it lies in is hidden.
    const shown = e => { for (let x = e; x; x = x.parentElement) if (x.hidden) return false; return true; };
    const view = e => {
      const i = inputOf(e);
      return { tag: e.tagName, text: e.textContent, shown: shown(e), value: i.value === undefined ? null : i.value,
               checked: i.checked === undefined ? null : !!i.checked, disabled: !!i.disabled,
               placeholder: i.placeholder === undefined ? null : i.placeholder, max: i.maxLength === undefined ? null : i.maxLength,
               type: i.type === undefined ? null : i.type };
    };
    const stepView = step => (step ? { hidden: !!step.hidden,
      parts: Object.fromEntries(all(step).filter(c => c.dataset.fb).map(c => [c.dataset.fb, view(c)])),
      order: all(step).filter(c => c.dataset.fb).map(c => c.dataset.fb) } : null);
    const formView = holder => (named(holder, 'step1') ? { step1: stepView(named(holder, 'step1')), step2: stepView(named(holder, 'step2')) } : null);
    const notices = () => tagged(pick('#notices'));
    const seen = () => ({
      link: pick('#fbLink').textContent,
      open: pick('#feedback').classList.contains('show'),
      connect: pick('#connect').classList.contains('show'),
      title: pick('#fbTitle').textContent,
      card: formView(pick('#fbBody')),
      notices: notices().map(n => ({ className: n.className, texts: n.childNodes.map(c => (typeof c === 'string' ? c : c.textContent)),
        report: named(n, 'report') ? named(n, 'report').textContent : null, form: formView(n) })),
      waiting: timers.filter(t => t.ms === 20000 && !t.cleared && !t.ran).length,
    });
    const settle = async () => { for (let i = 0; i < 10; i++) await tick(); };
    const holder = s => (s.in === 'notice' ? notices().at(-1) : pick('#fbBody'));
    const shownStep = h => [named(h, 'step1'), named(h, 'step2')].find(x => x && !x.hidden);
    out.steps = [];
    let before = feedbackCalls.length;
    for (const s of scenario.steps) {
      if (s.status) sandbox.onMessage(s.status);
      else if (s.open) pick('#fbLink').onclick({ preventDefault() {} });
      else if (s.toast) sandbox.toast(...s.toast);
      else if (s.type !== undefined) { const t = named(holder(s), 'text'); t.value = s.type; t.fire('input'); }
      else if (s.email !== undefined || s.name !== undefined) {
        const which = s.email !== undefined ? 'email' : 'name', e = inputOf(named(holder(s), which));
        e.value = s[which]; e.fire('input');
      } else if (s.untick) inputOf(named(shownStep(holder(s)), s.untick)).checked = false;
      else if (s.press) {
        const h = holder(s), b = s.press === 'report' ? named(h, 'report') : named(shownStep(h), s.press);
        b.fire('click');
      } else if (s.elapse) { for (const t of timers) if (t.ms === s.elapse && !t.cleared && !t.ran) { t.ran = true; t.fn(); } }
      else if (s.anywhere) { for (const fn of [...(documentListeners.click || [])]) fn({ type: 'click', target: pick('#main') }); }
      else if (s.card) await openCard(s.card);
      else throw new Error('unknown step: ' + JSON.stringify(s));
      await settle();
      const sent = feedbackCalls.slice(before).map(c => ({ url: c.url, method: c.init.method, headers: c.init.headers,
        credentials: c.init.credentials, referrerPolicy: c.init.referrerPolicy, options: Object.keys(c.init).sort(),
        aborted: !!(c.init.signal && c.init.signal.aborted), body: c.body }));
      before = feedbackCalls.length;
      out.steps.push({ ...seen(), sent });
    }
    out.all_sent = feedbackCalls.map(c => ({ url: c.url, body: c.body, aborted: !!(c.init.signal && c.init.signal.aborted) }));
    out.version = vm.runInContext('COMMAND_CENTER_VERSION', sandbox);
    out.source = vm.runInContext('FEEDBACK_SOURCE', sandbox);
  } else if (what === 'program_update') {
    // The Command Center's own update, step by step: a status, a press on
    // a notice's button or close mark, the program's socket closing or
    // opening again, or time passing. After each, every notice with its
    // title, its body and its buttons, what the page asked the program, how
    // often it asked to be loaded again, how many sockets it opened, what
    // this tab keeps, and the waits before the page opens a socket again.
    if (scenario.link) vm.runInContext(`LINK={kind:'${scenario.link}',fetch:(u,i)=>fetch(u,i),listen(){},choose(){return Promise.resolve()}};`, sandbox);
    const settle = async () => { for (let i = 0; i < 10; i++) await tick(); };
    await settle();
    const notices = () => tagged(pick('#notices'));
    const controls = n => all(n).filter(c => c.tagName === 'BUTTON' || c.tagName === 'A');
    const nameOf = c => c.dataset.program || c.dataset.fb || null;
    const view = n => {
      const kids = tagged(n);
      return { className: n.className,
        title: (kids.find(c => c.tagName === 'B') || { textContent: null }).textContent,
        body: (kids.find(c => c.tagName === 'SPAN' && !c.classList.contains('x')) || { textContent: null }).textContent,
        controls: controls(n).map(c => ({ tag: c.tagName, text: c.textContent, name: nameOf(c), disabled: !!c.disabled,
                                          href: c.href === undefined ? null : c.href })) };
    };
    const asked = () => calls.filter(c => c.url.startsWith('/api/program/')).map(c => c.url);
    const seen = before => ({ notices: notices().map(view), asked: asked().slice(before), reloads: reloads.length,
                              sockets: WebSocketShim.made, tab: { ...tabStore._d },
                              waits: timers.filter(t => !t.ran && !t.cleared).map(t => t.ms) });
    out.start = seen(0);
    out.steps = [];
    for (const s of scenario.steps || []) {
      const before = asked().length;
      if (s.status) sandbox.onMessage(s.status);
      else if (s.press) {
        const holder = notices().find(n => controls(n).some(c => nameOf(c) === s.press || (s.press === 'close' && nameOf(c) === (s.of || 'now'))));
        if (!holder) throw new Error('no notice holds ' + JSON.stringify(s));
        if (s.press === 'close') tagged(holder)[0].fire('click');
        else controls(holder).find(c => nameOf(c) === s.press).fire('click');
      } else if (s.socket === 'close') WebSocketShim.last.onclose();
      else if (s.socket === 'open') { if (WebSocketShim.last.onopen) WebSocketShim.last.onopen(); }
      else if (s.elapse) { for (const t of timers.splice(0)) if (!t.cleared && !t.ran) { t.ran = true; t.fn(); } }
      else throw new Error('unknown step: ' + JSON.stringify(s));
      await settle();
      out.steps.push(seen(before));
    }
    out.posted = calls.filter(c => c.url.startsWith('/api/program/')).map(c => ({ url: c.url, body: c.body }));
  } else {
    throw new Error('unknown scenario: ' + what);
  }
  out.fetches = calls;
  return out;
}

main().then(o => { process.stdout.write(JSON.stringify(o)); })
  .catch(e => {
    process.stdout.write(JSON.stringify({ harness_error: String(e && e.stack || e) }));
    process.exitCode = 1;
  });
