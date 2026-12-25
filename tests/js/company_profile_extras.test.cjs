const test = require('node:test');
const assert = require('node:assert/strict');
const x = require('../../static/js/company_profile_extras.js');

const mix = (over = {}) => ({available: true, pending: false, form: '10-K', filed: '2026-12-10', source: 'https://www.sec.gov/doc',
  axes: [{axis: 'Geography', period_end: '2026-10-31', total: 1000, members: [{name: 'US', value: 600, share: 0.6, yoy: 0.1}, {name: 'All other', value: 400, share: 0.4, yoy: null}]},
         {axis: 'Segments', period_end: '2026-10-31', total: 1000, members: [{name: 'Optical <b>', value: 1000, share: 1, yoy: -0.05}]}], ...over});

test('facts show only stated items and link only to sec.gov', () => {
  const h = x.factsHTML({available: true, exchange: 'NYSE', headquarters: null, fiscal_year_end: 'Oct 31', source: 'https://www.sec.gov/a'});
  assert.match(h, /Listed on/); assert.match(h, /Oct 31/); assert.doesNotMatch(h, /Headquarters/);
  assert.match(h, /SEC record/);
  assert.doesNotMatch(x.factsHTML({available: true, exchange: 'NYSE', source: 'https://evil.example/'}), /href/);
  assert.equal(x.factsHTML({available: false}), '');
});

test('revenue mix lists Segments first, escapes names and shows share, amount and year over year', () => {
  const h = x.mixHTML(mix(), '', 0, 8);
  assert.ok(h.indexOf('Segments') < h.indexOf('Geography'));
  assert.match(h, /Optical &lt;b&gt;/); assert.doesNotMatch(h, /Optical <b>/);
  assert.match(h, /100%/); assert.match(h, /\$1\.00B|\$1,000/); assert.match(h, /-5% yr\/yr/);
  assert.match(h, /adds up to reported revenue|add up to reported revenue/);
});

test('switching the breakdown shows that breakdown', () => {
  const h = x.mixHTML(mix(), 'Geography', 0, 8);
  assert.match(h, /US/); assert.match(h, /60%/); assert.match(h, /All other/);
});

test('pending, unavailable and non-sec links are handled honestly', () => {
  assert.match(x.mixHTML({pending: true, axes: []}, '', 1, 8), /Reading the latest annual report/);
  assert.match(x.mixHTML({pending: true, axes: []}, '', 8, 8), /Still reading/);
  assert.match(x.mixHTML({available: false, note: 'No breakdown.'}, '', 0, 8), /No breakdown\./);
  assert.doesNotMatch(x.mixHTML(mix({source: 'https://evil.example/'}), '', 0, 8), /Open the filing/);
  assert.equal(x.mixHTML(null, '', 0, 8), '');
});
