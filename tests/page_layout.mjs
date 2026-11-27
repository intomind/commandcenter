/* The page's layout, measured in a real browser.
 *
 *     node tests/page_layout.mjs <plan.json>
 *
 * tests/test_layout.py writes the plan and serves the page. This opens it in
 * headless Chrome, Chromium or Edge, which it drives over the browser's own
 * debugging pipe, at each window size the plan names, a phone's size as a
 * phone's browser lays a page out, with touch, and walks the page
 * through its states: each level, each settings tab open and none, the heads
 * from the update site scrolled into view where a tab lists them, the side
 * panels open and closed, each pop-up card open, the card that reports an
 * issue and an error notice in each of their steps, the device list
 * opened while the report card is open, and the notices of the Command
 * Center's own update. In each state it
 * measures what a person sees and writes one check for it, named by the size
 * and the state, with every fault it found in words. With a folder for
 * screenshots in the plan, it saves one of each state there.
 *
 * The page runs with reduced motion asked for, so the section stands at its
 * height at once, and every check waits until the page has no request out
 * and has drawn three frames since.
 */
import { spawn } from 'node:child_process';
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

const plan = JSON.parse(readFileSync(process.argv[2], 'utf8'));

/* ---- the browser, over its debugging pipe ----
   The browser makes no sound and reaches no network: no name resolves but
   the page's own address, and the browser's own services are off. */
