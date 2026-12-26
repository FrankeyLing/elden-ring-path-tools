import assert from 'node:assert/strict';

// The name on a drop must agree with its parameter, including variants of the same item.
// 按掉落表中的参数号核对奖励名称，同一物品的不同款式也须分开。
export function correctRewards(catalog, raw, review) {
  assert.equal(review.schema, 'reward-names@1');
  assert.equal(review.sourceSha256, catalog.inputs['player-sources']);
  assert(review.corrections.length);
  const sources = new Map(catalog.sources.map(row => [row.sourceId, row]));
  for (const {sourceId, itemId, param, before, after} of review.corrections) {
    const source = sources.get(sourceId);
    const rows = raw.sources[sourceId]?.rewards.filter(r => r.item === itemId && r.param === param);
    assert(source && rows?.length === 1 && Number.isSafeInteger(param), sourceId);
    assert.deepEqual({name: rows[0].name, en: rows[0].en}, before);
    const matches = source.details.rewards.filter(r => r.itemId === itemId && r.name === before.name);
    assert.equal(matches.length, 1, sourceId);
    assert(after.name !== before.name && [after.name, after.en].every(v => raw.items[itemId].aliases.includes(v)));
    const reward = matches[0];
    const rename = text => text.replaceAll(before.name, after.name);
    source.action = rename(source.action);
    source.finish = rename(source.finish);
    if (reward.finish) reward.finish = rename(reward.finish);
    reward.name = after.name;
    reward.en = after.en;
  }
}
