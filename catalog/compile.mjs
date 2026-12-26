import assert from 'node:assert/strict';
import {readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {createCatalog} from '@elden-ring-path/program/catalog';
import {digest} from '@elden-ring-path/program/release';

const [root, output] = process.argv.slice(2);
assert(root && output && process.argv.length === 4, 'expected frozen data directory and new catalog path');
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
const catalog = createCatalog(document, guide.snapshotId, 'internal');
const bytes = Buffer.from(JSON.stringify(document));
await writeFile(output, bytes, {flag: 'wx'});
console.log(JSON.stringify({sha256: await digest(bytes), bytes: bytes.length, items: items.length,
  withoutSource: items.filter(item => !catalog.sources(item.id).length).map(item => item.id),
  sources: sources.length, sitesChecked: seen.size, excludedSites: Object.fromEntries(reasons),
  sites: sources.reduce((n, row) => n + row.sites.length, 0), graces: graces.length}, null, 2));
