import assert from 'node:assert/strict';
import {digest} from '@elden-ring-path/program/release';

const labels = {
  equip_Wep_Right: '右手', equip_Subwep_Right: '右手备用', equip_Wep_Left: '左手', equip_Subwep_Left: '左手备用',
  equip_Arrow: '箭袋', equip_SubArrow: '备用箭袋', equip_Spell_01: '记忆一', equip_Spell_02: '记忆二',
  equip_Helm: '头部', equip_Armer: '身体', equip_Gaunt: '手臂', equip_Leg: '腿部', secondaryItem_01: '道具',
};

function slots(raw, source) {
  return source.initialSlots.map(([menu, , key, param, quantity]) => {
    const award = source.rewards.find(r => r.param === param);
    const gift = menu >= 100301 && menu <= 100309;
    const className = gift ? null : raw.startingClasses[menu - 2000];
    const slot = gift ? '遗物' : labels[key];
    assert(award && (gift || className) && slot, 'Missing starting slot ' + key);
    return {menu, className, slot, itemId: award.item, name: award.name, quantity};
  });
}

function collection(source) {
  if (source.kind === '复制追忆') return 'mausoleum';
  if (['采集', '野外采集'].includes(source.kind) && source.repeat) return 'renewable';
  if (source.kind === '敌人掉落' || new Set(source.rewards.map(r => r.action)).size > 1) return 'item';
  return 'group';
}

// Ymir's catch-up award 106630 repeats 106610 and 106620 with their original flags.
// 尤弥尔的补发栏位 106630 沿用 106610、106620 的领取标志。
const cathedralFlags = new Map([[2008017, 400661], [8190, 400661], [2008018, 400662]]);

function sharedId(raw, sid, reward) {
  const shared = reward.sharedClaim;
  if (shared) {
    assert(shared.param === reward.param && shared.flag > 0 && shared.sources.includes(sid)
      && new Set(shared.sources).size === 2 && shared.sources.length === 2, sid);
    for (const peer of shared.sources) {
      const paired = raw.sources[peer]?.rewards.find(r => r.item === reward.item && r.param === reward.param);
      assert(paired?.sharedClaim?.flag === shared.flag && paired.sharedClaim.param === shared.param &&
        shared.sources.every(key => paired.sharedClaim.sources.includes(key)), sid);
    }
    return 'pickup:' + shared.flag + ':' + shared.param;
  }
  if (reward.collectionFlag) return 'collection:' + reward.collectionFlag;
  if (raw.sources[sid].kind === '对话奖励' && cathedralFlags.has(reward.param) &&
      ['item_ruins_map_2nd', 'accessory_beloved_stardust', 'item_ruins_map_3rd'].includes(reward.item))
    return 'collection:' + cathedralFlags.get(reward.param);
  // The first Deathroot delivery grants both items in a single action.
  // 首次交付死根时，两件奖励共用一次领取记录。
  if (reward.needs?.length === 1 && reward.needs[0].item === 'item_deathroot')
    return 'turnin:' + sid + ':' + reward.needs[0].quantity;
  return undefined;
}

function actions(source, details) {
  const exchange = source.exchangeEvidence;
  if (exchange) {
    const input = source.needs.find(row => row.role === 'quest');
    const output = source.rewards.find(row => row.param === exchange.output);
    assert(input && output && source.requirements[0], source.title);
    details.warning = source.requirements[0];
    details.conversion = {inputItemId: input.item, outputItemId: output.item, rank: exchange.rank};
  }
  if (details.needs.some(n => ['item_iris_of_grace', 'item_iris_of_occultation'].includes(n.itemId)))
    details.warning = details.flags[0] || source.action;
}

