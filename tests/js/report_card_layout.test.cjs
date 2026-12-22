const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function render(card) {
  const node = {innerHTML: '', querySelector() { return null; }, querySelectorAll() { return []; }};
  const window = {};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../static/js/report_card.js'), 'utf8'), {
    window, localStorage: {getItem: () => null, setItem() {}},
    fetch: () => new Promise(() => {}),       // the price zone never answers: only the first paint is under test
  });
  window.renderReportCard(node, card, 'LHX');
  return node.innerHTML;
}

const check = (label, tone, points, value) => ({key: label, label, tone, points, available: true, text: label + ' detail', value, used: 'FY2025'});
const base = () => ({
  available: true, headline: 'x', grade: {available: true, letter: 'D', text: 'Weak', score_fmt: '50', used: 4, of: 4},
  growth: {}, labels: {}, learn: {}, flags: [], dots: {}, shares: {available: false},
  checks: [check('Current ratio', 'bad', 0, '1.19'), check('Debt-to-equity', 'good', 2, '0.53'),
           check('ROIC', 'bad', 0, '5.3%'), check('Share count', 'good', 2, '-1.2%'),
           {key: 'capex', label: 'CapEx', available: false, text: '', value: 'N/A'}],
});

test('checks show a tally and a strip, failures first, passes folded away', () => {
  const html = render(base());
  assert.match(html, /rc-strip/);
  assert.equal((html.match(/class="s (good|bad|mid|na)"/g) || []).length, 5);
  assert.match(html, /2 fail/); assert.match(html, /2 pass/); assert.match(html, /1 not available/);
  const attention = html.indexOf('Needs attention'), passing = html.indexOf('2 passing');
  assert.ok(attention > -1 && passing > attention, 'failures come before the folded passes');
  assert.ok(html.indexOf('<b>Current ratio</b>') < passing && html.indexOf('<b>Debt-to-equity</b>') > passing);
  assert.doesNotMatch(html, /<details class="rc-group is-pass" open>/);
});

test('every check is one summary line with its detail behind it', () => {
  const html = render(base());
  assert.equal((html.match(/<summary><i/g) || []).length, 5);
  assert.match(html, /<div class="rc-check-more"><p>Current ratio detail<\/p>/);
});

test('research-only quadrant marks the quality row, a dashed price hint, and the price ruler', () => {
  const card = base();
  card.quadrant = {available: true, title: 'Valuation research only', tone: 'wait', quality: 'weak', price: 'unclear',
    price_hint: 'high', text: 't', confidence: null,
    ruler: {price: 272, fair: 200, good: 150, where: 'high', verified: false, margin_fmt: '25%',
            price_fmt: '$272.00', fair_fmt: '$200.00', good_fmt: '$150.00', gap_fmt: '36% above fair value'}};
  const html = render(card);
  assert.match(html, /class="rc-ruler is-research where-high"/);
  assert.match(html, /Good price<\/em><u>\$150.00/); assert.match(html, /Fair value<\/em><u>\$200.00/); assert.match(html, /Today<\/em><u>\$272.00/);
  assert.match(html, /36% above fair value/);
  assert.match(html, /not a verified buy price/i);
  assert.equal((html.match(/is-hint q-weak-high/g) || []).length, 1);
  assert.doesNotMatch(html, /is-here/);
});

test('a verified quadrant keeps its solid marker and says the good price is the entry ceiling', () => {
  const card = base();
  card.quadrant = {available: true, title: 'Great company at a good price', tone: 'best', quality: 'great', price: 'good', text: 't',
    confidence: null, ruler: {price: 100, fair: 200, good: 120, where: 'good', verified: true, margin_fmt: '25%',
      price_fmt: '$100.00', fair_fmt: '$200.00', good_fmt: '$120.00', gap_fmt: '50% below fair value'}};
  const html = render(card);
  assert.match(html, /class="cell is-here q-great-good"/);
  assert.match(html, /rc-ruler is-verified where-good/);
  assert.match(html, /verified entry ceiling/);
});

test('with no fair value the card says so instead of drawing a ruler', () => {
  const card = base();
  card.quadrant = {available: true, title: 'Valuation research only', tone: 'wait', quality: 'weak', price: 'unclear', text: 't', confidence: null};
  const html = render(card);
  assert.match(html, /No fair value yet/);
  assert.doesNotMatch(html, /class="rc-ruler /);
});

test('ruler labels never collide: stacked in flow, edge labels hang inward, note is not absolutely placed', () => {
  const html = render({...base(), quadrant: {available: true, quality: 'weak', price: 'unclear', price_hint: 'high', title: 'Valuation research only', tone: 'mid', text: 't',
    ruler: {price: 612, fair: 238.34, good: 178.76, where: 'high', verified: false, margin_fmt: '25%', price_fmt: '$612.00', fair_fmt: '$238.34', good_fmt: '$178.76', gap_fmt: '157% above fair value'}}});
  assert.match(html, /class="rc-ruler-stage" style="--lift:1"/);       // good and fair are close: fair label lifts
  assert.match(html, /class="tick edge-l"[^>]*><em>Good price/);          // left-edge label hangs inward
  assert.match(html, /class="pin edge-r"[^>]*><em>Today/);                // right-edge pin hangs inward
  const css = fs.readFileSync(path.join(__dirname, '../../static/css/report_card.css'), 'utf8');
  const note = css.match(/\.rc-ruler-note \{[^}]*\}/)[0];
  assert.doesNotMatch(note, /position:\s*absolute/);
  assert.match(css, /\.rc-ruler-stage \{[^}]*padding: calc\(2\.9rem/);
});

test('ruler in the middle needs no edge alignment and no lift when levels are far apart', () => {
  const html = render({...base(), quadrant: {available: true, quality: 'great', price: 'fair', title: 'x', tone: 'good', text: 't',
    ruler: {price: 200, fair: 200, good: 100, where: 'fair', verified: true, margin_fmt: '25%', price_fmt: '$200', fair_fmt: '$200', good_fmt: '$100', gap_fmt: 'at fair value'}}});
  assert.match(html, /rc-ruler-stage" style="--lift:0"/);
  assert.match(html, /class="pin"/);
});
