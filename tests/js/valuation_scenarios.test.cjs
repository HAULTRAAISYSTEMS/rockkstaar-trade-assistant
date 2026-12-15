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
  vm.runInNewContext(script, {document, clearTimeout, fetch: () => new Promise(() => {})});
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
  const target = {closest: q => q === '[data-ve-cases]' ? box : null, matches: q => q.startsWith('[data-ve-')};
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

test('Earnings scenario uses billions consistently and reset clears output', () => {
  const handlers = card(), output = {};
  const fields = Object.entries({growth:15, margin:12, pe:30, shares:4.15, rate:11}).map(([k,v]) => ({
    dataset:{v8Field:k}, validity:{valid:true}, value:v, defaultValue:'',
    get valueAsNumber() {return this.value === '' ? NaN : Number(this.value);}
  }));
  const box = {dataset:{sales:'103.57'},querySelectorAll:()=>fields,querySelector:()=>output};
  const target = {matches:q=>q.startsWith('[data-v8-'),closest:q=>q==='[data-v8-case]'?box:null};
  const fire = event => handlers[event].forEach(fn => fn({target}));
  fire('input');
  assert.match(output.textContent, /107[.,]24/);
  fields[4].value=20;
  fire('input');
  assert.match(output.textContent, /72[.,]62/);
  fire('click');
  assert.doesNotMatch(output.textContent, /72[.,]62/);
});

test('Only the latest response may paint either the decision or its methods', async () => {
  const events = {}, requests = [];
  const slot = {getAttribute: () => 'XYZ', addEventListener() {}, querySelector: () => null};
  const methods = {};
  const document = {
    getElementById: id => id === 'bd-slot' ? slot : methods, querySelector: () => null,
    addEventListener: (key, handler) => { events[key] = handler; }
  };
  const fetch = () => new Promise(resolve => requests.push(resolve));
  const script = fs.readFileSync(path.join(__dirname, '../../static/js/buy_decision.js'), 'utf8');
  vm.runInNewContext(script, {document, fetch, clearTimeout});
  events['tradestaar:intrinsic-ready']();
  for (const id of [1, 0]) {
    requests[id]({json: async () => ({ok: true, html:'decision'+id, methods_html:'methods'+id})});
    await new Promise(resolve => setImmediate(resolve));
  }
  assert.equal(slot.innerHTML,'decision1');
  assert.equal(methods.innerHTML,'methods1');
});
