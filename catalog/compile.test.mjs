import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {mkdir, mkdtemp, readFile, rm, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {basename, dirname, join, resolve} from 'node:path';
import test from 'node:test';
import {fileURLToPath} from 'node:url';
import {applySharedGrants} from './grants.mjs';
import {applyConsequences} from './details.mjs';
import {createCatalog} from '@elden-ring-path/program/catalog';
import {digest} from '@elden-ring-path/program/release';

test('an award keeps both bookmarks but accepts just its reviewed historical claim', () => {
  const source = {sourceId: 'event', items: ['ring'], sites: ['north', 'south'].map(siteId =>
    ({siteId, claimId: 'event:' + siteId})), details: {mode: 'group', rewards: [{itemId: 'ring'}]}};
  const action = {kind: 'lot', flags: [125], rows: [500], items: ['ring'], claimId: 'event:north',
    aliases: ['event:south']};
  function run(change) {
    const document = {inputs: {'player-sources': 'known'}, sources: [structuredClone(source)]};
    const review = {schema: 'shared-grants@1', sourceSha256: 'known', evidenceSha256: '7'.repeat(64),
      entries: {event: {sites: ['north', 'south'], actions: [{...action, ...change}]}}, split: {}};
    applySharedGrants(document, review);
    return document;
  }
  const document = run();
  assert.deepEqual(document.previousClaims, {'event:south': ['event:north']});
  assert.deepEqual(document.sources[0].sites, source.sites);
  assert.equal(document.sources[0].details.rewards[0].sharedId, 'event:north');
  for (const change of [{kind: 'other'}, {flags: []}, {items: ['blade']}, {aliases: []}, {aliases: ['other']}])
    assert.throws(() => run(change));
});

test('a fixed pickup owns every lot flag even if the item order runs backwards', () => {
  const run = (mutate = () => {}) => {
    const action = {kind: 'lot', rows: [601, 600], flags: [71, 72], items: ['tear', 'flask'],
      claimId: 'north', aliases: ['south']};
    const source = {sourceId: 'church', method: '固定拾取', items: [...action.items],
      sites: ['north', 'south'].map(siteId => ({siteId, claimId: siteId})),
      details: {mode: 'group', rewards: [{itemId: 'tear'}, {itemId: 'flask'}]}};
    const peer = {kind: 'lot', rows: [700], flags: [73], items: ['ring'], claimId: 'hill', aliases: []};
    const other = {sourceId: 'ruins', items: ['ring'], sites: [{siteId: 'hill', claimId: 'hill'}],
      details: {mode: 'group', rewards: [{itemId: 'ring'}]}};
    mutate(action, peer, source);
    const document = {inputs: {'player-sources': 'known'}, sources: [source, other]};
    applySharedGrants(document, {schema: 'shared-grants@1', sourceSha256: 'known', evidenceSha256: '7'.repeat(64),
      entries: {church: {sites: ['north', 'south'], actions: [action]}, ruins: {sites: ['hill'], actions: [peer]}}, split: {}});
    return source.details;
  };
  assert.deepEqual(run().rewards.map(r => r.sharedId), ['north', 'north']);
  for (const mutate of [
    a => a.flags = [71, 71],
    a => a.flags.push(74),
    a => a.rows = [602, 600],
    a => a.rows = [600, 600],
    a => a.items.reverse(),
    (a, peer) => peer.flags = [72],
    (a, peer) => peer.rows = [600],
    (a, peer, s) => s.method = '对话奖励',
    (a, peer, s) => s.details.rewards[0].rate = '10%',
  ]) assert.throws(() => run(mutate), assert.AssertionError);
});

test('reviewing a second reward keeps the original collection number and the group', () => {
  const run = sharedId => {
    const details = {mode: 'group', rewards: [{itemId: 'chain', sharedId}, {itemId: 'mask'}]};
    const doc = {inputs: {'player-sources': 'known'}, sources: [{sourceId: 'npc', items: ['chain', 'mask'],
      sites: [{siteId: 'shack', claimId: 'drop'}], details}]};
    const actions = [
      {kind: 'lot', rows: [5], flags: [71], items: ['chain'], claimId: 'collection:71', aliases: []},
      {kind: 'lot', rows: [6], flags: [72], items: ['mask'], claimId: 'drop', aliases: []},
    ];
    applySharedGrants(doc, {schema: 'shared-grants@1', sourceSha256: 'known', evidenceSha256: '7'.repeat(64),
      entries: {npc: {sites: ['shack'], actions}}, split: {}});
    return details;
  };
  const details = run('collection:71');
  assert.equal(details.mode, 'group');
  assert.deepEqual(details.rewards.map(r => r.sharedId), ['collection:71', 'drop']);
  assert.throws(() => run('collection:72'), assert.AssertionError);
});

test('quest warnings refer only to checked fields and available choices', () => {
  const document = () => ({inputs: {'player-sources': 'known'}, sources: [
    {sourceId: 'event', items: ['blade'], requirements: ['先交谈'], action: '交出药水',
      details: {flags: ['拿不到护符'], warning: '拿不到护符'}},
    {sourceId: 'other', items: ['charm']},
  ]});
  const entry = {fields: ['requirements[0]', 'action', 'flags[0]'], related: ['charm']};
  const review = {schema: 'quest-consequences@1', sourceSha256: 'known', entries: {event: entry}};
  const result = document();
  applyConsequences(result, review);
  assert.equal(result.sources[0].details.warning, '先交谈\n交出药水\n拿不到护符');
  assert.deepEqual(result.sources[0].details.related, ['charm']);
  assert.throws(() => applyConsequences(document(), {...review, sourceSha256: 'old'}));
  for (const fault of [{fields: ['action']}, {fields: ['flags[3]']}, {fields: ['__proto__']},
    {fields: ['flags[0]', 'flags[0]']}, {related: ['lost']}]) {
    assert.throws(() => applyConsequences(document(), {...review, entries: {event: {...entry, ...fault}}}));
  }
});

test('shared route retains only the rewards at the selected site', async t => {
  const root = await mkdtemp(join(tmpdir(), 'catalog-'));
  t.after(async () => {
    assert.equal(dirname(resolve(root)), resolve(tmpdir()));
    assert(basename(root).startsWith('catalog-'));
    await rm(root, {recursive: true});
  });
  const run = (name, ...options) => spawnSync(process.execPath,
    [fileURLToPath(new URL('compile.mjs', import.meta.url)), root, join(root, name), ...options], {encoding: 'utf8'});
  const save = async (name, value) => {
    const bytes = Buffer.from(JSON.stringify(value));
    await writeFile(join(root, name), bytes);
    return digest(bytes);
  };
  const edition = {snapshotId: 'a'.repeat(64), rulesVersion: 'test', activationSequence: 1};
  const ids = ['helm', 'robe', 'ring'];
  const sites = ['east', 'west'];
  const kind = '地图角色掉落';
  const items = Object.fromEntries(ids.map(id => [id, {name: id, kind: 'armor', en: id, aliases: [], sources: ['actor']}]));
  await save('player-guide.json', {...edition, graces: {home: ['Home', '', '', null]},
    assets: {M00: ['field', 32, 32, 0, 0]}});
  await save('player-sources.json', {...edition, sourceCount: 1, items, retiredSites: {}, sameAction: {},
    sources: {actor: {kind, title: 'actor', action: '调查遗物', finish: '核对装备', requirements: [],
      sites, rewards: ids.map(item => ({item}))}},
    sites: Object.fromEntries(sites.map(name => [name, {name, panel: 'M00', area: 'field', pixel: [10, 10]}]))});
  await save('walk-index.json', {...edition, archivedPlacements: {}, spawnReviews: {}, partialSites: {},
    onSite: {}, blocked: {}, sites: {east: 'shared', west: 'shared'}, routes: {shared: ['home', 25]}});
  const original = run('before');
  assert.equal(original.status, 0, original.stderr);
  const bytes = await readFile(join(root, 'before'));
  const full = JSON.parse(bytes);
  const header = {...edition, format: 1, catalogSha256: await digest(bytes),
    keysDigest: await digest(Buffer.from([...ids].sort().join('\n') + '\n'))};
  await mkdir(join(root, 'maps'));
  const geometry = await save('maps/summary.json', {...header, rejected: 0});
  const report = {sourceId: 'actor', kind, withheld: null, needs: [],
    sites: sites.map(siteId => ({siteId, claimId: 'actor:' + siteId, routeId: 'shared'}))};
  const vouchers = Object.fromEntries(ids.map((id, i) => [id, {...items[id],
    methods: [{sourceId: 'actor', eligible: i < 2, proofs: ['inspect'], unmet: [], problems: [],
      eligibleSites: sites.slice(i, i + 1), structuralChoices: i < 2 ? 1 : 0}]}]));
  const reports = {'items.json': await save('items.json', vouchers),
    'sources.jsonl': await save('sources.jsonl', report)};
  const selection = {...header, audience: 'internal', releaseAllowed: false,
    sources: {actor: sites.map((siteId, i) => ({siteId, items: [ids[i]], routeId: 'shared'}))}};
  const summary = {...header, items: 3, catalogSources: 1, sources: 1, auditRows: 3, structuralSources: 1,
    inputs: {...full.inputs, catalog: header.catalogSha256, geometry}, reports};

  async function project(name, mutate = () => {}) {
    const picks = structuredClone(selection);
    const audit = structuredClone(summary);
    mutate(picks, audit);
    audit.reports['structural.json'] = await save('structural.json', picks);
    await save('summary.json', audit);
    return run(name, '--evidence', root, '--geometry', join(root, 'maps'));
  }
  const ok = await project('after');
  assert.equal(ok.status, 0, ok.stderr);
  const catalog = createCatalog(JSON.parse(await readFile(join(root, 'after'))), edition.snapshotId, 'internal');
  for (const [i, key] of ids.entries())
    assert.deepEqual(catalog.choices(key).map(c => c.site.siteId), sites.slice(i, i + 1));

  const faults = {
    snapshot: picks => picks.snapshotId = 'b'.repeat(64),
    inputs: (_, audit) => audit.inputs['walk-index'] = 'f'.repeat(64),
    public: picks => picks.releaseAllowed = true,
    route: picks => picks.sources.actor[0].routeId = 'other',
    swapped: picks => picks.sources.actor.forEach((pick, i) => pick.items = [ids[1 - i]]),
    withheld: picks => picks.sources.actor[1].items.push('ring'),
    extra: picks => picks.sources.ghost = [],
  };
  for (const [name, mutate] of Object.entries(faults))
    assert.equal((await project(name, mutate)).status, 1, name);
});
