const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(require.resolve('../../static/js/buy_decision.js'), 'utf8');

async function load(responses) {
  const requests = [], title = {}, message = {}, retry = {
    addEventListener() {}, parentNode: {insertAdjacentHTML() {}}
  };
  const slot = {
    getAttribute: () => 'STRL', addEventListener() {},
    querySelector: q => ({h2: title, p: message, '[data-retry]': retry})[q]
  };
  const document = {
    getElementById: id => id === 'bd-slot' ? slot : null,
    addEventListener() {}, querySelector: () => null
  };
  const fetch = async url => {
    requests.push(url);
    const r = responses.shift();
    if (r instanceof Error) throw r;
    return {status: r.status || 200, ok: !r.status, json: async () => r};
  };
  vm.runInNewContext(script, {document, fetch, clearTimeout, setTimeout: fn => fn()});
  await new Promise(resolve => setImmediate(resolve));
  return {slot, title, message, requests};
}

test('STRL retries one transient failure and shows the recovered overview', async () => {
  const r = await load([new Error('dropped connection'), {ok: true, html: 'Overview'}]);
  assert.deepEqual(r.requests, Array(2).fill('/api/thesis/decision/STRL?attempt=0'));
  assert.equal(r.slot.innerHTML, 'Overview');
});

test('persistent failure permits a dated research estimate and never an entry', async () => {
  const snapshot = {ok: true, value: 123, financial_current: true, financials_as_of: '2026-09-30',
    ladder: [{price: 98.40}], can_alert: true};
  for (const changes of [{}, {financial_current: false}, {hypothetical: true}, {value: null}, {estimate_source: 'P/E'}]) {
    const r = await load([{status: 500}, {status: 503}, {...snapshot, ...changes}]);
    assert.equal(r.requests.length, 3);
    assert.equal(r.requests[2], '/api/wealth/intrinsic/STRL/dollar-value');
    assert.match(r.message.textContent, /Entry prices are withheld/);
    assert.doesNotMatch(r.slot.innerHTML, /data-bd-alert/);
    if (Object.keys(changes).length) assert.doesNotMatch(r.message.textContent, /Saved estimate/);
    else {
      assert.match(r.title.textContent, /Research only/);
      assert.match(r.message.textContent, /\$123.00.*2026-09-30/);
    }
  }
});

test('expired sessions ask for sign-in without querying any saved data', async () => {
  const r = await load([{status: 401}]);
  assert.equal(r.requests.length, 1);
  assert.match(r.message.textContent, /sign in again/);
});
