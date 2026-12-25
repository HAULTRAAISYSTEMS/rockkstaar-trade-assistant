// "What it does" beside the company name: shows only profile text, hides when none, expands to the full profile.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const src = fs.readFileSync(path.join(__dirname, '../../static/js/research_workbench.js'), 'utf8');
const a = src.indexOf('function whatItDoes(p)');
const b = src.indexOf('\n', src.indexOf('function whatItDoesInner(p)'));
assert.ok(a > 0 && b > a, 'whatItDoes not found');

function setup(snapshot) {
  const mk = () => ({hidden: true, textContent: '', onclick: null, attrs: {}, classList: {toggle() {}}, setAttribute(k, v) { this.attrs[k] = v; }});
  const els = {'lab-what': mk(), 'lab-what-text': mk(), 'lab-what-more': mk()};
  const ctx = {$: (id) => els[id], value: () => snapshot};
  vm.createContext(ctx);
  vm.runInContext(src.slice(a, b) + '\nthis.whatItDoes = whatItDoes;', ctx);
  return {ctx, els};
}

test('shows the profile summary and hides the toggle when there is nothing more', () => {
  const s = 'Ciena provides networking equipment and software.';
  const {ctx, els} = setup({business: {description: s}});
  ctx.whatItDoes({description: s});
  assert.strictEqual(els['lab-what'].hidden, false);
  assert.strictEqual(els['lab-what-text'].textContent, s);
  assert.strictEqual(els['lab-what-more'].hidden, true);
});

test('offers Read more when the full profile is longer, and expands then collapses', () => {
  const s = 'Ciena provides networking equipment.';
  const full = s + ' It sells optical transport, routing and automation software to service providers, cloud companies and governments worldwide.';
  const {ctx, els} = setup({business: {description: s}});
  ctx.whatItDoes({description: full});
  assert.strictEqual(els['lab-what-more'].hidden, false);
  els['lab-what-more'].onclick();
  assert.strictEqual(els['lab-what-text'].textContent, full);
  assert.strictEqual(els['lab-what-more'].attrs['aria-expanded'], 'true');
  els['lab-what-more'].onclick();
  assert.strictEqual(els['lab-what-text'].textContent, s);
});

test('with no description the block stays hidden and nothing is invented', () => {
  const {ctx, els} = setup({business: {description: null}});
  ctx.whatItDoes({description: ''});
  assert.strictEqual(els['lab-what'].hidden, true);
  assert.strictEqual(els['lab-what-text'].textContent, '');
});
