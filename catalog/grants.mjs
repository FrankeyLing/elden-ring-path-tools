import assert from 'node:assert/strict';
import {recordId} from '@elden-ring-path/program/catalog';

// Claim identity follows the actual reward flag. Different ways to reach it keep their own bookmarks.
// 同一个奖励标志只登记一次领取。通向奖励的各个地点保留各自的书签。
export function applySharedGrants(document, review) {
  assert.equal(review.schema, 'shared-grants@1');
  assert.equal(review.sourceSha256, document.inputs['player-sources']);
  assert.match(review.evidenceSha256, /^[a-f0-9]{64}$/);
  const sources = new Map(document.sources.map(source => [source.sourceId, source]));
  const byFlag = new Map(), byClaim = new Map(), changes = new Map(), expected = new Map();
  for (const [id, {sites, actions}] of Object.entries(review.entries)) {
    const source = sources.get(id);
    assert(source && source.details.mode === 'group', id);
    assert.deepEqual(sites, source.sites.map(site => site.siteId), id);
    assert.deepEqual(actions.flatMap(row => row.items).sort(), [...source.items].sort(), id);
    const keys = new Map();
    for (const {kind, flags, rows, items, claimId, aliases} of actions) {
      assert(items.length && rows.length === items.length && rows.every(Number.isSafeInteger), id);
      assert(kind === 'lot' ? flags.length === 1 && Number.isSafeInteger(flags[0]) && flags[0] > 0 :
        kind === 'gesture' && !flags.length && rows.length === 1, id);
      const event = kind + ':' + (flags[0] ?? rows[0]);
      assert.equal(byFlag.get(event) ?? claimId, claimId, id);
      assert.equal(byClaim.get(claimId) ?? event, event, id);
      byFlag.set(event, claimId);
      byClaim.set(claimId, event);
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
    if (new Set(keys.values()).size > 1) source.details.mode = 'item';
    for (const reward of source.details.rewards) {
      assert(!reward.sharedId && keys.has(reward.itemId), id);
      reward.sharedId = keys.get(reward.itemId);
    }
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
