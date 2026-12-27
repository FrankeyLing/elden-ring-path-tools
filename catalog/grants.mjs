import assert from 'node:assert/strict';
import {recordId} from '@elden-ring-path/program/catalog';

// A single pickup can issue consecutive guaranteed lots. Every flag belongs to the entire pickup.
// 一次拾取可连续发放多行必得奖励。每个标志都归到这一次拾取。
function bindAction(source, actions, action, {byFlag, byClaim, byRow}) {
  const {kind, flags, rows, items, claimId, aliases} = action;
  const id = source.sourceId;
  const positive = n => Number.isSafeInteger(n) && n > 0;
  assert(items.length && rows.length === items.length && rows.every(positive) && new Set(rows).size === rows.length, id);
  assert(Array.isArray(flags) && flags.every(positive) && new Set(flags).size === flags.length, id);
  if (kind === 'gesture') assert(!flags.length && rows.length === 1, id);
  else {
    assert(kind === 'lot' && (flags.length === 1 || flags.length === rows.length), id);
    if (flags.length > 1) {
      assert(source.method === '固定拾取' && actions.length === 1 && source.sites.length, id);
      assert.deepEqual(items, source.items, id);
      assert.equal(Math.max(...rows) - Math.min(...rows), rows.length - 1, id);
      assert(source.details.rewards.every(reward => reward.rate === undefined), id);
    }
  }
  assert(typeof claimId === 'string' && claimId && Array.isArray(aliases), id);
  if (claimId.startsWith('collection:')) assert(flags.length === 1 && claimId === 'collection:' + flags[0], id);
  const events = (flags.length ? flags : rows).map(n => kind + ':' + n);
  const group = {events: [...events].sort(), aliases};
  if (flags.length > 1) group.items = new Map(flags.map((flag, i) => [flag, items[i]]));
  if (byClaim.has(claimId)) assert.deepEqual(byClaim.get(claimId), group, id);
  byClaim.set(claimId, group);
  for (const event of events) {
    assert.equal(byFlag.get(event) ?? claimId, claimId, id);
    byFlag.set(event, claimId);
  }
  for (const [i, row] of rows.entries()) {
    const key = kind + ':' + row;
    const reward = {item: items[i], event: events[i] ?? events[0]};
    if (byRow.has(key)) assert.deepEqual(byRow.get(key), reward, id);
    byRow.set(key, reward);
  }
}

// Claim identity follows the actual reward flag. Different ways to reach it keep their own bookmarks.
// 同一个奖励标志只登记一次领取。通向奖励的各个地点保留各自的书签。
export function applySharedGrants(document, review) {
  assert.equal(review.schema, 'shared-grants@1');
  assert.equal(review.sourceSha256, document.inputs['player-sources']);
  assert.match(review.evidenceSha256, /^[a-f0-9]{64}$/);
  const sources = new Map(document.sources.map(source => [source.sourceId, source]));
  const index = {byFlag: new Map(), byClaim: new Map(), byRow: new Map()};
  const changes = new Map(), expected = new Map();
  for (const [id, {sites, actions}] of Object.entries(review.entries)) {
    const source = sources.get(id);
    assert(source && source.details.mode === 'group', id);
    assert.deepEqual(sites, source.sites.map(site => site.siteId), id);
    assert.deepEqual(actions.flatMap(row => row.items).sort(), [...source.items].sort(), id);
    const keys = new Map();
    for (const action of actions) {
      bindAction(source, actions, action, index);
      const {items, claimId, aliases} = action;
      for (const alias of aliases) {
        assert.equal(expected.get(alias)?.[0] ?? claimId, claimId, alias);
        expected.set(alias, [claimId]);
      }
      for (const item of items) {
        keys.set(item, claimId);
        for (const site of sites.length ? source.sites : [undefined]) {
          const old = recordId(source, item, site);
          if (old === claimId) continue;
          if (!changes.has(old)) changes.set(old, new Set());
          changes.get(old).add(claimId);
        }
      }
    }
    // Existing per-reward keys already separate claims within a group. Only split the remaining bundle.
    // 已有领取键的奖励本来就单独登记。只检查余下的奖励是否需要拆开。
    const additions = new Set();
    for (const reward of source.details.rewards) {
      const key = keys.get(reward.itemId);
      assert(key && (reward.sharedId === undefined || reward.sharedId === key), id);
      if (!reward.sharedId) additions.add(key);
      reward.sharedId = key;
    }
    if (additions.size > 1) source.details.mode = 'item';
  }
  for (const [key, targets] of Object.entries(review.split)) {
    assert(!expected.has(key) && targets.length > 1, key);
    expected.set(key, targets);
  }
  assert.equal(changes.size, expected.size);
  for (const [key, targets] of expected) {
    assert.equal(targets.length, changes.get(key)?.size, key);
    assert.deepEqual(new Set(targets), changes.get(key), key);
  }
  document.previousClaims = Object.fromEntries(expected);
}
