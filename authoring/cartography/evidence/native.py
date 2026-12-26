"""Join frozen assertions to the fixed PARAM/MSB inputs, independently of navigation.

Only the exact native fields checked here are marked verified. A lot slot is
not proof of an event trigger, NPC stage, travel edge or unconditional reward.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from functools import cache, lru_cache
import hashlib
import json
from pathlib import Path
from typing import NamedTuple

from cartography.inputs import game_snapshot_root

ROOT = Path.cwd().resolve(strict=True)
INPUT = ROOT/'data/v1/central-integration'
OUT = ROOT/'.local-work/central-integration'
SNAP = game_snapshot_root()
FILES = {}

def read(path):
    raw = path.read_bytes()
    FILES[str(path.relative_to(SNAP)).replace('\\','/')] = hashlib.sha256(raw).hexdigest()
    return json.loads(raw)

def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))

@lru_cache(maxsize=12)
def table(name):
    return {int(r['id']):r['cells'] for r in read(SNAP/'extracted/param-json'/f'{name}.json')['rows']}

class Part(NamedTuple):
    ordinal: int
    kind: str
    instance: int | None
    entity: int | None
    layer: int | None
    npc: int | None
    position: dict | None

    def identity(self):
        return self.kind, self.instance, self.entity, self.layer

    def matches(self, value):
        for field, actual in (("instanceId", self.instance), ("entityId", self.entity), ("mapStudioLayer", self.layer)):
            if isinstance(value.get(field), int) and actual != value[field]:
                return False
        if value.get("npcParamId") is not None and self.npc != value["npcParamId"]:
            return False
        position = value.get("position")
        if not position:
            return True
        return all(abs(float(position.get(axis, float("inf"))) -
                       float((self.position or {}).get(axis, float("-inf")))) <= 0.001 for axis in "xyz")


@cache
def map_parts(name: str) -> dict[str, list[Part]]:
    """Keep just the lookup fields. A build visits the same map across many source batches.
    不同来源会反复查询同一张地图，因此每张地图只索引一次，并且只保留核对所需的字段。
    """
    path = SNAP / "extracted/parsed-mapstudio-all-extra2/maps" / f"{name}.json"
    index = defaultdict(list)
    if path.is_file():
        for ordinal, part in enumerate(read(path).get("parts", [])):
            index[part.get("name")].append(Part(
                ordinal, part.get("type"), part.get("instance_id"), part.get("entity_id"),
                part.get("map_studio_layer"), (part.get("extra") or {}).get("NPCParamID"), part.get("position"),
            ))
    return dict(index)


def norm_map(name):
    return str(name or "").removesuffix(".msb.dcx")


def native_instance(value):
    mid = norm_map(value.get("mapId") or value.get("map"))
    name = value.get("part") or value.get("partName")
    if not mid or not name:
        return None, "native_instance_not_declared"
    parts = map_parts(mid).get(name, ())
    matches = [part for part in parts if part.matches(value)]
    if len(matches) != 1:
        return None, "native_instance_ambiguous" if matches else "native_instance_missing"
    part = matches[0]
    identity = [mid, part.kind, name, part.instance, part.entity, part.layer]
    # Repeated identifiers need the original file ordinal, even after filtering by position.
    # 即使坐标已排除其他候选，遇到重复编号时也要保留原文件中的序号。
    if sum(p.identity() == part.identity() for p in parts) > 1:
        identity.append(part.ordinal)
    return {
        "physicalKey": "native:" + hashlib.sha256(canonical(identity).encode()).hexdigest(),
        "mapId": mid, "part": name, "sourceOrdinal": part.ordinal, "npcParamId": part.npc,
        "position": part.position, "nativeIdentity": identity,
    }, None


def literal_slot(binding,signifiers):
    native=binding.get('nativeSource') or {}; grant={**native, **(binding.get('grant') or {})}
    name=native.get('lotParam') or native.get('itemLotParam')
    row=native.get('lotRowId',native.get('itemLotRowId',native.get('rowId'))); slot=grant.get('slot')
    entity=binding.get('entityId'); param=grant.get('sourceParam'); item=grant.get('sourceParamId')
    if name not in ('ItemLotParam_map','ItemLotParam_enemy') or row is None or slot is None:
        return None,'native_slot_not_declared'
    cells=table(name).get(int(row)); slot=int(slot)
    if not cells or not 1<=slot<=8:return None,'native_slot_missing'
    category={'EquipParamGoods':1,'EquipParamWeapon':2,'EquipParamProtector':3,'EquipParamAccessory':4,'EquipParamGem':5}
    if param not in category or (param,item) not in signifiers.get(entity,set()):return None,'canonical_item_identity_conflict'
    native_item=cells.get(f'lotItemId{slot:02d}');native_category=cells.get(f'lotItemCategory{slot:02d}')
    custom=None
    if native_category==6 and param=='EquipParamWeapon':
        custom=table('EquipParamCustomWeapon').get(native_item)
        if not custom or custom.get('baseWepId')!=item:return None,'native_custom_weapon_conflict'
    elif native_item!=item or native_category!=category[param]:return None,'native_slot_item_conflict'
    num=cells.get(f'lotItemNum{slot:02d}')
    if grant.get('num') is not None and num!=grant['num']:return None,'native_quantity_conflict'
    weights=[int(cells.get(f'lotItemBasePoint{i:02d}',0)) for i in range(1,9)]
    weight=weights[slot-1]
    return {'nativeKey':f'{name}:{row}:slot{slot:02d}','entityId':entity,'quantity':num,
            'weight':weight,'weightTotal':sum(weights),'nativeItemId':native_item,'nativeItemCategory':native_category,
            'customWeapon':custom,
            'selection':'sole_positive_slot' if weight>0 and sum(w>0 for w in weights)==1 else 'weighted_selection',
            'oneTimeFlagId':cells.get('getItemFlagId'),
            'triggerStatus':'not_verified_by_slot'},None

def build():
    FILES.clear()
    map_parts.cache_clear()
    table.cache_clear()
    OUT.mkdir(parents=True,exist_ok=True)
    registry=json.loads((ROOT/'data/v1/entities/entity-registry.json').read_text(encoding='utf-8'))
    signifiers={e['id']:{(s['param'],int(r)) for s in e.get('signifiers',[]) if s.get('type')=='param' for r in s.get('rows',[])} for e in registry['entities']}
    acquisitions=json.loads((ROOT/'data/v1/entities/acquisition-registry.json').read_text(encoding='utf-8'))
    relations={r['id']:r for r in acquisitions['relations']}
    consumer_relations=[]
    records=[]; instances={}; by_entity=defaultdict(lambda:{'slots':{},'physicalKeys':set(),'domains':set(),'conditionsUnresolved':0,'nativeMapIds':set(),'topologyCandidateCount':0})
    endpoints={}; bindings=[]; pending_npc=[]; route_rows=[]; topology=[]
    def record(lane,kind,key,status,detail,provenance):
        row=dict(lane=lane,kind=kind,key=key,factStatus=status,detail=detail,provenance=provenance,playerRouteable=False)
        records.append(row);return row
    def instance(lane,value,key,provenance,entities=()):
        result,error=native_instance(value)
        status = ('unresolved' if error in {'native_instance_not_declared', 'native_instance_ambiguous'} else 'conflict') if error else 'native_verified'
        row=record(lane,'physical_instance',key,status,result or {'reason':error},provenance)
        if result:
            pkey=result['physicalKey'];entry=instances.setdefault(pkey,dict(result,lanes=set(),references=[]))
            entry['lanes'].add(lane);entry['references'].append(key)
            for eid in entities:
                if eid in signifiers:by_entity[eid]['physicalKeys'].add(pkey);by_entity[eid]['domains'].add(lane)
        return result
    provenance=json.loads((INPUT/'input-provenance.json').read_text(encoding='utf-8'))['records']
    for source in provenance:
        path=ROOT/source['target']; raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=source['sha256']:raise ValueError(f'input drift: {path}')
        doc=json.loads(raw);schema=doc['schema'];lane=source['lane'];prov={k:source[k] for k in ('path','sourceKind','head','sha256')}
        if schema=='elden-ring-route-batch-v5@1':
            for r in doc.get('routes',[]):
                rel=relations.get(r.get('relationId'));ix=r.get('endpointIndex');ep=None
                if rel and isinstance(ix,int) and 0<=ix<len(rel.get('endpointInstances',[])):ep=rel['endpointInstances'][ix]
                if ep:
                    actual,error=native_instance(ep)
                    declared,error2=native_instance(dict(ep,map=r.get('mapId'),position=r.get('position')))
                    valid=actual and declared and actual['physicalKey']==declared['physicalKey']
                    yielded={x.get('item') for x in rel.get('items',[])}
                    if not set(r.get('entityIds',[]))<=yielded:valid=False;error='relation_item_conflict'
                    if valid:
                        instance(lane,ep,r['routeId'],prov,r.get('entityIds',[]))
                        route_rows.append(dict(routeId=r['routeId'],relationId=r['relationId'],endpointIndex=ix,physicalKey=actual['physicalKey'],lane=lane))
                    else:record(lane,'route_endpoint',r.get('routeId'),'conflict',{'reason':error or error2 or 'declared_native_identity_conflict'},prov)
                else:record(lane,'route_endpoint',r.get('routeId'),'unresolved',{'reason':'relation_or_endpoint_unresolved'},prov)
        elif schema in {'elden-ring-enemy01-encounters@2','elden-ring-enemy01-candidates@2'}:
            for r in doc.get('records',[]):
                eid=r.get('canonicalKey');instance(lane,r,r.get('encounterKey') or r.get('physicalInstanceKey'),prov,[eid] if eid else [])
        elif schema=='elden-ring-landmark-topology-batch@1':
            for obj in doc.get('objects',[]):
                eid=obj.get('objectId')
                if eid:
                    target=by_entity[eid]
                    for mid in obj.get('nativeMapInstances',[]):
                        if map_parts(mid):
                            target['nativeMapIds'].add(mid);target['domains'].add(lane)
                            record(lane,'map_membership',str(eid)+':'+mid,'native_map_present',
                                {'mapId':mid,'objectPlacementStatus':'not_inferred_from_map_membership'},prov)
                    target['topologyCandidateCount']+=sum(len(obj.get(bucket,[])) for bucket in ('formalEdges','candidateEdges'))
                for bucket in ('formalEdges','candidateEdges'):
                    for e in obj.get(bucket,[]):
                        topology.append(dict(lane=lane,objectId=obj.get('objectId'),sourceBucket=bucket,edge=e,provenance=prov))
        elif schema=='elden-ring-dsh-wb-npc-01-stage-facts@1':
            for fact in doc.get('facts',[]):
                for ix,ep in enumerate(fact.get('physicalEndpoints',[])):
                    instance(lane,ep,f"{fact['factId']}:placement:{ix}",prov,[fact['entityKey']])
                pending_npc.append(dict(fact=fact,provenance=prov))
        elif schema.startswith('elden-ring-equipment-'):
            for ep in doc.get('endpoints',[]):
                key=ep.get('endpointId')
                if ep.get('part') or ep.get('partName'):
                    result=instance(lane,ep,key,prov)
                    if result:
                        old=endpoints.get(key)
                        if old and old['physicalKey']!=result['physicalKey']:raise ValueError(f'conflicting endpoint identity {key}')
                        endpoints[key]=result
                else:record(lane,'physical_instance',key,'unresolved',{'reason':'map_scope_without_physical_part'},prov)
            bindings.extend((lane,b,prov) for b in doc.get('bindings',[]))
    for lane,b,prov in bindings:
        key=b.get('bindingId') or b.get('bindingIds') or b.get('nativeSource');slot,error=literal_slot(b,signifiers)
        status='native_slot_verified' if slot else ('conflict' if error.endswith('conflict') else 'unresolved')
        record(lane,'acquisition_binding',key,status,slot or {'reason':error},prov)
        if slot:
            eid=slot['entityId'];target=by_entity[eid];target['slots'][slot['nativeKey']]=slot;target['domains'].add(lane)
            target['conditionsUnresolved']+=1
            matched=[]
            native=b.get('nativeSource') or {}
            root=native.get('chainRootLotRowId',native.get('chainRootRowId',native.get('lotRowId')))
            param=native.get('lotParam') or native.get('itemLotParam')
            pointer='itemLotId_map' if param=='ItemLotParam_map' else 'itemLotId_enemy'
            for ref in b.get('sharedEncounterEndpointIds',[]):
                ep=endpoints.get(ref)
                if ep:
                    target['physicalKeys'].add(ep['physicalKey'])
                    npc=table('NpcParam').get(ep['npcParamId'],{})
                    if root is not None and npc.get(pointer)==root:
                        matched.append(ep)
                else:record(lane,'endpoint_reference',str(key)+':'+ref,'unresolved',{'reason':'endpoint_reference_unresolved'},prov)
            if matched:
                eps=[]
                for ep in {e['physicalKey']:e for e in matched}.values():
                    ident=ep['nativeIdentity']
                    eps.append(dict(kind='enemy_spawn',spawnKind=ident[1],map=ep['mapId']+'.msb.dcx',
                        part=ep['part'],instanceId=ident[3],entityId=ident[4],mapStudioLayer=ident[5],
                        npcParamId=ep['npcParamId'],position=ep['position']))
                grant={**native,**(b.get('grant') or {})}
                consumer_relations.append(dict(id='central-native:'+b['bindingId'],
                    method=b.get('nativeMethod') or b.get('method'),
                    **{'from':b.get('from')},
                    items=[dict(item=eid,num=slot['quantity'],rate=slot['weight'],
                        sourceParam=grant.get('sourceParam'),sourceParamId=grant.get('sourceParamId'),
                        nativeItemId=slot['nativeItemId'],nativeItemCategory=slot['nativeItemCategory'],customWeapon=slot['customWeapon'],
                        lot=native.get('rowId',native.get('lotRowId')),slot=grant.get('slot'))],
                    endpointInstances=eps,lot=dict(param=param,rowId=root),
                    acquisitionCondition=dict(mode='unresolved',reason='Native slot and NPC lot pointer verified; trigger, chain execution and world state require review.'),
                    verification='native_slot_and_npc_pointer_verified',
                    sourceEvidence=[prov,dict(nativeSlot=slot['nativeKey'],nativeNpcPointer=pointer)],
                    integrationStatus='candidate_trigger_semantics'))
    # NPC branch predicates and revocations remain separate semantic claims.
    # Exact placements do not authorize combining every stage with every placement.
    for row in pending_npc:
        f=row['fact'];stage=f.get('stageEndpoint') or {};function=stage.get('esdFunction');talk=stage.get('talkId')
        candidates=list((SNAP/'extracted/talkesd-py').glob(f'**/t{talk}.py')) if talk is not None else []
        exists=False
        for p in candidates:
            raw=p.read_bytes();FILES[p.relative_to(SNAP).as_posix()]=hashlib.sha256(raw).hexdigest()
            exists|=bool(function and ('def '+function+'(') in raw.decode('utf-8'))
        record('dsh-wb-npc-01','npc_stage',f['factId'],'native_function_verified' if exists else 'unresolved',
               {'stageId':stage.get('stageId'),'functionExists':exists,'conditionStatus':'semantic_review_required',
                'rewardCount':len(f.get('rewardEdges',[])),'stagePlacementAssociation':'not_verified'},row['provenance'])
    # Keep one consumable acquisition registry. Reviewed trigger overrides are
    # pinned separately and never inferred from a slot weight or file name.
    review_path=INPUT/'acquisition-reviews.json'
    reviews=json.loads(review_path.read_text(encoding='utf-8')) if review_path.is_file() else {'records':[]}
    review_by_id={r['relationId']:r for r in reviews['records']}
    sources={r['sourceId']:r for r in json.loads((ROOT/'data/v1/entities/formal-occurrence-route-sources.json').read_text(encoding='utf-8'))['sources']}
    def evidence_valid(review):
        for evidence in review.get('evidence',[]):
            source=sources.get(evidence.get('sourceId'),{})
            if source.get('revoked') is True or source.get('status') in {'revoked','withdrawn'}:return False
            path=ROOT/str(source.get('articleTextPath') or '')
            if not path.is_file():return False
            raw=path.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=source.get('articleTextSha256') or evidence.get('needle','') not in raw.decode('utf-8'):return False
        return bool(review.get('evidence'))
    for relation in consumer_relations:
        review=review_by_id.get(relation['id'])
        if review and evidence_valid(review):
            expected=review['endpoint']
            actual,error=native_instance(expected)
            if not actual or len(relation['endpointInstances'])!=1:
                continue
            joined,error=native_instance(relation['endpointInstances'][0])
            if joined and joined['physicalKey']==actual['physicalKey']:
                relation['acquisitionCondition']=review['acquisitionCondition']
                relation['integrationStatus']='trigger_reviewed'
                relation['sourceEvidence'].extend(review['evidence'])
    acquisitions['relations']=[r for r in acquisitions['relations'] if not r['id'].startswith('central-native:')]+consumer_relations
    (ROOT/'data/v1/entities/acquisition-registry.json').write_text(json.dumps(acquisitions,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8',newline='\n')
    summary={}
    for eid,v in sorted(by_entity.items()):
        summary[eid]={'nativeSlotCount':len(v['slots']),'nativeInstanceCount':len(v['physicalKeys']),
                      'domains':sorted(v['domains']),'nativeMapIds':sorted(v['nativeMapIds']),'topologyCandidateCount':v['topologyCandidateCount'],'triggerSemantics':'unresolved' if v['conditionsUnresolved'] else 'not_assessed',
                      'playerRouteable':False}
    out={'schema':'central-native-facts@1','byEntity':summary,'nativeSources':dict(sorted(FILES.items())),
         'countsByDomain':{lane:dict(Counter(r['factStatus'] for r in records if r['lane']==lane)) for lane in sorted({r['lane'] for r in records})},
         'crossDomainInstances':sum(len(v['lanes'])>1 for v in instances.values())}
    (OUT/'native-facts.json').write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    for name,rows in [('native-fact-records',records),('route-native-joins',route_rows),('topology-assertions',topology),('physical-instances',[dict(v,lanes=sorted(v['lanes'])) for v in instances.values()])]:
        (OUT/(name+'.jsonl')).write_text(''.join(canonical(r)+'\n' for r in rows),encoding='utf-8')
    print(json.dumps({'entities':len(summary),'physicalInstances':len(instances),'crossDomainInstances':out['crossDomainInstances'],'counts':out['countsByDomain']},ensure_ascii=False))
    return out

if __name__=='__main__':build()
