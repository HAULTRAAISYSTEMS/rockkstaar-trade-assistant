const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function card() {
  const handlers = {};
  const slot = {
    getAttribute: () => 'EXAMPLE',
    addEventListener(name, fn) { (handlers[name] ??= []).push(fn); }
  };
  const document = {getElementById: () => slot, querySelector: () => null, addEventListener() {}};
  const script = fs.readFileSync(path.join(__dirname, '../../static/js/buy_decision.js'), 'utf8');
  vm.runInNewContext(script, {document, fetch: () => new Promise(() => {})});
  return handlers;
}

test('Changing scenario probabilities validates the total and reset restores model weights', () => {
  const handlers = card();
  const fields = [40, 80, 200].map((v, i) => ({
    dataset: {veValue: String(v)}, value: [40, 40, 20][i], defaultValue: [25, 50, 25][i],
    get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); }
  }));
  const result = {};
  const box = {querySelectorAll: () => fields, querySelector: () => result};
  const target = {closest: q => q === '[data-ve-cases]' ? box : null, matches: () => true};
  const send = event => handlers[event].forEach(fn => fn({target}));
  send('input');
  assert.match(result.textContent, /88[.,]00/);
  for (const invalid of ['', -1, 101, 30]) {
    fields[0].value = invalid;
    send('input');
    assert.match(result.textContent, /total 100%/);
  }
  send('click');
  assert.match(result.textContent, /100[.,]00/);
});

test('Segment option fields send percentage points as probabilities, including 1%', async () => {
  let submit, payload;
  const rows = ['', '0', '1', '25', '100'].map(p => ({
    querySelector(selector) {
      return {value: selector.includes('probability') ? p : selector.includes('name') ? 'New activity ' + p : '5'};
    }
  }));
  const form = {
    querySelectorAll(q) { return q === '.sotp-opt' ? rows : []; },
    addEventListener(event, cb) { if (event === 'submit') submit = cb; },
    querySelector() { return null; }
  };
  const slot = {getAttribute: () => 'ABC', querySelector: () => form};
  const document = {getElementById: () => slot, querySelector: () => null};
  const fetch = async (url, options) => {
    if (options.body) payload = JSON.parse(options.body);
    return {ok: true, json: async () => ({ok: !options.body, html: ''})};
  };
  const source = fs.readFileSync(path.join(__dirname, '../../static/js/sotp.js'), 'utf8');
  vm.runInNewContext(source, {document, fetch, window: {}});
  await new Promise(resolve => setImmediate(resolve));
  submit({preventDefault() {}});
  assert.deepEqual(payload.options.map(row => row.probability), [null, 0, .01, .25, 1]);
});