// Resolve only reviewed fields in the filtered catalog, never instructions from a withheld reward.
// 只引用筛选后目录中已复核的字段，避免把未获证奖励的说明带回页面。
export function applyConsequences(document, review) {
  assert.equal(review.schema, 'quest-consequences@1');
  assert.equal(review.sourceSha256, document.inputs['player-sources']);
  const sources = new Map(document.sources.map(row => [row.sourceId, row]));
  const available = new Set(document.sources.flatMap(row => row.items));
  assert(Object.keys(review.entries).length > 0, 'empty quest review');
  for (const [id, {fields, related}] of Object.entries(review.entries)) {
    const row = sources.get(id);
    assert(row && !row.details.conversion, id);
    const messages = fields.map(field => {
      if (field === 'action') return row.action;
      const match = /^(flags|requirements)\[(0|[1-9]\d*)\]$/.exec(field);
      assert(match, id + ': ' + field);
      return (match[1] === 'flags' ? row.details.flags : row.requirements)[match[2]];
    });
    assert(messages.length && messages.every(text => text?.trim() && !text.includes('\n')) &&
      new Set(messages).size === messages.length, id);
    const {details} = row;
    assert(!details.warning || messages.includes(details.warning), id + ': missing prior warning');
    details.warning = messages.join('\n');
    assert(Array.isArray(related) && related.every(key => available.has(key)), id + ': unreachable reward');
    if (related.length) details.related = related;
  }
}

export async function attachDetails(document, raw, guide, ledger) {
  const listed = new Map(document.sources.map(source => [source.sourceId, source]));
  function requirement(row) {
    const need = {itemId: row.item, name: row.name, quantity: row.quantity, role: row.role ?? 'required'};
    if (row.sources?.length) {
      need.sourceIds = row.sources.filter(id => listed.get(id)?.items.includes(row.item));
      assert(need.sourceIds.length, 'No eligible source for ' + row.item);
    }
    return need;
  }
  for (const row of document.sources) {
    const original = raw.sources[row.sourceId];
    const mode = collection(original);
    const allowed = original.rewards.filter(r => row.items.includes(r.item));
    const rewards = allowed.map(grant => {
      const {item, name, quantity = 1, price, stock, action, finish, rate, rollSummary, discovery, draws,
        attachedTo, needs} = grant;
      return {itemId: item, name: name ?? raw.items[item].name, quantity, price, stock,
        en: name && name !== raw.items[item].name ? grant.en || undefined : undefined,
        action: mode === 'item' ? action : undefined, finish, rate,
        rollSummary, discovery, draws, attachedTo, needs: needs?.map(requirement),
        sharedId: sharedId(raw, row.sourceId, grant)};
    });
    const needs = ledger.get(row.sourceId).needs;
    const identity = n => [n.item, n.quantity, n.sources];
    assert.deepEqual(needs.map(identity), (original.needs ?? []).map(identity), row.sourceId);
    const details = {
      mode, needs: needs.map(requirement), rewards,
      flags: original.flags ?? [], repeat: original.repeat ?? '',
      alternatives: (original.alternatives ?? []).filter(id => listed.has(id)),
    };
    if (original.initialSlots) details.initialSlots = slots(raw, original);
    actions(original, details);
    row.details = details;
    for (const site of row.sites) {
      const point = raw.sites[site.siteId];
      if (point.actor && point.actor !== row.title) site.actor = point.actor;
      if (details.mode !== 'mausoleum') continue;
      assert(point.map && point.part, site.siteId);
      // Physical tombs, unlike reward-specific site identifiers, persist across item choices.
      // 同一座灵庙可复制不同追忆，使用记录必须归到这座灵庙。
      const code = await digest(Buffer.from(JSON.stringify([point.map, point.part])));
      site.mausoleumId = 'mausoleum:' + code.slice(0, 32);
    }
  }
  document.startingClasses = raw.startingClasses ?? [];
  document.equipmentSets = [];
  for (const {members, entity} of Object.values(guide.guides ?? {})) {
    const items = Object.keys(members);
    if (items.length === 1) continue;
    assert(items.every(id => raw.items[id]?.kind === 'armor') && items.includes(entity), entity);
    const name = members[entity].zh.replace(/铠甲$/, '') + '套装';
    document.equipmentSets.push({name, items});
  }
}
