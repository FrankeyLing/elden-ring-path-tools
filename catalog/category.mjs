import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';

const sum = bytes => createHash('sha256').update(bytes).digest('hex');
const sha256 = /^[0-9a-f]{64}$/;
const inputs = ['player-sources', 'entity-registry', 'reinforce-catalog', 'online-guide-items'];
const spells = new Set(['incantation', 'sorcery']);
const materials = new Map([[7, ['grave_glovewort', 10000]], [8, ['ghost_glovewort', 10100]]]);

function requireKeys(object, keys, label) {
  const remaining = new Set(keys);
  for (const key of Object.keys(object)) assert(remaining.delete(key), label + ' unexpected ' + key);
  assert(!remaining.size, label + ' missing ' + remaining.values().next().value);
}

function unique(map, key, value) {
  assert(key && !map.has(key), 'Missing or duplicate identifier: ' + key);
  map.set(key, value);
}

function parameters(entity, name, count) {
  const refs = entity.signifiers.filter(s => s.type === 'param' && s.param === name);
  assert.equal(refs.length, 1, entity.id);
  const {rows} = refs[0];
  assert(rows.length === count && new Set(rows).size === count && rows.every(Number.isSafeInteger), entity.id);
  return rows;
}

// Stat requirements do not identify a spell school. Accept only a one-to-one name match within spells.
// 智力和信仰需求无法区分魔法与祷告。只接受法术范围内一一对应的英文名。
function schools(records) {
  const byName = new Map();
  const seen = new Map();
  for (const row of records) {
    if (!spells.has(row.category)) continue;
    unique(seen, row.sourceId, row.name);
    unique(byName, row.name.replace(/ \(spell\)$/, ''), row.category);
  }
  return byName;
}

function upgrades(rows) {
  const result = new Map();
  for (const row of rows) {
    if (!['grave_glovewort', 'ghost_glovewort'].includes(row.class)) continue;
    if (!result.has(row.from)) result.set(row.from, new Map());
    unique(result.get(row.from), row.level, row);
  }
  return result;
}

function ash(entity, levels) {
  const {goodsType, reinforcementClass, reinforcementMaterialId} = entity.properties;
  assert.deepEqual(materials.get(goodsType), [reinforcementClass, reinforcementMaterialId], entity.id);
  const rows = parameters(entity, 'EquipParamGoods', 11);
  assert.equal(levels?.size, 10, entity.id);
  for (let i = 1; i <= 10; i++) {
    const level = levels.get(i);
    const item = i === 10 ? 'great_' + reinforcementClass : reinforcementClass + '_' + i;
    assert.equal(rows[i], rows[0] + i, entity.id);
    assert(level?.method === 'reinforce' && level.class === reinforcementClass && level.maxLevel === 10
      && level.to === 'item_' + item && level.verification === 'game_mechanics_official', entity.id + ' +' + i);
  }
  return 'spirit_ash';
}

export function classify(items, registry, reinforcement, guide) {
  const entities = new Map();
  for (const row of registry.entities) {
    unique(entities, row.id, row);
    if (['accessory', 'spell'].includes(row.kind) || (row.kind === 'item' && materials.has(row.properties.goodsType)))
      assert(Object.hasOwn(items, row.id), 'Unsupported extra item: ' + row.id);
  }
  const magic = schools(guide.items);
  const chains = upgrades(reinforcement.reinforcements);
  const output = new Map();
  for (const id of Object.keys(items).sort()) {
    const row = entities.get(id);
    const {kind, name, en} = items[id];
    assert(row && row.kind === kind && row.name.en === en && row.name.zh === name, id);
    let category = null;
    if (kind === 'accessory') {
      parameters(row, 'EquipParamAccessory', 1);
      category = kind;
    } else if (kind === 'spell') {
      assert.deepEqual(parameters(row, 'Magic', 1), parameters(row, 'EquipParamGoods', 1), id);
      category = magic.get(en);
      assert(magic.delete(en), 'Missing or ambiguous spell: ' + id);
    } else if (kind === 'item' && (materials.has(row.properties.goodsType) || row.properties.reinforcementClass)) {
      category = ash(row, chains.get(id));
      chains.delete(id);
    }
    output.set(id, category);
  }
  assert(!magic.size, 'Unused spell: ' + magic.keys().next().value);
  assert(!chains.size, 'Unused reinforcement chain: ' + chains.keys().next().value);
  return Object.fromEntries(output);
}

function binding(pin, raw, hash) {
  requireKeys(pin, ['schema', 'snapshotId', 'rulesVersion', 'inputs'], 'binding');
  assert.equal(pin.schema, 'catalog-category-inputs@1');
  assert(sha256.test(raw.snapshotId) && raw.rulesVersion);
  assert.equal(pin.snapshotId, raw.snapshotId);
  assert.equal(pin.rulesVersion, raw.rulesVersion);
  requireKeys(pin.inputs, inputs, 'input');
  for (const key of inputs) assert.match(pin.inputs[key], sha256, key);
  assert.equal(pin.inputs['player-sources'], hash);
}

async function read(path, expected) {
  const bytes = await readFile(path);
  assert.equal(sum(bytes), expected, 'Unexpected digest: ' + path);
  return JSON.parse(bytes);
}

// The compiler receives a sealed table. It does not open private registries or reclassify items.
// 编译器只接收已核对摘要的类别表，不打开私有登记文件，也不重复分类。
export async function readCategories(path, expectedSha256, raw, playerSourcesSha256) {
  const table = await read(path, expectedSha256);
  requireKeys(table, ['schema', 'binding', 'byItem'], 'table');
  assert.equal(table.schema, 'catalog-categories@1');
  binding(table.binding, raw, playerSourcesSha256);
  requireKeys(table.byItem, Object.keys(raw.items), 'items');
  const selected = new Map();
  for (const [key, value] of Object.entries(table.byItem)) {
    const {kind} = raw.items[key];
    if (kind === 'spell') assert(spells.has(value), key);
    else if (kind === 'accessory') assert.equal(value, kind, key);
    else assert(value === null || (value === 'spirit_ash' && kind === 'item'), key);
    if (value !== null) selected.set(key, value);
  }
  return selected;
}

export async function run(args) {
  const [command, source, directory, pinPath, expected, output] = args;
  assert(args.length === 6 && ['build', 'verify'].includes(command) && sha256.test(expected),
    'Expected build|verify PLAYER_SOURCES ENTITIES PIN PIN_SHA256 OUTPUT');
  const pin = await read(pinPath, expected);
  const raw = await read(source, pin.inputs['player-sources']);
  binding(pin, raw, pin.inputs['player-sources']);
  const files = await Promise.all(inputs.slice(1).map(key => read(join(directory, key + '.json'), pin.inputs[key])));
  assert.deepEqual(files.map(row => row.schema),
    ['errn-entity-registry@1', 'errn-reinforce-catalog@1', 'errn-aether-guide-items@1']);
  const byItem = classify(raw.items, ...files);
  const bytes = Buffer.from(JSON.stringify({schema: 'catalog-categories@1', binding: pin, byItem}) + '\n');
  if (command === 'build') await writeFile(output, bytes, {flag: 'wx'});
  const hash = sum(bytes);
  await readCategories(output, hash, raw, pin.inputs['player-sources']);
  return hash;
}

if (import.meta.main) console.log(await run(process.argv.slice(2)));
