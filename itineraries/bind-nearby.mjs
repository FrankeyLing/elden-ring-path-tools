import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {gzipSync, gunzipSync} from 'node:zlib';

const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const encode = value => Buffer.from(JSON.stringify(value));
const gzip = bytes => gzipSync(bytes, {level: 9});
const limit = 8 * 1024 * 1024;
const pathFor = (root, sha) => join(root, 'objects', sha + '.bin');

async function verified(root, ref) {
  const data = await readFile(pathFor(root, ref.sha256));
  assert.equal(data.length, ref.size, ref.sha256);
  assert.equal(digest(data), ref.sha256);
  return data;
}

// A shared directory follows all original slices. Copy a sibling only if its
// original slice lives in a different pack from the same grace.
// 共用目录放在原轨迹之后。同起点的支路已在本包时直接复用原字节，跨包时才复制。
function append(group, chosen, proofs) {
  const parts = [group.raw], paths = {}, records = {};
  let offset = group.raw.length;
  for (const [id, entry] of group.entries) {
    const ids = chosen.get(id);
    if (!ids) continue;
    paths[id] = ids.map(({key}) => key);
    for (const {key, pack, row} of ids) {
      if (records[key]) continue;
      assert.equal(entry.origin, row.origin, key);
      const proof = proofs.get(key);
      assert.equal(proof?.routeId, key);
      assert.equal(proof.digest, row.sha256, key);
      const position = pack === group ? row.offset : offset;
      if (pack !== group) {
        parts.push(pack.raw.subarray(row.offset, row.offset + row.size));
        offset += row.size;
      }
      records[key] = [position, row.size, proof];
    }
  }
  if (parts.length === 1 && !Object.keys(records).length) return;
  const directory = encode({paths, records});
  const payload = Buffer.concat([...parts, directory]);
  assert(payload.length <= limit, 'Neighbourhood exceeds the reader limit');
  return {bytes: gzip(payload), adjacent: [payload.length - group.raw.length, directory.length]};
}

export async function publish(input, output, survey) {
  const raw = await readFile(join(input, 'manifest.json'));
  assert.equal(digest(raw), survey.sha256, 'Survey belongs to a different pack');
  const manifest = JSON.parse(raw);
  assert(manifest.audience === 'public' && manifest.projection === 'player');
  const {resources, statistics} = manifest;
  await mkdir(output);
  await mkdir(join(output, 'objects'));
  const written = new Set();
  async function put(bytes) {
    const sha256 = digest(bytes);
    if (!written.has(sha256)) await writeFile(pathFor(output, sha256), bytes, {flag: 'wx'});
    written.add(sha256);
    return {sha256, size: bytes.length};
  }

  const tables = new Map(), indexed = new Map(), packs = new Map(), proofs = new Map();
  for (const [name, ref] of Object.entries(resources)) {
    const payload = await verified(input, ref);
    const table = () => JSON.parse(ref.codec ? gunzipSync(payload) : payload);
    if (name.startsWith('routes/')) {
      const entries = table();
      tables.set(name, entries);
      for (const [key, row] of Object.entries(entries)) {
        assert(!indexed.has(key) && !row.adjacent, key);
        const id = row.pack.sha256;
        if (!packs.has(id)) packs.set(id, {ref: row.pack, entries: new Map()});
        const pack = packs.get(id);
        pack.entries.set(key, row);
        indexed.set(key, {key, pack, row});
      }
    } else {
      if (name.startsWith('connections/')) {
        for (const [id, proof] of Object.entries(table())) {
          assert(!proofs.has(id), id);
          proofs.set(id, proof);
        }
      }
      await put(payload);
    }
  }
  assert.equal(indexed.size, statistics.routes);
  assert.equal(packs.size, statistics.packs);
  for (const group of packs.values()) {
    group.bytes = await verified(input, group.ref);
    group.raw = gunzipSync(group.bytes, {maxOutputLength: limit});
    for (const [id, {offset, size, sha256, unpacked}] of group.entries) {
      assert.equal(group.raw.length, unpacked, id);
      assert.equal(digest(group.raw.subarray(offset, offset + size)), sha256, id);
    }
  }
  const chosen = new Map();
  for (const [id, refs] of Object.entries(survey.paths)) {
    assert(indexed.has(id) && refs.length && new Set(refs).size === refs.length, id);
    chosen.set(id, refs.map(key => {
      assert((key !== id || key.startsWith('grace-')) && /^(walk|grace)-/.test(key) && indexed.has(key), key);
      return indexed.get(key);
    }));
  }
  const old = statistics.compressedBytes;
  statistics.compressedBytes = statistics.largestPack = 0;
  for (const group of packs.values()) {
    const bundle = append(group, chosen, proofs);
    const ref = await put(bundle?.bytes ?? group.bytes);
    // Route indexes use sorted fields, including the new directory sizes.
    // 路线索引的字段按名称排序，新增的支路目录长度也遵循相同顺序。
    if (bundle) for (const [id, row] of group.entries) {
      const table = tables.get('routes/' + digest(id).slice(0, 2));
      assert.equal(table[id], row);
      table[id] = {adjacent: bundle.adjacent, ...row, pack: ref};
    }
    statistics.compressedBytes += ref.size;
    statistics.largestPack = Math.max(statistics.largestPack, ref.size);
  }
  for (const [name, entries] of tables) resources[name] = await put(encode(entries));
  const transit = [...chosen.keys()].filter(k => k.startsWith('grace-')).sort();
  if (transit.length) manifest.transit = transit;
  const result = encode(manifest);
  await writeFile(join(output, 'manifest.json'), result, {flag: 'wx'});
  return {manifest: digest(result), receivers: chosen.size,
    addedBytes: statistics.compressedBytes - old, ...statistics};
}
