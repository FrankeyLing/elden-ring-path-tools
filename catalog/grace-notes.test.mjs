import assert from 'node:assert/strict';
import test from 'node:test';
import {applyGraceNotes} from './grace-notes.mjs';

function example() {
  const guideSha256 = 'a'.repeat(64);
  const entry = {id: 'archive', name: '小屋', area: '河畔'};
  const other = {id: 'state', name: '渡口', area: '下游'};
  const document = {inputs: {'player-guide': guideSha256}, graces: [
    {...entry, position: null}, {...entry, id: 'mapped', position: {layer: 'M00', point: [1, 2]}},
    {...other, position: null}]};
  const review = {schema: 'grace-notes@1', guideSha256, rows: [
    {...entry, kind: 'catalog', layer: 'M00', seeAlso: 'mapped'},
    {...other, kind: 'declared', layer: null}]};
  return {document, review};
}

test('a complete receipt annotates only unlocated entries in the frozen guide', () => {
  const {document, review} = example();
  const original = structuredClone(document);
  applyGraceNotes(document, review);
  original.graces[0].note = {kind: 'catalog', layer: 'M00', seeAlso: 'mapped'};
  original.graces[2].note = {kind: 'declared', layer: null};
  assert.deepEqual(document, original);
  assert.throws(() => applyGraceNotes(document, review));
});

test('reject the whole receipt before attaching an incomplete or mismatched row', () => {
  for (const corrupt of [
    r => { r.schema = 'old'; },
    r => { r.guideSha256 = 'b'.repeat(64); },
    r => { r.rows.pop(); },
    r => { r.rows[1] = r.rows[0]; },
    r => { r.rows[1].name = '河流'; },
    r => { r.rows[1].area = '上游'; },
    r => { r.rows[0].id = 'mapped'; },
    r => { r.rows[1].position = {layer: 'M00', point: [1, 2]}; },
    r => { r.rows[1].landmark = '某地\n来源资料'; },
  ]) {
    const {document, review} = example();
    const original = structuredClone(document);
    corrupt(review);
    assert.throws(() => applyGraceNotes(document, review));
    assert.deepEqual(document, original);
  }
});
