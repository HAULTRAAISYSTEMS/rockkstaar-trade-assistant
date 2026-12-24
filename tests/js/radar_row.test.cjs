// Runs Radar's row() on real-shaped scan rows with a tiny fake DOM, so a typo in
// the renderer fails here instead of blanking the scan table in the browser.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const src = fs.readFileSync(path.join(__dirname, '../../static/js/radar.js'), 'utf8');
const start = src.indexOf("  var PILLETTER");
const end = src.indexOf("return tr;\n  }", start) + "return tr;\n  }".length;
assert.ok(start > 0 && end > start, 'row() source not found');

function node(tag) {
  return {tag, className: '', textContent: '', dataset: {}, children: [], attrs: {},
    classList: {add(c) { this._n.className += ' ' + c; }, _n: null},
    appendChild(c) { this.children.push(c); return c; },
    addEventListener() {}, setAttribute(k, v) { this.attrs[k] = v; }, closest() { return null; }};
}
function make() {
  const ctx = {
    last: {}, focus: '', PILLARS: ['price', 'gain', 'rvol', 'float', 'catalyst'],
    NAMES: {price: 'Price', gain: 'Gain', rvol: 'Relative volume', float: 'Float', catalyst: 'Catalyst'},
    WORD: {pass: 'PASS', fail: 'FAIL', nodata: 'UNKNOWN'}, SPREADWORD: {ok: '', wide: 'wide', none: ''},
    RUNWORD: {spike: 'RUNNING'}, window: {RadarPanel: null},
    el(tag, cls, text) { const n = node(tag); n.classList._n = n; if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; },
    chartUrl: (s) => '/terminal?ticker=' + s, money: (v) => v == null ? '—' : '$' + Number(v).toFixed(2),
    pct: (v) => v == null ? '—' : v.toFixed(1) + '%', age: () => '1m', shares: () => '1.0M', location: {},
  };
  vm.createContext(ctx);
  vm.runInContext(src.slice(start, end) + '\nthis.row = row;', ctx);
  return ctx;
}
const flat = (n, out = []) => { out.push(n); (n.children || []).forEach((c) => flat(c, out)); return out; };

test('a full-match row renders lettered pillars, clamped catalyst and a score', () => {
  const ctx = make();
  const tr = ctx.row({symbol: 'HTCR', price: 2.6, gain_pct: 136.4, rvol: 4572.6, score: 5, full_match: true,
    pillars: {price: 'pass', gain: 'pass', rvol: 'pass', float: 'pass', catalyst: 'pass'}, float_basis: 'outstanding', float_display: 1.6e6,
    catalyst: {headline: 'Dow Gains 100 Points', source: 'Benzinga', published_at: new Date().toISOString(), url: 'https://x'},
    spread_pct: 0.38, spread_state: 'extended', quote_epoch: Date.now() / 1000, session: 'closed'}, Date.now());
  const all = flat(tr);
  assert.strictEqual(tr.dataset.score, '5');
  assert.deepStrictEqual(all.filter((n) => /rd-pill is-/.test(n.className)).map((n) => n.textContent), ['P', 'G', 'V', 'F', 'C']);
  assert.ok(all.some((n) => n.className === 'rd-cat-h' && n.textContent === 'Dow Gains 100 Points'));
  assert.ok(all.some((n) => n.textContent === '4.6Kx'), 'huge relative volume is abbreviated');
  assert.ok(all.some((n) => n.textContent === '5/5'));
});

test('a thin row with missing data still renders and never shows an unknown as a pass', () => {
  const ctx = make();
  const tr = ctx.row({symbol: 'ZZZ', price: null, gain_pct: null, rvol: null, score: 0, pillars: {}, catalyst: null}, Date.now());
  const pills = flat(tr).filter((n) => /rd-pill is-/.test(n.className));
  assert.strictEqual(pills.length, 5);
  assert.ok(pills.every((n) => n.className.includes('is-nodata')));
  assert.ok(flat(tr).some((n) => n.textContent === 'checking news…'));
});