const browser = spawn(plan.browser, [
  '--headless=new', '--remote-debugging-pipe', `--user-data-dir=${plan.profile}`,
  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
  '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--mute-audio',
  '--disable-background-networking', '--disable-component-update', '--disable-sync',
  '--disable-default-apps', '--disable-domain-reliability', '--no-pings', '--password-store=basic',
  '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
  '--disable-backgrounding-occluded-windows', '--force-color-profile=srgb', 'about:blank',
], { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
let lastId = 0, held = Buffer.alloc(0), gone = null;
const waiting = new Map(), heard = [];
// A browser that cannot start, or ends, fails whatever waits on it.
const lost = e => { gone = gone || e; for (const f of waiting.values()) f({ error: { message: gone.message } }); waiting.clear(); };
browser.on('error', e => lost(new Error(`the browser could not start: ${e.message}`)));
browser.on('exit', code => lost(new Error(`the browser ended with ${code}`)));
browser.stdio[4].on('data', chunk => {
  held = Buffer.concat([held, chunk]);
  for (let end = held.indexOf(0); end >= 0; end = held.indexOf(0)) {
    const m = JSON.parse(held.subarray(0, end).toString('utf8'));
    held = held.subarray(end + 1);
    if (m.id && waiting.has(m.id)) { waiting.get(m.id)(m); waiting.delete(m.id); } else for (const f of heard) f(m);
  }
});
function send(method, params = {}, sessionId) {
  return new Promise((ok, fail) => {
    if (gone) { fail(gone); return; }
    const id = ++lastId;
    waiting.set(id, m => (m.error ? fail(new Error(`${method}: ${m.error.message}`)) : ok(m.result)));
    browser.stdio[3].write(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }) + '\0');
  });
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
// within() waits for a promise, gives up after `ms`, and leaves no timer behind.
function within(promise, ms, what) {
  let timer;
  const late = new Promise((_, fail) => { timer = setTimeout(() => fail(new Error(`${what} took longer than ${ms / 1000} s`)), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

/* ---- what is run in the page before its own script ---- */
/* FEEDBACK_STAND_IN stands in for the address reports of an issue go to. It
   answers the page's requests there in the page itself, so none leaves it,
   taking each while __layoutFeedback.taken is true and not while it is
   false. */
const FEEDBACK_STAND_IN = `(() => {
  const fetch = window.fetch;
  window.__layoutFeedback = { taken: true, sent: [] };
  window.fetch = function (url, init) {
    if (String(url).startsWith('https://feedback.intomind.com/')) {
      window.__layoutFeedback.sent.push(String(url));
      return Promise.resolve(new Response(JSON.stringify({ ok: window.__layoutFeedback.taken }),
        { status: 200, headers: { 'content-type': 'application/json' } }));
    }
    return fetch.apply(this, arguments);
  };
})();`;
// This counts the requests the page has out, so that a check waits for their answers.
const COUNT_REQUESTS = `(() => {
  const fetch = window.fetch; let out = 0;
  Object.defineProperty(window, '__layoutOut', { get: () => out });
  window.fetch = function (...a) { out++; return fetch.apply(this, a).finally(() => { out--; }); };
})();`;

/* The measures run in the page. Each gives back the faults it finds as
   sentences, and none when there are none. */
function probe() {
  const $ = s => document.querySelector(s);
  const css = el => getComputedStyle(el);
  const scrolls = v => v === 'auto' || v === 'scroll';
  const box = el => { const r = el.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom }; };
  const pad = el => {
    const r = el.getBoundingClientRect(), l = r.left + el.clientLeft, t = r.top + el.clientTop;
    return { l, t, r: l + el.clientWidth, b: t + el.clientHeight };
  };
  const cut = (a, b) => ({ l: Math.max(a.l, b.l), t: Math.max(a.t, b.t), r: Math.min(a.r, b.r), b: Math.min(a.b, b.b) });
  const shows = el => {
    if (!el || !el.checkVisibility({ visibilityProperty: true }) || !el.getClientRects().length) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 1 && r.height >= 1;
  };
  const ownText = el => [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
  const say = el => {
    if (!el || el.nodeType !== 1) return String(el);
    let s = el.tagName.toLowerCase() + (el.id ? '#' + el.id : el.classList.length ? '.' + [...el.classList].join('.') : '');
    const t = (el.innerText || el.value || el.getAttribute('title') || '').trim().replace(/\s+/g, ' ');
    if (t) s += ` "${t.length > 40 ? t.slice(0, 40) + '...' : t}"`;
    const holder = !el.id && el.parentElement && el.parentElement.closest('[id]');
    return holder ? `${s} in #${holder.id}` : s;
  };
  // clippers() lists the ancestors whose overflow can hide an element, up to the first fixed one.
  const clippers = el => {
    const out = [];
    for (let e = el; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      if (e !== el) { const s = css(e); if (s.overflowX !== 'visible' || s.overflowY !== 'visible') out.push([e, s]); }
      if (css(e).position === 'fixed') break;
    }
    return out;
  };
  const W = () => document.documentElement.clientWidth, H = () => document.documentElement.clientHeight;
  // reach() says why an element cannot be seen, scrolling the areas around it, or gives null.
  function reach(el) {
    const r = box(el);
    for (const [a, s] of clippers(el)) {
      const p = pad(a);
      for (const [lo, hi, o, at] of [['l', 'r', s.overflowX, a.scrollLeft], ['t', 'b', s.overflowY, a.scrollTop]]) {
        if (scrolls(o)) {
          if (r[lo] < p[lo] - at - 1) return `lies before the start of ${say(a)}, where scrolling cannot reach it`;
          const size = Math.min(r[hi] - r[lo], p[hi] - p[lo]);
          r[lo] = p[lo]; r[hi] = p[lo] + size;
        } else if (r[lo] < p[lo] - 1 || r[hi] > p[hi] + 1) {
          return `is cut off by ${say(a)}, which does not scroll`;
        }
      }
    }
    if (r.l < -1 || r.t < -1 || r.r > W() + 1 || r.b > H() + 1) return 'is cut off by the edge of the window';
    return null;
  }
  // cards() gives the pop-up cards open, and openCard() the first, or null.
  const cards = () => [...document.querySelectorAll('#connect,#picker,#feedback')].filter(shows);
  const openCard = () => cards()[0] || null;
  // covered() names what lies on top of an element where it can be seen. It
  // looks a pixel in from the edge of each area that clips it, as the area's
  // measures are whole pixels and its edge may lie between two. A pop-up card
  // open lies over the page under the header on purpose, so what it covers
  // there is not a fault; what it covers in the header or a side strip is.
  // A notice lies over the page on purpose too, and what it covers in the
  // header, a side strip or a card open is a fault.
  function covered(el) {
    const card = openCard(), under = card && !card.contains(el) && !el.closest('header,.edge');
    const notices = $('#notices'), belowNotice = !notices.contains(el) && !el.closest('header,.edge')
      && !(card && card.contains(el));
    let seen = { l: 0, t: 0, r: W(), b: H() };
    for (const [a] of clippers(el)) { const p = pad(a); seen = cut(seen, { l: p.l + 1, t: p.t + 1, r: p.r - 1, b: p.b - 1 }); }
    const parts = css(el).display === 'inline' ? [...el.getClientRects()] : [el.getBoundingClientRect()];
    for (const q of parts) {
      const r = cut({ l: q.left, t: q.top, r: q.right, b: q.bottom }, seen);
      const w = r.r - r.l, h = r.b - r.t;
      if (w < 3 || h < 3) continue;
      const i = Math.min(2, w / 4, h / 4), mid = [(r.l + r.r) / 2, (r.t + r.b) / 2];
      const points = css(el).display === 'inline' ? [mid]
        : [mid, [r.l + i, r.t + i], [r.r - i, r.t + i], [r.l + i, r.b - i], [r.r - i, r.b - i]];
      for (const [x, y] of points) {
        const top = document.elementsFromPoint(x, y)[0];
        if (!top || top === el || el.contains(top) || top.contains(el)) continue;
        if (under && card.contains(top)) continue;
        if (belowNotice && notices.contains(top)) continue;
        return `is covered by ${say(top)} at ${Math.round(x)},${Math.round(y)}`;
      }
    }
    return null;
  }
  // lines() counts the lines an element's own text takes.
  function lines(el) {
    const spans = [];
    for (const n of el.childNodes) {
      if (n.nodeType !== 3 || !n.textContent.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const q of range.getClientRects()) if (q.width > 0.5) spans.push([q.top, q.bottom]);
    }
    spans.sort((a, b) => a[0] - b[0]);
    let n = 0, bottom = -Infinity;
    for (const [t, b] of spans) { if (t >= bottom - 2) { n++; bottom = b; } else bottom = Math.max(bottom, b); }
    return n;
  }
  const CONTROLS = 'button,input:not([type=hidden]),select,textarea,a[href],summary,canvas,[tabindex]';
  // blocks() checks that every control and text block shows whole, or in a scroll area that reaches it,
  // and that nothing lies on it.
  function blocks() {
    const out = [];
    for (const el of document.body.querySelectorAll('*')) {
      if (el.closest('option,optgroup,datalist,script,style,template')) continue;
      if (!el.matches(CONTROLS) && !ownText(el)) continue;
      if (!shows(el)) continue;
      const why = reach(el) || covered(el);
      if (why) out.push(`${say(el)} ${why}`);
    }
    return out;
  }
  // strips() checks that each side strip lies whole in the window, with nothing on it or under it.
  function strips() {
    const out = [];
    for (const [id, word] of [['#edgeL', 'Capture'], ['#edgeR', 'Recordings']]) {
      const el = $(id);
      if (!shows(el)) { out.push(`the ${word} strip does not show`); continue; }
      const r = box(el);
      if (r.l < -0.5 || r.t < -0.5 || r.r > W() + 0.5 || r.b > H() + 0.5) out.push(`the ${word} strip is not wholly inside the window`);
      for (const c of el.children) {
        if (!shows(c)) continue;
        const q = box(c);
        if (q.l < r.l - 1 || q.t < r.t - 1 || q.r > r.r + 1 || q.b > r.b + 1) out.push(`${say(c)} sticks out of the ${word} strip`);
      }
      const xs = [r.l + 2, (r.l + r.r) / 2, r.r - 2], ys = [];
      for (let y = r.t + 2; y < r.b - 2; y += 24) ys.push(y);
      ys.push(r.b - 2);
      let on = null, under = null;
      for (const x of xs) for (const y of ys) {
        if (x < 0 || y < 0 || x >= W() || y >= H()) continue;
        const stack = document.elementsFromPoint(x, y).filter(e => e !== document.body && e !== document.documentElement);
        if (!on && stack[0] && !(stack[0] === el || el.contains(stack[0]))) on = stack[0];
        if (!under) under = stack.find(e => !(e === el || el.contains(e) || e.contains(el))) || null;
      }
      if (on) out.push(`${say(on)} lies on the ${word} strip`);
      if (under && under !== on) out.push(`${say(under)} lies under the ${word} strip`);
    }
    return out;
  }
  // whole() checks that the header's or the footer's items lie whole inside it and the window, apart
  // from each other, and that each text in it takes one line.
  function whole(area, name) {
    const out = [], a = box(area);
    const items = [...area.children].filter(e => shows(e) && !e.classList.contains('spacer'));
    for (const e of items) {
      const r = box(e);
      if (r.l < -1 || r.t < -1 || r.r > W() + 1 || r.b > H() + 1) out.push(`${say(e)} in the ${name} is cut off by the edge of the window`);
      else if (r.l < a.l - 1 || r.t < a.t - 1 || r.r > a.r + 1 || r.b > a.b + 1) out.push(`${say(e)} sticks out of the ${name}`);
    }
    for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
      const c = cut(box(items[i]), box(items[j]));
      if (c.r - c.l > 1 && c.b - c.t > 1) out.push(`${say(items[i])} and ${say(items[j])} overlap in the ${name}`);
    }
    for (const e of area.querySelectorAll('*')) if (shows(e) && ownText(e) && lines(e) > 1) out.push(`${say(e)} breaks across lines`);
    return out;
  }
  function header() {
    const out = whole($('header'), 'header');
    const brand = $('header .brand'), logo = $('.brand img'), name = $('.brand .t');
    const items = [...$('header').children].filter(e => shows(e) && !e.classList.contains('spacer'));
    if (items[0] !== brand || items.some(e => box(e).t < box(brand).t - 1)) out.push('the logo and the name are not first in the header');
    if (box(name).t > box(logo).b || box(name).b < box(logo).t) out.push('the name is not beside the logo');
    const levels = [...$('#mode').children].filter(shows);
    if (new Set(levels.map(b => Math.round(box(b).t))).size > 1) out.push('the level switch breaks across rows');
    // Each device's battery shows between its light and its name, on their line.
    for (const holder of [$('#ledwrap'), ...document.querySelectorAll('#devTabs button.unit')]) {
      const batt = holder.querySelector('.batt');
      if (!shows(holder) || !batt || !shows(batt)) continue;
      const [l, b, n] = [box(holder.querySelector('.led')), box(batt), box(batt.nextElementSibling)];
      if (l.r > b.l + 0.5 || b.r > n.l + 0.5) out.push(`${say(batt)} is not between the light and the name in ${say(holder)}`);
      if (b.b < l.t || b.t > l.b || b.b < n.t || b.t > n.b) out.push(`${say(batt)} is not on the line of the light and the name in ${say(holder)}`);
    }
    return out;
  }
  // live() checks the live signal's size while it shows, and the room a panel beside it leaves it.
  function live() {
    const out = [], m = $('#colM');
    if (!shows(m)) {
      if (shows($('#colL')) && shows($('#colR'))) out.push('both panels lie over the live signal');
      return out;
    }
    const r = m.getBoundingClientRect();
    if (r.width < 279.5 || r.height < 159.5) out.push(`the live signal is ${Math.round(r.width)} by ${Math.round(r.height)}, under 280 by 160`);
    if ((shows($('#colL')) || shows($('#colR'))) && r.width < 359.5) out.push(`a panel sits beside the live signal, which keeps ${Math.round(r.width)} px of width, under 360`);
    return out;
  }
  // palette() maps the color of each of the page's variables to the variable's name.
  function palette() {
    const probe = document.createElement('i'), out = new Map(), root = css(document.documentElement);
    document.body.appendChild(probe);
    for (const sheet of document.styleSheets) for (const rule of sheet.cssRules || []) {
      if (rule.selectorText !== ':root') continue;
      for (const p of rule.style) if (p.startsWith('--')) {
        probe.style.color = ''; probe.style.color = root.getPropertyValue(p).trim();
        if (probe.style.color) out.set(css(probe).color, p);
      }
    }
    probe.remove();
    return out;
  }
  const light = c => {
    const [r, g, b] = c.match(/[\d.]+/g).slice(0, 3).map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  function scrollbars() {
    const out = [], colors = palette();
    for (const el of [document.documentElement, ...document.body.querySelectorAll('*')]) {
      const s = css(el);
      if (!scrolls(s.overflowX) && !scrolls(s.overflowY)) continue;
      if (el !== document.documentElement && !shows(el)) continue;
      const pair = s.scrollbarColor.match(/rgba?\([^)]*\)/g) || [];
      if (pair.length !== 2) { out.push(`${say(el)} has the browser's own scrollbar`); continue; }
      for (const c of pair) {
        if (!colors.has(c)) out.push(`${say(el)} has a scrollbar in ${c}, none of the page's colors`);
        else if (light(c) > 0.1) out.push(`${say(el)} has a light scrollbar, in ${colors.get(c)}`);
      }
      if (s.scrollbarWidth !== 'thin' && s.scrollbarWidth !== 'none') out.push(`${say(el)} has a scrollbar ${s.scrollbarWidth} wide, not thin`);
    }
    return out;
  }
  // card() checks that one pop-up card at most is open, and that it lies
  // under the header as it stands and wholly inside the window.
  function card() {
    const open = openCard(), out = [], all = cards();
    if (all.length > 1) out.push(`${all.map(say).join(' and ')} are open at once`);
    if (!open) return out;
    const r = box(open.querySelector('.ccard') || open), head = box($('header'));
    if (r.t < head.b - 0.5) out.push(`${say(open)} lies over the header, whose bottom is at ${Math.round(head.b)} px, from ${Math.round(r.t)} px`);
    if (r.l < -0.5 || r.r > W() + 0.5 || r.b > H() + 0.5) out.push(`${say(open)} is not wholly inside the window`);
    return out;
  }
  // placed() checks that each notice open lies under the header as it
  // stands, above the footer and wholly inside the window.
  function placed() {
    const out = [], head = box($('header')), foot = box($('footer'));
    for (const n of document.querySelectorAll('#notices .toast')) {
      if (!shows(n)) continue;
      const r = box(n);
      if (r.t < head.b - 0.5) out.push(`${say(n)} lies over the header, whose bottom is at ${Math.round(head.b)} px, from ${Math.round(r.t)} px`);
      if (r.b > foot.t + 0.5) out.push(`${say(n)} lies over the footer, whose top is at ${Math.round(foot.t)} px, to ${Math.round(r.b)} px`);
      if (r.l < -0.5 || r.r > W() + 0.5) out.push(`${say(n)} is not wholly inside the window`);
    }
    return out;
  }
  // page() checks the page is laid out at the window's own width, as wide
  // as `want` says, and that it never scrolls as a whole.
  function page(want) {
    const d = document.documentElement, out = [];
    const scale = window.visualViewport ? visualViewport.scale : 1;
    if (want && (d.clientWidth > want.w + 0.5 || Math.abs(scale - 1) > 0.01))
      out.push(`the page is laid out ${d.clientWidth} px wide in a window ${want.w} px wide, so it shows shrunk to ${Math.round(scale * 100)}%`);
    if (d.scrollWidth > d.clientWidth || d.scrollHeight > d.clientHeight) out.push(`the page is ${d.scrollWidth} by ${d.scrollHeight}, past the window's ${d.clientWidth} by ${d.clientHeight}, so it scrolls as a whole`);
    if (window.scrollX || window.scrollY) out.push('the page is scrolled as a whole');
    return out;
  }
  // section() checks the open tab's section on a phone: its blocks one
  // under another, each the width of the section, nothing in it wider than
  // it, every control and text in it reached by scrolling the section
  // itself, and the live signal under it.
  function section() {
    const out = [], wrap = $('#settings .setwrap');
    if (!$('#settings').classList.contains('open') || !shows(wrap)) return ['no tab\'s section is open'];
    const p = pad(wrap), s = css(wrap);
    const inner = { l: p.l + parseFloat(s.paddingLeft), r: p.r - parseFloat(s.paddingRight) };
    const blocks = [...wrap.children].filter(shows).flatMap(c => (c.id === 'modelCol' ? [...c.children].filter(shows) : [c]));
    if (!blocks.length) out.push('the open tab shows no block');
    for (const b of blocks) {
      const r = box(b);
      if (Math.abs(r.l - inner.l) > 1 || Math.abs(r.r - inner.r) > 1)
        out.push(`${say(b)} is ${Math.round(r.r - r.l)} px wide from ${Math.round(r.l)}, not the section's ${Math.round(inner.r - inner.l)} px from ${Math.round(inner.l)}`);
    }
    for (let i = 1; i < blocks.length; i++) {
      if (box(blocks[i]).t < box(blocks[i - 1]).b - 1) out.push(`${say(blocks[i])} is not under ${say(blocks[i - 1])}`);
    }
    if (wrap.scrollWidth > wrap.clientWidth + 1) out.push(`the section holds ${wrap.scrollWidth} px of width in its ${wrap.clientWidth}, so it overflows sideways`);
    const top = wrap.scrollTop, seen = new Set();
    for (const el of wrap.querySelectorAll('*')) {
      if (el.closest('option,optgroup,datalist,script,style,template')) continue;
      if (!el.matches(CONTROLS) && !ownText(el)) continue;
      if (!shows(el)) continue;
      // Within an area of its own that scrolls, the area is what the section reaches.
      const holder = clippers(el).map(([a]) => a).find(a => a === wrap || wrap.contains(a));
      const target = holder && holder !== wrap ? holder : el;
      if (seen.has(target)) continue;
      seen.add(target);
      const r = box(target);
      if (r.l < inner.l - 1 || r.r > inner.r + 1) out.push(`${say(target)} reaches sideways past the section`);
      wrap.scrollTop = top + r.t - p.t;
      const q = box(target), w = pad(wrap);
      const fits = q.t >= w.t - 1 && Math.min(q.b, q.t + (w.b - w.t)) <= w.b + 1;
      if (!fits || q.t > H() - 1) out.push(`${say(target)} is not reached by scrolling the section`);
      wrap.scrollTop = top;
    }
    wrap.scrollTop = top;
    const m = $('#colM');
    if (!shows(m) && !shows($('#colL')) && !shows($('#colR'))) out.push('the live signal does not show under the section');
    else if (box(m).t < box($('#settings')).b - 1) out.push('the live signal is not under the section');
    return out;
  }
  window.__layout = {
    measure: want => [...page(want), ...card(), ...placed(), ...strips(), ...header(), ...whole($('footer'), 'footer'), ...live(),
                    ...blocks(), ...scrollbars()],
    section,
    // card() names the pop-up card open, by its id, or gives null, and
    // place() gives what is wrong with where it lies.
    card: () => (openCard() || {}).id || null,
    place: () => card(),
    // panels() says which panels are open, and whether the live signal shows beside them.
    panels: () => ({ L: shows($('#colL')), R: shows($('#colR')), live: shows($('#colM')),
                     width: shows($('#colM')) ? $('#colM').getBoundingClientRect().width : 0 }),
    tabs: () => [...document.querySelectorAll('#setTabs button')].filter(b => !b.hidden).map(b => [b.dataset.tab, b.textContent]),
    sectionHeight: () => $('#settings .setwrap').scrollHeight,
    // siteHeads() scrolls the area that holds the heads from the update site
    // so that they show at its top, as a person scrolls to them, and says
    // whether they are listed; back() scrolls that area back.
    siteHeads: () => {
      const e = $('#siteHeads');
      if (!shows(e)) return false;
      for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) {
        if (!scrolls(css(a).overflowY)) continue;
        window.__layoutScrolled = a;
        a.scrollTop += e.getBoundingClientRect().top - a.getBoundingClientRect().top - 8;
        break;
      }
      return true;
    },
    back: () => { if (window.__layoutScrolled) window.__layoutScrolled.scrollTop = 0; window.__layoutScrolled = null; },
    // notices() closes the notices a load brings, and quiet() its pop-up cards
    // as well, as a person closes them.
    notices: () => { for (const x of document.querySelectorAll('#notices .toast .x')) x.click(); },
    quiet: () => {
      if ($('#picker').classList.contains('show')) $('#pickClose').click();
      if ($('#connect').classList.contains('show')) document.body.click();
      for (const x of document.querySelectorAll('#notices .toast .x')) x.click();
    },
  };
}

/* ---- the page, at a size and in a state ---- */
const checks = [], problems = [];
let session, url;
const page = (method, params) => send(method, params, session);
async function evaluate(expression) {
  const r = await page('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(`${expression.slice(0, 60)}: ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
  return r.result.value;
}
const settle = () => evaluate(`new Promise(done => { let still = 0; const look = () => {
  still = window.__layoutOut ? 0 : still + 1; still >= 3 ? done() : requestAnimationFrame(look); }; requestAnimationFrame(look); })`);
const thrown = [];
heard.push(m => {
  if (m.method === 'Runtime.exceptionThrown' && m.sessionId === session) {
    const d = m.params.exceptionDetails;
    thrown.push(d.exception?.description?.split('\n')[0] || d.text);
  }
});

/* A window of a size the plan names a phone's is a phone's: the browser
   lays the page out as a phone's browser does, by the width the page asks
   for, and takes touch. `shown` is the window as it is now. */
let shown = { w: 0, h: 0, phone: false };
const isPhone = (w, h) => (plan.phones || []).some(([pw, ph]) => pw === w && ph === h);
async function size(w, h) {
  const phone = isPhone(w, h);
  shown = { w, h, phone };
  await page('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: phone });
  await page('Emulation.setTouchEmulationEnabled', phone ? { enabled: true, maxTouchPoints: 5 } : { enabled: false });
}
// open() loads the page at a size, and closes what the load brings up, its
// pop-up card too unless `keepCard` is given.
async function open(w, h, keepCard = false) {
  await size(w, h);
  const loaded = new Promise(r => heard.push(function on(m) {
    if (m.method === 'Page.loadEventFired' && m.sessionId === session) { heard.splice(heard.indexOf(on), 1); r(); }
  }));
  await page('Page.navigate', { url });
  await within(loaded, 20000, 'the page\'s load');
  await within((async () => {
    while (!(await evaluate(`typeof LINKED!=='undefined'&&LINKED.length===${plan.devices}`
      + `&&document.querySelector('#exp').options.length>0`))) await sleep(50);
  })(), 20000, `the page showing ${plan.devices} devices`);
  await settle();
  await evaluate(keepCard ? '__layout.notices()' : '__layout.quiet()');
  await settle();
}
const click = async selector => { await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`); await settle(); };
const panels = () => evaluate('__layout.panels()');
const panelWords = p => (p.L && p.R ? 'Capture and Recordings panels open' : p.L ? 'Capture panel open'
  : p.R ? 'Recordings panel open' : 'both panels closed');
const slug = s => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

/* state() measures the page as it is, and with `tab` set, on a phone, the
   open tab's section as well. */
async function state(name, tab = false) {
  const found = await evaluate(`__layout.measure(${JSON.stringify(shown)})`);
  if (tab && shown.phone) found.push(...await evaluate('__layout.section()'));
  found.push(...thrown.splice(0).map(t => `the page threw ${t}`));
  checks.push({ name, problems: found });
  if (plan.shots) {
    const shot = await page('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(plan.shots, slug(name) + '.png'), Buffer.from(shot.data, 'base64'));
  }
}
// setPanels() presses each strip whose panel is not as wanted, and gives back what the page made of it.
async function setPanels(L, R) {
  let p = await panels();
  if (p.R !== R) { await click('#edgeR'); p = await panels(); }
  if (p.L !== L) { await click('#edgeL'); p = await panels(); }
  return p;
}

/* feedbackStates() measures the card that reports an issue or requests a
   feature, opened from the footer's link, and an error notice with its
   button pressed, each in step 1, in step 1 again once a report was not
   taken, and in step 2 once one was, and closes each with No thanks. The
   box holds 300 characters. */
const TYPED = 'word '.repeat(60);
const NOTICE = ['Something went wrong', "This device's firmware (1.4.5) cannot check electrode contact. Update it to 1.4.6 or later."];
async function feedbackStates(where) {
  const take = yes => evaluate(`window.__layoutFeedback.taken = ${yes}`);
  for (const [name, holder, opening] of [['the Report an issue or request a feature card open', '#feedback', null],
    ['an error notice open', '#notices .toast.err', `toast(${JSON.stringify(NOTICE[0])}, ${JSON.stringify(NOTICE[1])}, 'err')`]]) {
    await take(true);
    if (opening) { await evaluate(opening); await click(`${holder} [data-fb=report]`); } else {
      await click('#fbLink');
      await evaluate(`(t => { t.value = ${JSON.stringify(TYPED)}; t.dispatchEvent(new Event('input')); })`
        + `(document.querySelector('#feedback [data-fb=text]'))`);
      await settle();
    }
    await state(`${where}, ${name}, step 1`);
    await take(false);
    await click(`${holder} [data-fb=step1] [data-fb=send]`);
    await state(`${where}, ${name}, step 1, not sent`);
    await take(true);
    await click(`${holder} [data-fb=step1] [data-fb=send]`);
    await state(`${where}, ${name}, step 2`);
    await click(`${holder} [data-fb=skip]`);
  }
}

/* programStates() measures the notices of the Command Center's own update,
   each as the page shows it from the program's status: the offer of a newer
   version, the offer with the refusal of a press while a recording runs,
   the update under way, done, and failed. The program's own status, which
   offers nothing here, is set aside for each, and the page's notices are
   cleared between them as no press would, so no press reaches the program.
   Each state holds its notice, or says it did not show. */
const NEWER = '1.4.6';
const CLEAR = `(() => { dropProgramNotice('offering'); dropProgramNotice('underway'); PROGRAM_HELD = ''; PROGRAM_PUT_AWAY = null;
  tabNote(PROGRAM_WAITING, null); tabNote(PROGRAM_LOADED, null);
  for (const t of document.querySelectorAll('#notices .toast')) t.remove(); })()`;
const told = p => `onStatus({ ...TOP, program: { version: COMMAND_CENTER_VERSION, offer: null, updating: null, result: null, ...${JSON.stringify(p)} } })`;
async function programStates(where) {
  const shows = async (name, words) => {
    const titles = await evaluate(`[...document.querySelectorAll('#notices .toast b')].map(b => b.textContent)`);
    await state(`${where}, ${name}`);
    const missing = words.filter(w => !titles.includes(w));
    if (missing.length) checks[checks.length - 1].problems.push(`the notice did not show: ${missing.join('; ')}`);
  };
  const say = (key, values) => evaluate(`sayProgram(PROGRAM_SAY[${JSON.stringify(key)}], ${JSON.stringify(values)})`);
  const mine = await evaluate('COMMAND_CENTER_VERSION');
  const available = await say('available', { new: NEWER, mine });
  await evaluate(CLEAR);
  await evaluate(told({ offer: NEWER }));
  await settle();
  await shows('the notice of a newer Command Center', [available]);
  await evaluate(`PROGRAM_HELD = PROGRAM_SAY['held.run']; renderProgram(PROGRAM)`);
  await settle();
  await shows('the notice of a newer Command Center, refused while a recording runs', [available]);
  await evaluate(CLEAR);
  await evaluate(told({ updating: NEWER }));
  await settle();
  await shows('the Command Center\'s update under way', [await say('step', { new: NEWER })]);
  // The program back with the new version, on the page it serves.
  await evaluate(`tabNote(PROGRAM_LOADED, ${JSON.stringify(NEWER)})`);
  await evaluate(told({ version: NEWER, result: { result: 'done' } }));
  await settle();
  await shows('the Command Center\'s update done', [await say('done', { new: NEWER })]);
  await evaluate(CLEAR);
  await evaluate(told({ updating: NEWER }));
  await evaluate(told({ result: { result: 'failed', reason: 'library' } }));
  await settle();
  await shows('the Command Center\'s update failed',
    [await evaluate(`sayProgram(PROGRAM_SAY.failed, { reason: PROGRAM_SAY.reasons.library, mine: ${JSON.stringify(mine)} })`)]);
  await evaluate(CLEAR);
  await evaluate(told({}));
  await settle();
}

const LEVELS = [['basic', 'Basic'], ['intermediate', 'Intermediate'], ['advanced', 'Advanced']];
const CARDS = { picker: 'the device list', connect: 'the connected card' };
// Each card a press opens: the button pressed, the card, and the button that closes it.
const PRESSED = [['#addDev', 'picker', '#pickClose']];
const COMBOS = [[false, false], [true, false], [false, true], [true, true]];
/* loadRule() holds the panels the page opens on load to the design: both
   where both fit beside the live signal with 360 px left to it, the left
   one alone where it alone fits, and neither where none fits. The panels
   are 320 and 400 px wide. */
function loadRule(p) {
  if (p.R && !p.L) return ['the Recordings panel opened alone on load'];
  if (!p.live && (p.L || p.R)) return ['a panel opened over the live signal on load'];
  if ((p.L || p.R) && p.width < 359.5) return [`the panels opened on load leave the live signal ${Math.round(p.width)} px wide, under 360`];
  if (!p.L && p.width - 321 >= 360) return ['the Capture panel did not open on load where it fits'];
  if (p.L && !p.R && p.width - 401 >= 360) return ['the Recordings panel did not open on load where it fits'];
  return [];
}

async function walk() {
  const who = plan.label;
  for (const [w, h] of plan.sizes) {
    const at = `${w}x${h}, ${who}`;
    await open(w, h, true);
    const loaded = await panels();
    checks.push({ name: `${at}, the panels open on load`, problems: loadRule(loaded) });
    // Each pop-up card open, where it is in this state: the one the load
    // brings, the device list with no device or the connected card with one,
    // and those a press opens.
    const brought = await evaluate('__layout.card()');
    if (brought) await state(`${at}, Basic, no tab open, ${panelWords(loaded)}, ${CARDS[brought]} open`);
    await evaluate('__layout.quiet()');
    await settle();
    for (const [button, id, close] of PRESSED) {
      if (id === brought || !(await evaluate(`!!document.querySelector('${button}').offsetParent`))) continue;
      await click(button);
      await state(`${at}, Basic, no tab open, ${panelWords(loaded)}, ${CARDS[id]} open`);
      await click(close);
    }
    await feedbackStates(`${at}, Basic, no tab open, ${panelWords(loaded)}`);
    await programStates(`${at}, Basic, no tab open, ${panelWords(loaded)}`);
    // The device list opened while the report card is open, from Add device
    // or, with no device, from Connect, closes the report card.
    const lister = await evaluate(`document.querySelector('#addDev').offsetParent ? '#addDev'`
      + ` : document.querySelector('#linkBtn').textContent === 'Connect' ? '#linkBtn' : ''`);
    if (lister) {
      await click('#fbLink');
      await click(lister);
      await state(`${at}, Basic, no tab open, ${panelWords(loaded)}, the Report an issue or request a feature card open, then the device list opened`);
      await click('#pickClose');
    }
    await state(`${at}, Basic, no tab open, ${panelWords(loaded)}`);
    let tallest = null, most = -1;
    for (const [level, Level] of plan.levels.map(l => LEVELS.find(x => x[0] === l))) {
      await click(`#mode button[data-m=${level}]`);
      tallest = null; most = -1;
      for (const [tab, text] of await evaluate('__layout.tabs()')) {
        await click(`#setTabs button[data-tab=${tab}]`);
        await state(`${at}, ${Level}, ${text} tab open, ${panelWords(loaded)}`, true);
        // Where the tab lists the heads from the update site, they are
        // measured once more scrolled into view.
        if (await evaluate('__layout.siteHeads()')) {
          await settle();
          await state(`${at}, ${Level}, ${text} tab open, the heads from the update site in view, ${panelWords(loaded)}`, true);
          await evaluate('__layout.back()');
          await settle();
        }
        const tall = await evaluate('__layout.sectionHeight()');
        if (tall > most) { most = tall; tallest = [tab, text]; }
        await click(`#setTabs button[data-tab=${tab}]`);
      }
    }
    // This measures each way the panels can be, with no tab open and with the tallest open.
    const Level = LEVELS.find(x => x[0] === plan.levels[plan.levels.length - 1])[1];
    const done = new Set([`${loaded.L}${loaded.R}`]);
    for (const [L, R] of COMBOS) {
      const p = await setPanels(L, R);
      if (done.has(`${p.L}${p.R}`)) continue;
      done.add(`${p.L}${p.R}`);
      await state(`${at}, ${Level}, no tab open, ${panelWords(p)}`);
      if (tallest) {
        await click(`#setTabs button[data-tab=${tallest[0]}]`);
        await state(`${at}, ${Level}, ${tallest[1]} tab open, ${panelWords(p)}`, true);
        await click(`#setTabs button[data-tab=${tallest[0]}]`);
      }
    }
  }
}

/* rules() checks what no single state shows: a resize closes what no
   longer fits beside the live signal, the right panel first; on a window
   too narrow for a panel beside the signal one panel opens at a time, over
   it; a strip works from the keyboard, and its name names its panel, at a
   height too short for its word as well; the battery beside the light
   reads to a screen reader as "battery" and its number; the row of
   settings tabs reads to a screen reader as a group named BCI settings;
   and a device list a person opened stays open while a device connects,
   which the program serving the page connects when this asks it. */
async function rules() {
  const name = `the panels as the window narrows and widens, ${plan.label}`;
  const found = [];
  const expect = async (want, when) => {
    const p = await panels();
    if (p.L !== want.L || p.R !== want.R || (want.live !== undefined && p.live !== want.live)) {
      found.push(`${when}: the Capture panel is ${p.L ? 'open' : 'closed'}, the Recordings panel ${p.R ? 'open' : 'closed'}`
        + `${p.live ? '' : ' over the live signal'}`);
    }
  };
  await open(1400, 900);
  await expect({ L: true, R: true, live: true }, 'at 1400 wide on load');
  await size(1000, 900); await settle();
  await expect({ L: true, R: false, live: true }, 'narrowed to 1000');
  await size(700, 900); await settle();
  await expect({ L: false, R: false }, 'narrowed to 700');
  await click('#edgeR');
  await expect({ L: false, R: true, live: false }, 'at 700 with Recordings pressed');
  await click('#edgeL');
  await expect({ L: true, R: false, live: false }, 'at 700 with Capture pressed after');
  await size(1400, 900); await settle();
  await expect({ L: true, R: false, live: true }, 'widened to 1400');
  await click('#edgeR');
  await expect({ L: true, R: true, live: true }, 'at 1400 with Recordings pressed');
  checks.push({ name, problems: found });

  // A pop-up card open while the window narrows and widens keeps under the
  // header and inside the window.
  const moved = [];
  await click('#addDev');
  for (const [w, h] of [[360, 640], [800, 560], [1400, 900]]) {
    await size(w, h); await settle();
    moved.push(...(await evaluate('__layout.place()')).map(p => `at ${w}x${h}, ${p}`));
  }
  await click('#pickClose');
  checks.push({ name: `a pop-up card open as the window narrows and widens, ${plan.label}`, problems: moved });

  const keys = [];
  for (const [w, h, where] of [[1400, 900, 'at 1400x900'], [800, 240, 'at 800x240, too short for the word']]) {
    await size(w, h); await settle();
    for (const [id, word, panel] of [['#edgeL', 'Capture', 'Experiment'], ['#edgeR', 'Recordings', 'Analysis']]) {
      const side = id === '#edgeL' ? 'L' : 'R';
      await evaluate(`document.querySelector('${id}').focus()`);
      const focused = await evaluate(`document.activeElement===document.querySelector('${id}')`);
      if (!focused) { keys.push(`the ${word} strip takes no focus ${where}`); continue; }
      for (const [key, code, vk, text] of [['Enter', 'Enter', 13, '\r'], [' ', 'Space', 32, ' ']]) {
        const before = (await panels())[side];
        await page('Input.dispatchKeyEvent', { type: 'keyDown', key, code, windowsVirtualKeyCode: vk, text });
        await page('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode: vk });
        await settle();
        if ((await panels())[side] === before) keys.push(`${where}, ${code} on the ${word} strip left its panel ${before ? 'open' : 'closed'}`);
      }
      const { root } = await page('DOM.getDocument', { depth: 0 });
      const { nodeId } = await page('DOM.querySelector', { nodeId: root.nodeId, selector: id });
      const { nodes } = await page('Accessibility.getPartialAXTree', { nodeId, fetchRelatives: false });
      const named = (nodes[0] && nodes[0].name && nodes[0].name.value) || '';
      const role = (nodes[0] && nodes[0].role && nodes[0].role.value) || '';
      if (role !== 'button') keys.push(`${where}, the ${word} strip is not a button to a screen reader`);
      if (!named.includes(word) && !named.includes(panel)) keys.push(`${where}, the ${word} strip's accessible name is "${named}"`);
      const title = await evaluate(`document.querySelector('${id}').title`);
      if (title !== `${panel} panel`) keys.push(`${where}, the ${word} strip's title is "${title}"`);
    }
  }
  checks.push({ name: `the side strips from the keyboard and to a screen reader, ${plan.label}`, problems: keys });

  // The battery beside the light reads to a screen reader as "battery" and its number.
  const read = [];
  const shown = await evaluate(`(e => e && !e.hidden ? e.textContent : null)(document.querySelector('#ledbatt'))`);
  if (!shown) read.push('no battery shows beside the light');
  else {
    const { root } = await page('DOM.getDocument', { depth: 0 });
    const { nodeId } = await page('DOM.querySelector', { nodeId: root.nodeId, selector: '#ledbatt' });
    const { nodes } = await page('Accessibility.getPartialAXTree', { nodeId, fetchRelatives: false });
    const named = (nodes[0] && nodes[0].name && nodes[0].name.value) || '';
    if (named !== `battery ${shown}`) read.push(`the battery ${shown} reads to a screen reader as "${named}"`);
  }
  checks.push({ name: `the battery to a screen reader, ${plan.label}`, problems: read });

  // The row of settings tabs reads to a screen reader as a group named by
  // the label beside it, BCI settings, as the browser shows that label: in
  // capitals, as its style sets it.
  const row = [];
  {
    await size(1400, 900); await settle();
    const { root } = await page('DOM.getDocument', { depth: 0 });
    const { nodeId } = await page('DOM.querySelector', { nodeId: root.nodeId, selector: '#setTabs' });
    const { nodes } = await page('Accessibility.getPartialAXTree', { nodeId, fetchRelatives: false });
    const named = (nodes[0] && nodes[0].name && nodes[0].name.value) || '';
    const role = (nodes[0] && nodes[0].role && nodes[0].role.value) || '';
    const [words, shown] = await evaluate(`(e => [e.textContent, e.innerText])(document.querySelector('#setLabel'))`);
    if (role !== 'group') row.push(`the row of settings tabs is ${role ? `a ${role}` : 'nothing'} to a screen reader, not a group`);
    if (words !== 'BCI settings') row.push(`the label beside the row of settings tabs says "${words}"`);
    if (named !== shown) row.push(`the row of settings tabs reads to a screen reader as "${named}", not as its label "${shown}"`);
  }
  checks.push({ name: `the row of settings tabs to a screen reader, ${plan.label}`, problems: row });

  // A device list a person opened stays open while a device connects, and
  // the connected card, which opens by itself, waits on it.
  const stays = [];
  await size(1400, 900); await settle();
  await click('#addDev');
  const held = await evaluate('LINKED.length');
  if (!(await evaluate(`fetch('/layout/connect', { method: 'POST' }).then(r => r.ok)`))) stays.push('no device connected');
  else {
    await within((async () => { while ((await evaluate('LINKED.length')) === held) await sleep(50); })(), 10000,
      'the page hearing the device connect');
    await settle();
    const open = await evaluate('__layout.card()');
    if (open !== 'picker') stays.push(open ? `${CARDS[open] || open} is open in place of the device list a person opened`
      : 'the device list a person opened closed as a device connected');
  }
  if (await evaluate(`document.querySelector('#picker').classList.contains('show')`)) await click('#pickClose');
  checks.push({ name: `the device list a person opened, as a device connects, ${plan.label}`, problems: stays });
}

/* itself() checks, with no device held, that the device list the page
   opened by itself as it loaded closes once a device connects, and that
   the connected card, which waits on the other cards, shows once it has
   closed. The page hears the device connected only in the status the
   program sends as the page's socket opens again, the program having
   connected it while the socket was closed. */
async function itself() {
  const found = [];
  await open(1400, 900, true);
  if ((await evaluate('__layout.card()')) !== 'picker') found.push('the page did not open the device list by itself as it loaded');
  else if (!(await evaluate(`fetch('/layout/connect', { method: 'POST', body: JSON.stringify({ unheard: true }) }).then(r => r.ok)`)))
    found.push('no device connected');
  else {
    await within((async () => { while ((await evaluate('LINKED.length')) === 0) await sleep(50); })(), 10000,
      'the page hearing the device connect');
    await settle();
    if (await evaluate(`document.querySelector('#picker').classList.contains('show')`))
      found.push('the device list the page opened by itself stayed open as a device connected');
    const card = await evaluate('__layout.card()');
    if (card !== 'connect') found.push(card ? `${CARDS[card] || card} is open in place of the connected card`
      : 'the connected card did not show once the device list the page opened by itself had closed');
  }
  checks.push({ name: `the device list the page opened by itself, as a device connects, ${plan.label}`, problems: found });
}

try {
  await within((async () => {
    const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
    ({ sessionId: session } = await send('Target.attachToTarget', { targetId, flatten: true }));
  })(), 30000, 'starting the browser');
  url = plan.url;
  if (plan.shots) mkdirSync(plan.shots, { recursive: true });
  await page('Page.enable');
  await page('Runtime.enable');
  await page('DOM.enable');
  await page('Accessibility.enable');
  await page('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
  await page('Page.addScriptToEvaluateOnNewDocument', { source: FEEDBACK_STAND_IN });
  await page('Page.addScriptToEvaluateOnNewDocument', { source: COUNT_REQUESTS });
  await page('Page.addScriptToEvaluateOnNewDocument', { source: `(${probe})();` });
  await walk();
  if (plan.rules) await rules();
  if (plan.itself) await itself();
} catch (e) {
  problems.push(String(e && e.message || e));
} finally {
  process.stdout.write(JSON.stringify({ checks, problems }));
  const ended = browser.exitCode !== null || browser.signalCode !== null ? Promise.resolve()
    : new Promise(r => browser.once('exit', r));
  browser.kill('SIGTERM');
  await within(ended, 5000, 'closing the browser').catch(() => browser.kill('SIGKILL'));
  browser.stdio[3].destroy();
  browser.stdio[4].destroy();
}
