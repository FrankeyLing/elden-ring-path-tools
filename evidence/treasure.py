"""Replay host-side treasure branches against the shared event index.
用共享事件索引复验玩家世界中的遗物分支。
"""

from dataclasses import dataclass

from events import EventIndex, lot_chain

TREASURE = (2004, 37)
FLAG_SET = (2003, 69)


@dataclass(frozen=True, slots=True)
class Branch:
    root: int
    required: tuple[int, ...]
    collected: int
    action: str = ""
    prerequisite: str = ""


# These are quest states, not assumptions about a player's progress.
# 下列标志描述任务分支。玩家的实际进度由玩家确认。
BRANCHES = {
    1037530700: Branch(114410, (14009267,), 400441,
                       "回到格密尔火山的亚兹勒赐福旁，在他原来坐的位置拾取遗物。",
                       "在魔法学院大书库门前协助瑟濂，推进任务直到她回到大书库。"),
    31110700: Branch(114310, (14009267, 1044369228), 400431),
    1039440711: Branch(104510, (3451, 3443, 1039449316), 400451),
    11100770: Branch(113700, (4205, 4203), 400370),
    1034500741: Branch(111500, (3617, 3603), 400158,
                       "在菈妮魔法师塔外击败已经敌对的布莱泽，调查他倒下的位置。",
                       "先完成菈妮的委托，等布莱泽回到塔外并与你敌对。"),
    1049530700: Branch(111610, (3631, 3623), 400164,
                       "如果决定击败夏玻利利，先听完他的对话，再在他倒下的位置拾取遗物。",
                       "夏玻利利在巨人山顶的萨米尔废墟赐福附近现身。击败他会结束他在此处的对话。"),
}


def reaches(sequence, flags: set[int]) -> bool:
    """Check a single pass through a reviewed host event with stable input flags.
    在输入标志不变时复验一次已核查的本地主机事件。
    """
    groups = {}
    flags = set(flags)
    pos = 0
    while pos < len(sequence):
        step = sequence[pos]
        pos += 1
        op, args = step.opcode, step.values
        if op == TREASURE:
            return True
        if op[0] == 1014 or op in {
            (1003, 13), (1003, 14), (1001, 1), (2000, 2), (2003, 18), (2005, 3),
            (2004, 2), (2004, 5), (2004, 8), (2004, 12), (2004, 29), (2004, 30),
            (2004, 39), (2004, 55),
        }:
            continue
        if step.patches:
            raise ValueError(f"Dynamic branch at {step.location}")
        if op == (2003, 66):
            (flags.add if args[2] else flags.discard)(args[1])
            continue
        if op == (1000, 4):
            return False
        if op == (1000, 0):
            if groups[args[1]] != bool(args[0]):
                return False
            continue
        if op == (1000, 103):
            active = True
        elif op in {(3, 0), (1003, 1), (1003, 2), (1003, 101)} and args[2] == 0 and args[1] in (0, 1):
            active = (args[3] in flags) == bool(args[1])
        elif op in {(0, 0), (1000, 1), (1000, 101)}:
            active = (args[2] == 0 or groups[args[2]]) == bool(args[1])
        else:
            raise ValueError(f"Unreviewed instruction at {step.location}")

        target = args[0]
        if op in {(3, 0), (0, 0)}:
            if target == 0:
                if not active:
                    return False
                continue
            if target > 0:
                groups[target] = groups.get(target, True) and active
            else:
                groups[target] = groups.get(target, False) or active
        elif active:
            if op == (1003, 2):
                return False
            if op[1] == 1:
                pos += target
            else:
                pos = next(i + 1 for i in range(pos, len(sequence)) if sequence[i].opcode == (1014, target))
    return False


def verify_states(index: EventIndex, dialogue: dict):
    writers = {(r.site.file, r.site.event, r.values[1]) for r in index.resolve(FLAG_SET)
               if r.values[0] == 0 and r.values[2] == 1}
    for event, flag in ((3479, 14009267), (3459, 3451), (3459, 1039449316), (4219, 4205),
                        (4219, 4203), (3619, 3617), (3639, 3631)):
        if ("common", event, flag) not in writers:
            raise ValueError(f"Missing quest transition {event}/{flag}")
    jarburg = "m60_39_44_00"
    waiting = {(r.instruction.location.file, r.instruction.location.event, r.values[3])
               for r in index.resolve((3, 0)) if r.values[1:3] == (1, 0)}
    if ((jarburg, 1039443712, 3443) not in writers or (jarburg, 1039443712, 1039449315) not in waiting
            or ("common", 3459, 1039449285) not in waiting):
        raise ValueError("Missing Jarburg transition")
    for script, flag in ((316006000, 1044369228), (314006000, 1039449315), (226006000, 1039449285)):
        lines = dialogue[f"m60_00_00_00/t{script}.py"]
        if not any(line.strip() == f"SetEventFlag({flag}, FlagState.On)" for line in lines):
            raise ValueError(f"Missing dialogue transition {script}/{flag}")

    # The death check and flag write must belong to the same invocation.
    # 同一次事件调用必须同时包含死亡检查和对应标志的写入。
    deaths = {r.site: r.values[1] for r in index.resolve((4, 0))
              if r.instruction.location.event == 90005702 and r.values[2] == 1}
    transitions = {(deaths[r.site], r.values[1]) for r in index.resolve(FLAG_SET)
                   if r.site in deaths and r.values[2] == 1}
    if not {(1034500741, 3603), (1049530700, 3623)} <= transitions:
        raise ValueError("Missing hostile encounter transition")


def reviewed(index: EventIndex, dialogue: dict):
    if not dialogue:
        return {}
    verify_states(index, dialogue)
    result = {}
    for call in index.resolve(TREASURE):
        actor = call.values[0]
        if actor not in BRANCHES:
            continue
        branch = BRANCHES[actor]
        location = call.instruction.location
        steps = index.events[location.file, location.event]
        flags = set(branch.required)
        alternatives = [flags - {flag} for flag in flags]
        if actor == 31110700:
            alternatives.append({14009263})
            if not reaches(steps, {14009263, 14009267}):
                raise ValueError("Missing second report to Sellen")
        if actor in (31110700, 1037530700):
            alternatives.append(flags | {branch.collected})
        if (call.site.event != 0 or location.file != call.site.file
                or sum(step.opcode == TREASURE for step in steps) != 1
                or not reaches(steps, flags) or any(reaches(steps, other) for other in alternatives)):
            raise ValueError(f"Invalid treasure branch at {location}")
        result[location.file, actor] = (branch, location)
    if len(result) != len(BRANCHES) or {actor for _, actor in result} != BRANCHES.keys():
        raise ValueError("Missing quest treasure invocation")
    return result


def fixed_stack(table, roots, rows, branch, product):
    first, last = branch.root, product["lot"]
    if last not in lot_chain(first, rows, roots):
        return False
    for number in range(first, last + 1):
        flag, slots = table[str(number)]
        if flag != branch.collected or len(slots) != 1 or slots[0][2:] != [1, 1, 1000]:
            return False
    return True
