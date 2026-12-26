import assert from 'node:assert/strict';

const fields = new Set(['id', 'name', 'area', 'kind', 'layer', 'landmark', 'seeAlso']);

// Match every unplaced entry to its frozen source. The catalog reader validates the resulting references.
// 将所有未定位记录逐条对应到冻结原件。引用关系由目录读取器统一校验。
export function applyGraceNotes(document, review) {
  assert.equal(review.schema, 'grace-notes@1');
  assert.match(review.guideSha256, /^[a-f0-9]{64}$/);
  assert.equal(review.guideSha256, document.inputs['player-guide'], 'grace guide digest');
  const pending = new Map(document.graces.filter(g => g.position === null).map(g => [g.id, g]));
  assert(Array.isArray(review.rows) && review.rows.length === pending.size, 'incomplete grace notes');
  const checked = [];
  for (const row of review.rows) {
    const {id, name, area, ...note} = row;
    const entry = pending.get(id);
    assert(entry && !entry.note && entry.name === name && entry.area === area, id);
    assert(Object.keys(row).every(key => fields.has(key)), id);
    if (note.landmark !== undefined) {
      assert(typeof note.landmark === 'string' && /^[\p{Script=Han}「」（）·]{1,24}$/u.test(note.landmark), id);
    }
    checked.push([entry, note]);
    pending.delete(id);
  }
  for (const [entry, note] of checked) entry.note = note;
}
