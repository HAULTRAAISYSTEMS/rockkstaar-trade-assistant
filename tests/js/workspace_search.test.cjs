const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const source = fs.readFileSync('static/js/workspace.js', 'utf8');
const toolMatches = new Function(source.match(/function toolMatches[\s\S]*?\n  }\n/)[0] + '; return toolMatches;')();
const tool = (title, text) => ({children: [{textContent: title}, {textContent: text}], textContent: title + text});

test('A ticker is not mistaken for a tool name hidden inside joined words', () => {
  const roadmap = tool('Millionaire Roadmap', 'Plan milestones and simulate growth');
  assert.equal(toolMatches(roadmap, 'app'), false);          // "RoadmapPlan" used to contain "app"
  assert.equal(toolMatches(roadmap, 'road'), true);
  assert.equal(toolMatches(roadmap, 'plan'), true);
  assert.equal(toolMatches(roadmap, 'millionaire roadmap'), true);
});

test('A slow company lookup cannot freeze the search box: it times out and Enter stops waiting', () => {
  assert.match(source, /setTimeout\(\(\) => \{ lookupTimedOut = true; request\.abort\(\); \}, 6000\)/);
  assert.match(source, /clearTimeout\(giveUp\)/);
  assert.match(source, /enterTimer = setTimeout\(\(\) => \{ if \(enterWaiting && dialog\.open\)[^}]*links\(\)\[0\]\?\.click\(\)/);
  assert.match(source, /enterWaiting = false; clearTimeout\(enterTimer\)/);
});
