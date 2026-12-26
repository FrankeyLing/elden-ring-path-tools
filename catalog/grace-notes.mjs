import assert from 'node:assert/strict';

const fields = new Set(['id', 'name', 'area', 'kind', 'layer', 'landmark', 'seeAlso', 'seeAlsoArea']);

// All unplaced entries are mandatory. A mapped row may add a landmark on its own plane.
// 所有未定位记录都须核对。已定位记录可以补充本图层的地标。
export function applyGraceNotes(document, review) {
  assert(['grace-notes@1', 'grace-notes@2'].includes(review.schema), 'grace notes version');
  assert.match(review.guideSha256, /^[a-f0-9]{64}$/);
  assert.equal(review.guideSha256, document.inputs['player-guide'], 'grace guide digest');
  const pending = new Map(document.graces.map(g => [g.id, g]));
  assert(Array.isArray(review.rows), 'grace notes');
  const checked = [];
  for (const row of review.rows) {
    const {id, name, area, ...note} = row;
    const entry = pending.get(id);
    assert(entry && !entry.note && entry.name === name && entry.area === area, id);
    assert(Object.keys(row).every(key => fields.has(key)), id);
    if (Object.hasOwn(note, 'seeAlsoArea')) assert(review.schema === 'grace-notes@2' && note.seeAlso, id);
    if (entry.position) {
      assert(review.schema === 'grace-notes@2' && note.kind === 'mapped' &&
        entry.position.layer === note.layer && note.landmark && !Object.hasOwn(note, 'seeAlso'), id);
    } else {
      assert.notEqual(note.kind, 'mapped', id);
    }
    if (note.landmark !== undefined) {
      assert(typeof note.landmark === 'string' && /^[\p{Script=Han}「」（）·]{1,24}$/u.test(note.landmark), id);
    }
    checked.push([entry, note]);
    pending.delete(id);
  }
  for (const entry of pending.values()) assert(entry.position, 'missing grace note: ' + entry.id);
  for (const [entry, note] of checked) entry.note = note;
}
