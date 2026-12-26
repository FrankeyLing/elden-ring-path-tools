import test from 'node:test';
import assert from 'node:assert/strict';
import {correctRewards} from './reward-names.mjs';

const before = {name: '甲', en: 'Armor'};
const after = {name: '轻甲', en: 'Light armor'};
const raw = {items: {armor: {aliases: ['轻甲', 'Light armor']}},
  sources: {drop: {rewards: [{...before, item: 'armor', param: 12}]}}};
const revision = {sourceId: 'drop', itemId: 'armor', param: 12, before, after};
const review = {schema: 'reward-names@1', sourceSha256: 'sample', corrections: [revision]};
const catalog = () => ({inputs: {'player-sources': 'sample'}, sources: [{
  sourceId: 'drop', action: '可掉落甲', finish: '核对甲', details: {
    rewards: [{itemId: 'armor', name: '甲', finish: '取得甲'}, {itemId: 'bow', name: '弓'}],
  },
}]});

test('a correction changes just one verified reward and the corresponding instructions', () => {
  const doc = catalog();
  correctRewards(doc, raw, review);
  const row = doc.sources[0];
  assert.equal(row.action, '可掉落轻甲');
  assert.equal(row.finish, '核对轻甲');
  assert.deepEqual(row.details.rewards, [{itemId: 'armor', ...after, finish: '取得轻甲'}, {itemId: 'bow', name: '弓'}]);
  assert.equal(raw.sources.drop.rewards[0].name, '甲');
});

test('a different input, source, parameter, original label or unknown alias stops assembly', () => {
  assert.throws(() => correctRewards(catalog(), raw, {...review, sourceSha256: 'other'}));
  for (const patch of [{sourceId: 'missing'}, {param: 13}, {before: after}, {after: {name: '刀', en: 'Knife'}}])
    assert.throws(() => correctRewards(catalog(), raw, {...review, corrections: [{...revision, ...patch}]}));
  assert.throws(() => correctRewards(catalog(), raw, {...review, corrections: [revision, revision]}));
});
