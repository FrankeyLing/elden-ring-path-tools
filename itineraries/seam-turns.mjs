import assert from 'node:assert/strict';

// The shortest walk between two pickups beyond one seam may miss the grace entirely.
// 两处取物点都在同一接缝的另一侧时，最短路可能从岔口直接转向，不经过赐福。
export function seamGroups(sites, rules, proofs) {
  const groups = new Map();
  const excluded = new Set([...rules.oneWay, ...Object.values(rules.sharedPaths ?? {}).flatMap(row => row.keys)]);
  for (const {access: {level, origin, routeId: id}} of sites) {
    if (level !== 'walk' || excluded.has(id) || rules.gates[id] || rules.terrain[id] ||
        rules.thresholds?.[id] || rules.returns?.[id] || rules.returnVia?.[id]) continue;
    const proof = proofs.get(id);
    if (!proof) continue;
    assert.equal(proof.routeId, id);
    const [left, right] = proof.parts, [link] = proof.links;
    if (!proof.canDepart || proof.parts.length !== 2 || proof.links.length !== 1 ||
        link.kind !== 'map_edge' || !link.forward || !link.reverse || !left.reverse || !right.reverse ||
        left.floor !== right.floor || !left.anchors.at(-1) || !right.anchors[0]) continue;
    const seam = JSON.stringify([origin, left.floor, left.anchors.at(-1), right.anchors[0]]);
    if (!groups.has(seam)) groups.set(seam, {origin, members: new Set()});
    groups.get(seam).members.add(id);
  }
  const batches = new Map();
  for (const {origin, members: group} of groups.values()) {
    if (group.size < 3) continue;
    if (!batches.has(origin)) batches.set(origin, []);
    batches.get(origin).push(group);
  }
  return batches;
}

// Both endpoints arrive with their own packs. For a missing branch, prefer the
// endpoint that covers the most outstanding pairs. Its original proof stays attached.
// 两端的分包都会随查询读入。缺少支路时，优先随覆盖待补地点对最多的端点装包，附上原始凭据。
function attachTurns(group, eligible, keys, choices, search) {
  const missing = new Map();
  for (const from of group) {
    const find = search(keys.get(from));
    for (const to of group) {
      if (from === to) continue;
      for (const id of find(keys.get(to)).routes) {
        if (!eligible.has(id) || id === from || id === to ||
            choices.get(from)?.has(id) || choices.get(to)?.has(id)) continue;
        if (!missing.has(id)) missing.set(id, new Map());
        const waiting = missing.get(id);
        for (const [a, b] of [[from, to], [to, from]]) {
          if (!waiting.has(a)) waiting.set(a, new Set());
          waiting.get(a).add(b);
        }
      }
    }
  }
  for (const [id, waiting] of missing) {
    while (waiting.size) {
      let best;
      for (const [key, peers] of waiting) {
        if (!best || peers.size > waiting.get(best).size ||
            (peers.size === waiting.get(best).size && key < best)) best = key;
      }
      if (!choices.has(best)) choices.set(best, new Set());
      choices.get(best).add(id);
      for (const other of waiting.get(best)) {
        const peers = waiting.get(other);
        peers.delete(best);
        if (!peers.size) waiting.delete(other);
      }
      waiting.delete(best);
    }
  }
}

// A measured fork can serve two crossings at the same grace. Only borrow a route
// that the planner already uses in the requested direction.
// 同一赐福附近的两组接缝可能共用岔口。只沿规划器已核实的方向借用支路。
export function attachSeamTurns(groups, keys, choices, search) {
  const eligible = new Set(groups.flatMap(group => [...group]));
  for (const group of groups) attachTurns(group, eligible, keys, choices, search);
}
