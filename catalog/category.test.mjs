import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdtemp, readFile, readdir, rmdir, unlink, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {test} from 'node:test';
import {classify, readCategories, run} from './category.mjs';

const hash = value => createHash('sha256').update(value).digest('hex');
const items = {
  ring: {en: 'Ring', name: '护符', kind: 'accessory'},
  lamp: {en: 'Lamp', name: '提灯', kind: 'item'},
  wolf: {en: 'Wolf', name: '野狼', kind: 'item'},
  wing: {en: 'Wing', name: '翼', kind: 'spell'},
  fog: {en: 'Fog', name: '雾', kind: 'spell'},
};
const param = (param, rows) => ({type: 'param', param, rows});

function sample() {
  const input = {items, snapshotId: 'a'.repeat(64), rulesVersion: '1'};
  const registry = {schema: 'errn-entity-registry@1', entities: []};
  const add = (id, properties, ...signifiers) => {
    const {en, name, kind} = items[id];
    registry.entities.push({id, kind, name: {en, zh: name}, properties, signifiers});
  };
  add('ring', {}, param('EquipParamAccessory', [4]));
  add('lamp', {goodsType: 1});
  add('wolf', {goodsType: 7, reinforcementClass: 'grave_glovewort', reinforcementMaterialId: 10000},
    param('EquipParamGoods', Array.from({length: 11}, (_, i) => i + 20)));
  add('wing', {requirementIntellect: 10}, param('Magic', [5]), param('EquipParamGoods', [5]));
  add('fog', {requirementFaith: 10}, param('Magic', [6]), param('EquipParamGoods', [6]));
  const upgrade = {schema: 'errn-reinforce-catalog@1', reinforcements: Array.from({length: 10}, (_, i) => ({
    method: 'reinforce', level: i + 1, maxLevel: 10, class: 'grave_glovewort', from: 'wolf',
    verification: 'game_mechanics_official', to: i === 9 ? 'item_great_grave_glovewort' : 'item_grave_glovewort_' + (i + 1),
  }))};
  const guide = {schema: 'errn-aether-guide-items@1', items: [
    {sourceId: 'mist', category: 'sorcery', name: 'Fog (spell)'},
    {sourceId: 'flight', category: 'incantation', name: 'Wing'},
  ]};
  return {input, registry, upgrade, guide};
}

test('The spell school survives a misleading stat requirement and a reversed registry', () => {
  const {registry, upgrade, guide} = sample();
  registry.entities.reverse();
  upgrade.reinforcements.reverse();
  assert.deepEqual(classify(items, registry, upgrade, guide),
    {fog: 'sorcery', lamp: null, ring: 'accessory', wing: 'incantation', wolf: 'spirit_ash'});
});

test('Missing, duplicate, ambiguous and additional evidence is rejected', () => {
  for (const mutate of [
    x => x.registry.entities.pop(),
    x => x.registry.entities.push(x.registry.entities[0]),
    x => x.registry.entities[4].signifiers[0].rows[0]++,
    x => x.guide.items[0].name = 'Wing (spell)',
    x => x.guide.items.pop(),
    x => x.guide.items.push({sourceId: 'extra', name: 'Extra', category: 'sorcery'}),
    x => x.upgrade.reinforcements[9].to = 'wrong',
    x => x.upgrade.reinforcements[0].level++,
    x => x.upgrade.reinforcements.pop(),
    x => x.registry.entities[2].properties.reinforcementMaterialId++,
  ]) {
    const x = sample();
    mutate(x);
    assert.throws(() => classify(items, x.registry, x.upgrade, x.guide), assert.AssertionError);
  }
});

test('Bound categories can be replayed and cannot be overwritten or imported into another edition', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'category-check-'));
  t.after(async () => {
    for (const file of await readdir(dir)) await unlink(join(dir, file));
    await rmdir(dir);
  });
  const {input, registry, upgrade, guide} = sample();
  const save = async (name, value) => {
    const bytes = JSON.stringify(value);
    await writeFile(join(dir, name), bytes);
    return hash(bytes);
  };
  const inputs = {
    'player-sources': await save('source', input),
    'entity-registry': await save('entity-registry.json', registry),
    'reinforce-catalog': await save('reinforce-catalog.json', upgrade),
    'online-guide-items': await save('online-guide-items.json', guide),
  };
  const pin = {schema: 'catalog-category-inputs@1', snapshotId: input.snapshotId, rulesVersion: input.rulesVersion, inputs};
  const output = join(dir, 'categories');
  const args = [join(dir, 'source'), dir, join(dir, 'pin'), await save('pin', pin), output];
  const digest = await run(['build', ...args]);
  assert.equal(await run(['verify', ...args]), digest);
  await assert.rejects(run(['build', ...args]), {code: 'EEXIST'});
  const lookup = (record, key = digest) => readCategories(output, key, record, inputs['player-sources']);
  assert.equal((await lookup(input)).size, 4);
  await assert.rejects(lookup({...input, rulesVersion: 'other'}));
  await assert.rejects(lookup({...input, snapshotId: 'b'.repeat(64)}));
  await assert.rejects(lookup({...input, items: {...items, extra: items.lamp}}));
  await assert.rejects(readCategories(output, digest, input, '0'.repeat(64)));
  const table = JSON.parse(await readFile(output));
  const changed = await save('categories', {...table, byItem: {...table.byItem, lamp: 'accessory'}});
  await assert.rejects(lookup(input));
  await assert.rejects(lookup(input, changed));
  await assert.rejects(run(['verify', ...args]));
  await save('online-guide-items.json', {...guide, items: []});
  await assert.rejects(run(['verify', ...args]), /online-guide-items/);
});
