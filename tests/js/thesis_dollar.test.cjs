const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

test('The dollar marker follows market ticks and the modeled value through parity', () => {
  const paid = {}, received = {}, label = {}, style = {setProperty(k,v) { this[k] = v; }};
  const dollar = {dataset:{dollarFair:'200'}, style,
    querySelector: s => s === '[data-paid]' ? paid : s === '[data-received]' ? received : label};
  const quote = {textContent:'$150.00'};
  const chart = {dataset:{compare:'150'}, style, querySelector:()=>({}), querySelectorAll:()=>[]};
  const slot = {querySelector: s => s === '[data-compare]' ? chart : dollar};
  const root = {dataset:{},querySelectorAll:()=>[],querySelector:s=>({
    '#bd-slot':slot,'[data-live-price]':quote,'.tw-links':{addEventListener(){}}
  })[s]};
  class MutationObserver {
    constructor(fn){ this.fn = fn; }
    observe(node){ node.onUpdate = this.fn; }
  }
  const document = {querySelector:()=>root,addEventListener(){}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../static/js/thesis_workspace.js'),'utf8'),
    {document,window:{addEventListener(){}},location:{hash:''},MutationObserver});
  assert.equal(paid.textContent, '75¢');
  assert.equal(received.textContent, '$1.33');
  assert.equal(label.textContent, '25.0% discount');
  assert.ok(parseFloat(style['--paid']) < 50);
  quote.textContent = '$200.00';
  quote.onUpdate();
  assert.equal(paid.textContent, '$1.00');
  assert.equal(received.textContent, '$1.00');
  assert.equal(style['--paid'], '50%');
  dollar.dataset.dollarFair = '160';
  slot.onUpdate();
  assert.equal(paid.textContent, '$1.25');
  assert.equal(received.textContent, '$0.80');
  assert.equal(label.textContent, '25.0% premium');
  assert.ok(parseFloat(style['--paid']) > 50);
  quote.textContent = '$1,000.00';
  quote.onUpdate();
  assert.equal(paid.textContent, '$6.25');
  quote.textContent = '$20,000.00';
  quote.onUpdate();
  assert.equal(received.textContent, '<$0.01');
  quote.textContent = '—';
  quote.onUpdate();
  assert.equal(paid.textContent, '—');
  assert.equal(received.textContent, '—');
  assert.equal(dollar.dataset.side, 'missing');
});
