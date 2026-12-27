import assert from 'node:assert/strict';
import {readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {parseArgs} from 'node:util';
import {createCatalog} from '@elden-ring-path/program/catalog';
import {digest} from '@elden-ring-path/program/release';
import {applySharedGrants} from './grants.mjs';
import {applyGraceNotes} from './grace-notes.mjs';
import {readCategories} from './category.mjs';
import {correctRewards} from './reward-names.mjs';
import {applyConsequences, attachDetails} from './details.mjs';

const reviews = ['shared-grants', 'grace-notes', 'consequences', 'categories', 'reward-names'];
const fields = ['evidence', 'geometry', ...reviews.flatMap(key => [key, key + '-hash'])];
const {positionals, values: options} = parseArgs({
  allowPositionals: true, options: Object.fromEntries(fields.map(key => [key, {type: 'string'}])),
});
const [root, output] = positionals;
assert(root && output && positionals.length === 2, 'expected frozen data directory and new catalog path');
assert.equal(options.evidence !== undefined, options.geometry !== undefined, 'incomplete review');
for (const key of reviews) {
  assert.equal(options[key] !== undefined, options[key + '-hash'] !== undefined, 'incomplete review: ' + key);
  assert(options[key] === undefined || options.evidence, 'review requires verified selection: ' + key);
}
async function review(key) {
  const bytes = await readFile(options[key]);
  assert.equal(await digest(bytes), options[key + '-hash'], 'review digest: ' + key);
  return JSON.parse(bytes);
}
const inputs = {};
async function read(stem) {
  const bytes = await readFile(join(root, stem + '.json'));
  inputs[stem] = await digest(bytes);
  return JSON.parse(bytes);
}
const guide = await read('player-guide');
const raw = await read('player-sources');
const walks = await read('walk-index');
assert.equal(guide.snapshotId, raw.snapshotId);
assert.equal(guide.snapshotId, walks.snapshotId);
assert.equal(guide.activationSequence, raw.activationSequence);
assert.equal(guide.rulesVersion, raw.rulesVersion);
assert.equal(raw.sourceCount, Object.keys(raw.sources).length);

function position(layer, x, y) {
  const [file, width, height, dx, dy] = guide.assets[layer];
  // This rectangle was shifted when the underground images were stitched.
  // 地下底图拼合时，这块区域沿纵向移动了一个地块。
  if (layer === 'M01' && width === 6400 && height === 6912 && dx === -512 && dy === -2048 &&
      file.endsWith('underworld-readable-atlas/underground-native-runtime.webp') &&
      x >= 1650 && x <= 2850 && y >= 4050 && y <= 4990) y += 512;
  assert(x + dx >= 0 && y + dy >= 0 && x + dx <= width && y + dy <= height, layer + ': coordinate');
  return {layer, point: [x + dx, y + dy]};
}

const graces = Object.entries(guide.graces).map(([id, [name, area, en, point]]) =>
  ({id, area, name, en, kind: 'grace', aliases: [], position: point ? position(...point) : null}));
const items = Object.entries(raw.items).map(([id, {name, en, kind, aliases, sources}]) => {
  for (const key of sources) assert(raw.sources[key]?.rewards.some(r => r.item === id), key + ': missing grant');
  return {id, name, en, kind, aliases};
});
const seen = new Set();
const reasons = new Map();
function skip(reason) {
  reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
  return null;
}

function accessFor(siteId) {
  if (Object.hasOwn(walks.archivedPlacements, siteId)) return skip('archived');
  if (Object.hasOwn(walks.spawnReviews, siteId)) return skip('spawn');
  const levels = ['sites', 'partialSites', 'onSite', 'blocked'].filter(k => Object.hasOwn(walks[k], siteId));
  assert.equal(levels.length, 1, siteId);
  if (levels[0] === 'blocked') return skip('blocked');
  if (levels[0] === 'onSite') return {routeId: null, meters: 0, origin: walks.onSite[siteId], level: 'here'};
  const partial = levels[0] === 'partialSites';
  const routeId = walks[levels[0]][siteId];
  const [origin, meters] = (partial ? walks.partialRoutes : walks.routes)[routeId];
  const level = partial ? walks.transfer[routeId] : 'walk';
  if (partial && level !== 'recorded') return skip(level);
  return {routeId, origin, meters, level};
}

const sources = [];
for (const [sourceId, row] of Object.entries(raw.sources)) {
  const grants = [...new Set(row.rewards.map(reward => reward.item))].filter(item => {
    assert(raw.items[item].sources.includes(sourceId), sourceId + ': missing item');
    return !raw.sameAction[item]?.[sourceId];
  });
  const sites = [];
  for (const siteId of row.sites) {
    assert(!seen.has(siteId), siteId);
    seen.add(siteId);
    const site = raw.sites[siteId];
    const xy = site.caravanPixel ?? site.patrolPixel ?? site.pixel;
    const point = position(site.panel, ...xy);
    const access = accessFor(siteId);
    if (!access) continue;
    const claimId = row.sharedStock ? 'stock:' + row.sharedStock.flag : sourceId + ':' + siteId;
    sites.push({siteId, claimId, name: site.name, area: site.area, position: point, access});
  }
  if (['alias', 'unverified'].includes(row.status) || !grants.length || (row.sites.length && !sites.length)) continue;
  assert(!row.status || row.status === 'conditional', sourceId + ': unknown status');
  sources.push({sourceId, items: grants, method: row.kind, title: row.title, action: row.action, finish: row.finish,
    requirements: row.requirements, sites, taskClaimId: sites.length ? null : sourceId});
}
assert.equal(seen.size, Object.keys(raw.sites).length);
const document = {format: 1, audience: 'internal', snapshotId: guide.snapshotId, rulesVersion: guide.rulesVersion,
  inputs, items, graces, sources, withdrawn: raw.retiredSites};
if (options.evidence !== undefined) {
  const ledger = await selectVerified(document, options.evidence, options.geometry);
  await attachDetails(document, raw, guide, ledger);
  if (options['grace-notes'] !== undefined) applyGraceNotes(document, await review('grace-notes'));
  for (const item of items) {
    const sequence = raw.items[item.id].sequence;
    if (sequence) item.sequence = sequence.map(({source, action}) => ({source, action}));
  }
  if (options.consequences !== undefined) applyConsequences(document, await review('consequences'));
  if (options['shared-grants'] !== undefined) applySharedGrants(document, await review('shared-grants'));
  // Preserve the source's reviewed scene groups without deriving them from map pixels.
  // 沿用原始表核定的场景分组，地图像素重合时也不能自行合并。
  for (const source of document.sources) {
    for (const site of source.sites) {
      const group = raw.sites[site.siteId].sameSpot;
      if (group !== undefined) site.sameSpot = group;
    }
  }
  if (options['reward-names'] !== undefined) correctRewards(document, raw, await review('reward-names'));
  if (options.categories !== undefined) {
    const verified = await readCategories(options.categories, options['categories-hash'], raw, inputs['player-sources']);
    for (const item of items) if (verified.has(item.id)) item.category = verified.get(item.id);
  }
}
const catalog = createCatalog(document, guide.snapshotId, 'internal');
const bytes = Buffer.from(JSON.stringify(document));
await writeFile(output, bytes, {flag: 'wx'});
console.log(JSON.stringify({sha256: await digest(bytes), bytes: bytes.length, items: items.length,
  withoutSource: items.filter(item => !catalog.sources(item.id).length).map(item => item.id),
  sources: document.sources.length, sitesChecked: seen.size, excludedSites: Object.fromEntries(reasons),
  sites: document.sources.reduce((n, row) => n + row.sites.length, 0), graces: graces.length}, null, 2));

async function selectVerified(full, directory, geometry) {
  const summary = await readFile(join(directory, 'summary.json'));
  const audit = JSON.parse(summary);
  async function verified(name) {
    const bytes = await readFile(join(directory, name));
    assert.equal(await digest(bytes), audit.reports[name], name);
    return bytes;
  }
  const subset = JSON.parse(await verified('structural.json'));
  const methods = JSON.parse(await verified('items.json'));
  const rows = (await verified('sources.jsonl')).toString('utf8').trimEnd().split('\n').map(line => JSON.parse(line));
  const ledger = new Map(rows.map(row => [row.sourceId, row]));
  const catalogSha256 = await digest(Buffer.from(JSON.stringify(full)));
  const ids = full.items.map(item => item.id).sort();
  const keysDigest = await digest(Buffer.from(ids.join('\n') + '\n'));
  const map = await readFile(join(geometry, 'summary.json'));
  const report = JSON.parse(map);
  assert.equal(report.catalogSha256, catalogSha256);
  assert.equal(report.snapshotId, full.snapshotId);
  assert.equal(report.rejected, 0);
  assert.equal(audit.inputs.geometry, await digest(map));
  for (const field of ['snapshotId', 'format', 'rulesVersion']) {
    assert.equal(subset[field], full[field], field);
    assert.equal(audit[field], full[field], field);
  }
  for (const review of [audit, subset]) {
    assert.equal(review.catalogSha256, catalogSha256);
    assert.equal(review.keysDigest, keysDigest);
  }
  assert.equal(subset.audience, 'internal');
  assert.equal(subset.releaseAllowed, false);
  assert.equal(audit.inputs.catalog, catalogSha256);
  for (const [name, hash] of Object.entries(full.inputs)) assert.equal(audit.inputs[name], hash, name);
  assert.deepEqual(Object.keys(methods).sort(), ids);
  assert.equal(audit.items, ids.length);
  assert.equal(audit.catalogSources, full.sources.length);
  assert.equal(audit.sources, rows.length);
  assert.equal(ledger.size, rows.length);
  assert.deepEqual([...ledger.keys()].sort(), Object.keys(raw.sources).sort());

  const expected = new Map();
  for (const {id, name, kind} of full.items) {
    const item = methods[id];
    assert(item.name === name && item.kind === kind, id);
    for (const row of item.methods) {
      const key = row.sourceId + '/' + id;
      assert(!expected.has(key) && typeof row.eligible === 'boolean', key);
      if (row.eligible) assert(row.proofs.length && !row.problems.length && !row.unmet.length, key);
      expected.set(key, row);
    }
  }
  assert.equal(expected.size, audit.auditRows);
  const selected = [];
  const names = new Map(full.items.map(item => [item.id, item.name]));
  for (const source of full.sources) {
    const sid = source.sourceId;
    const picks = subset.sources[sid] ?? [];
    const approved = ledger.get(sid);
    assert(approved.kind === source.method && approved.withheld === null, sid);
    const awards = new Set();
    for (const id of source.items) {
      const key = sid + '/' + id;
      const row = expected.get(key);
      const claims = picks.filter(pick => pick.items.includes(id));
      const count = claims.length;
      assert(row && row.eligible === (count > 0) && row.structuralChoices === count, key);
      if (row.eligible) {
        const expectedSites = row.eligibleSites ?? approved.sites.map(place => place.siteId);
        assert.deepEqual(claims.map(place => place.siteId).sort(), [...expectedSites].sort(), key);
      }
      if (count) awards.add(id);
      expected.delete(key);
    }
    if (!picks.length) continue;
    const byId = new Map(picks.map(pick => [pick.siteId, pick]));
    assert.equal(byId.size, picks.length, sid);
    const sites = source.sites.filter(site => byId.has(site.siteId));
    const choices = source.taskClaimId ? [{siteId: null, claimId: source.taskClaimId}] : sites;
    assert.equal(choices.length, picks.length, sid);
    const checked = new Map(approved.sites.map(site => [site.siteId, site]));
    for (const site of choices) {
      const pick = byId.get(site.siteId);
      const proof = checked.get(site.siteId);
      assert(proof && proof.claimId === site.claimId && proof.routeId === pick.routeId, sid);
      assert.equal(pick.routeId, site.access?.routeId ?? null, sid);
      assert(pick.items.length && new Set(pick.items).size === pick.items.length &&
        pick.items.every(id => awards.has(id)), sid);
      if (site.siteId && pick.items.length !== awards.size) site.eligibleItems = pick.items;
    }
    const row = {...source, sites, items: [...awards]};
    const revision = subset.instructions?.[sid];
    if (revision) {
      row.action = revision.action;
      row.requirements = revision.requirements;
    }
    // A partial bundle must not advertise an excluded reward in the old instructions.
    // 部分奖励未获证时，原说明中的物品清单也必须同步调整。
    const varies = sites.some(site => site.eligibleItems);
    if (awards.size < source.items.length || varies) {
      if (row.method === '地图角色掉落' && row.action.includes('死亡时可能留下')) {
        const list = varies ? '当前所选物品' : row.items.map(id => names.get(id)).join('、');
        row.action = row.title + '死亡时可能留下' + list + '。先完成相关的对话和交易，避免任务中断。';
      } else {
        const hidden = source.items.filter(id => varies || !awards.has(id));
        assert(hidden.every(id => !row.action.includes(names.get(id))), sid + ': review shared instructions');
      }
      row.finish = '查看获得物品的提示，确认已取得当前所选物品。';
    }
    selected.push(row);
  }
  assert.equal(expected.size, 0);
  assert.equal(selected.length, Object.keys(subset.sources).length);
  assert.equal(selected.length, audit.structuralSources);
  full.sources = selected;
  full.evidence = {catalogSha256, geometry: audit.inputs.geometry, audit: await digest(summary),
    selection: audit.reports['structural.json'], releaseAllowed: false};
  return ledger;
}
