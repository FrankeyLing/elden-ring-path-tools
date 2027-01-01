import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {createPlanner, openFootpaths} from '@elden-ring-path/program/journey';
import {attachSeamTurns, seamGroups} from './seam-turns.mjs';
import {openEdition} from '@elden-ring-path/program/release';

// Keep one planner per origin. A search on the transposed graph shares its
// result across all pickup sites leading to the same exit.
// 同一出发点复用一次规划。沿反向图从出口查找，就能同时找出通往该出口的取物路线。
function routesFrom(edges, from, fulfilled) {
  const planner = createPlanner(edges, null);
  const budget = Math.max(1, edges.length);
  const facts = {fulfilled, keys: 0, lit: new Set()};
  return to => {
    const path = planner.walkTo({from, to, preference: 'balanced', facts, budget});
    assert.notEqual(path.state, 'budget', from);
    if (path.state !== 'available') return {meters: Infinity, routes: []};
    return {meters: path.score, routes: path.route.filter(e => e.segment).map(e => e.segment.routeId)};
  };
}

export function selectPaths(network, sites, graces, returnVia, seams = new Map()) {
  const entries = new Map(), regions = new Map(), choices = new Map(), passages = new Map();
  // A local walk has its own landing index. Its guide origin may have no approach on foot.
  // 当地步道按落脚点单独索引，攻略起点可能没有通往这里的步行路线。
  const local = new Set();
  for (const {siteId, access} of sites) {
    if (access.level === 'local') local.add(access.routeId);
    if (access.level !== 'walk') continue;
    const {origin, routeId} = access;
    assert(!entries.has(siteId));
    entries.set(siteId, origin);
    if (!regions.has(origin)) regions.set(origin, {keys: new Map(), roads: [], exits: new Set([origin])});
    regions.get(origin).keys.set(routeId, siteId);
  }
  for (const edge of network.roads()) {
    if (edge.segment && local.has(edge.segment.routeId)) continue;
    const origin = edge.segment?.origin ?? entries.get(edge.from) ?? entries.get(edge.to);
    if (!origin) {
      if (graces.has(edge.from) && graces.has(edge.to) && !edge.reverseOf) passages.set(edge.id, edge);
      continue;
    }
    assert(Number.isFinite(edge.cost) && edge.cost >= 0 && !edge.unlock && !edge.risk);
    const group = regions.get(origin);
    assert(group, 'unknown walking origin: ' + origin);
    group.roads.push(edge);
    if (graces.has(edge.to)) group.exits.add(edge.to);
  }
  // Keep only sibling pickups. Every nominated section will face its original
  // anchor, direction and gate checks again at query time.
  // 只推荐同一起点的取物支路。玩家实际查路时，每段都按原锚点、通行方向和门槛复核。
  for (const [origin, {keys, roads, exits}] of regions) {
    const triggers = new Map();
    for (const key of keys.keys()) for (const ref of returnVia[key] ?? []) {
      if (ref.startsWith('grace-') && !triggers.has(ref)) triggers.set(ref, key);
    }
    const incoming = roads.map(edge => ({...edge, from: edge.to, to: edge.from}));
    const gates = new Set(roads.flatMap(r => r.conditions ?? []));
    const states = [new Set()];
    if (gates.size) states.push(gates);
    for (const fulfilled of states) {
      const outward = routesFrom(roads, origin, fulfilled);
      const paths = [outward, ...[...exits].map(g => routesFrom(incoming, g, fulfilled))];
      // An outward branch can help after returning through a different grace.
      // 经别处赐福回到本区后，可以沿本区其他已登记的出口继续前进。
      const through = new Set();
      for (const exit of exits) if (exit !== origin) for (const id of outward(exit).routes) through.add(id);
      // A shorter crossing travels in the original grace pack and can replace
      // only this directed leg, never a different approach to the same grace.
      // 更短的通道随原赐福路线装包，只能替换方向和起终点均吻合的这一段。
      for (const [id, trigger] of triggers) {
        const edge = passages.get(id);
        if (!edge) continue;
        const {meters, routes: route} = outward(edge.to);
        if (meters >= edge.cost - 1e-7) continue;
        if (!route.includes(id) || route.some(key => key !== id && !keys.has(key))) continue;
        if (!choices.has(id)) choices.set(id, new Set([trigger]));
        for (const key of route) choices.get(id).add(key);
      }
      for (const [key, site] of keys) {
        const refs = new Set(through);
        for (const find of paths) for (const id of find(site).routes) refs.add(id);
        for (const id of refs) {
          if (id === key || !(keys.has(id) || triggers.has(id))) continue;
          if (!choices.has(key)) choices.set(key, new Set());
          const selected = choices.get(key);
          selected.add(id);
          if (triggers.has(id) && !returnVia[key]?.includes(id)) selected.add(triggers.get(id));
        }
      }
    }
    const groups = seams.get(origin);
    if (groups) attachSeamTurns(groups, keys, choices, from => routesFrom(roads, from, new Set()));
  }
  return choices;
}

export async function survey(source, sha256) {
  const raw = await readFile(join(source, 'manifest.json'));
  const {programVersion, projection, resources} = JSON.parse(raw);
  assert.equal(projection, 'player');
  const read = key => readFile(join(source, key));
  const edition = await openEdition(read, {programVersion, audience: 'public', manifest: {size: raw.length, sha256}});
  const catalog = await edition.registry('catalog');
  const book = await edition.registry('grace-walks');
  const graces = new Set(catalog.graces.map(g => g.id)), sites = catalog.sources.flatMap(s => s.sites);
  const candidates = new Map();
  for (const name of Object.keys(resources)) {
    if (!name.startsWith('connections/')) continue;
    const table = JSON.parse(Buffer.from(await edition.resource(name)));
    for (const [id, proof] of Object.entries(table)) {
      if (proof.links.length === 1 && proof.links[0].kind === 'map_edge') candidates.set(id, proof);
    }
  }
  const plan = new Map();
  for (const layer of ['M00', 'M01', 'M10']) {
    const graph = await openFootpaths(edition, layer);
    const active = sites.filter(site => site.position.layer === layer);
    const seams = seamGroups(active, book.restrictions, candidates);
    for (const [id, refs] of selectPaths(graph, active, graces, book.restrictions.returnVia ?? {}, seams)) {
      assert(!plan.has(id), id);
      plan.set(id, [...refs].sort());
    }
  }
  return {sha256, paths: Object.fromEntries(plan)};
}
