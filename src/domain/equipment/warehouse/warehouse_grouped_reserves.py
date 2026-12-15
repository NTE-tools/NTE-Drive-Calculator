# 全角色配装后的分组备用选择，只使用本轮冻结的正式属性及公共评分。
from collections import Counter, defaultdict
from math import isfinite

from src.domain.equipment.warehouse.drive_retention import reaches_drive_threshold
from src.domain.localization.catalog import localized_text


# 已审查的元素套用途，以正式套装 ID 连接；跨属性用途必须另有当前角色适配证据。
SUIT_ELEMENT_MAINS = {
    'Suit1': '暗属性异能伤害增强%', 'Suit2': '灵属性异能伤害增强%',
    'Suit3': '魂属性异能伤害增强%', 'Suit4': '咒属性异能伤害增强%',
    'Suit5': '相属性异能伤害增强%', 'Suit6': '光属性异能伤害增强%', 'Suit12': '心灵伤害增强%',
}
OPTION_RULES = {"compact_reserves": {"baseline", "current_tape", "current_drive", "future", "redundant"}}


def wrong_element(item):
    """仅判定已确认元素冲突，心灵和非元素主属性不依赖套装元素。"""
    if item.kind != "tape" or not item.reserve_evidence or not item.suit_id:
        return False
    main = item.main_stat
    if main not in SUIT_ELEMENT_MAINS.values() or main == SUIT_ELEMENT_MAINS["Suit12"]:
        return False
    return (item.suit_id in SUIT_ELEMENT_MAINS and main != SUIT_ELEMENT_MAINS[item.suit_id]
            and not (item.suit_id == "Suit6" and main == SUIT_ELEMENT_MAINS["Suit4"]))


def available_options(rules):
    active = {r.get("smart_kind"): r for r in rules if r.get("enabled")}
    if active.get("baseline", {}).get("action") != "lock":
        return set()
    return {key for key, required in OPTION_RULES.items() if required <= active.keys()}


def valid_stats(stats, count):
    return (len(stats) == count and len(dict(stats)) == count
            and all(key and isfinite(value) and value > 0 for key, value in stats))


_CORE = frozenset(("暴击率%", "暴击伤害%", "伤害增加%"))


def priority_combo(stats):
    """只看三条实际正值副属性。第四条、同款数量和主属性均不影响保护。"""
    values = dict(stats)
    return all(key in values and isfinite(values[key]) and values[key] > 0 for key in _CORE)


# 每个方向只有四个有效副属性，主属性已经在物理分组中确定，不能用于凑数。
_FLAT = ("攻击力", "生命值", "防御力")
_FAMILIES = {"attack": "攻击力%", "health": "生命值%", "defense": "防御力%"}
_AXES = {**_FAMILIES, "reaction": "环合强度", "topple": "倾陷强度"}
_WEIGHTS = {key: _CORE | {stat} for key, stat in _AXES.items()}
_HEAL = {"heal_" + key: frozenset((stat, "环合强度", "倾陷强度"))
         for key, stat in _FAMILIES.items()}


def grouped_future_profiles():
    """一次批量评分。治疗辅助和输出分别排名，固定值不参与任何未来评分。"""
    return [
        {"key": "future:" + key, "weights": {name: 1.0 for name in sorted(names)},
         "main_weights": {"治疗加成": 1.0} if key in _HEAL else None,
         "zero_weight_stats": list(_FLAT), "max_weight": None}
        for key, names in {**_WEIGHTS, **_HEAL}.items()
    ]


def _directions(item, scores):
    """只在同方向命中三条时竞争。其余项记录最接近的用途，以便检查有无实际替代。"""
    names = dict(item.stats).keys()
    healing = item.main_stat == "治疗加成"
    ranks = {}
    hits = {}
    for direction, active in _WEIGHTS.items():
        key = direction
        count = len(active & names)
        if healing and not {"暴击率%", "暴击伤害%"} <= names:
            # 不把增伤折成治疗。纯治疗只比较对应大属性、环合和倾陷，混合输出走双暴模型。
            if direction not in _FAMILIES or _FAMILIES[direction] not in names:
                continue
            key = "heal_" + direction
            count = len(_HEAL[key] & names)
        hits[key] = count
        if count >= 3:
            score = scores.get("future:" + key)
            if score is None or not isfinite(score) or score <= 0:
                return {}, ()
            ranks[key] = (score,)
    if ranks:
        return ranks, ()
    best = max(hits.values(), default=0)
    return {}, tuple(k for k, n in hits.items() if n == best and n > 0)


def _physical_group(item):
    if item.kind == "tape":
        return ("tape", item.suit_id, item.main_stat)
    return ("drive", item.shape_id, tuple(sorted(item.drive_main)))


_DOUBLE_CRIT = frozenset(("暴击率%", "暴击伤害%"))


def _double_signature(item):
    return _physical_group(item), item.quality, tuple(sorted(item.stats))


def _current_roles(item, scores, demands):
    return [role for role in item.eligible_roles if scores.get(role, 0) > 0 and
            (item.kind == "tape" or demands.get(role, {}).get(item.shape_id))]


def _idle_upgrades(item, peers, demands):
    """每个实际用途单独取证。空列表表示不需要加验，空候选组表示该用途没有空闲上位。"""
    stats = dict(item.stats)
    double = _DOUBLE_CRIT <= stats.keys()
    scores = dict(item.scores)
    roles = _current_roles(item, scores, demands)
    full = item.area * 10
    if not double:
        if item.kind != "drive":
            return []
        roles = [role for role in roles if scores[role] >= full * 0.95]
        if not roles:
            return []
    quality = {"Blue": 0, "Purple": 1, "Gold": 2}
    peers = [p for p in peers if quality.get(p.quality, -1) >= quality.get(item.quality, 3)]
    if roles:
        # 满分已经没有更高分，仅允许同品质且每条属性数值完全相同的空闲副本。
        return [tuple(p.uid for p in peers if role in p.eligible_roles and (
            p.score(role) > scores[role] or
            (scores[role] >= full and p.score(role) == scores[role]
             and p.quality == item.quality and dict(p.stats) == stats))) for role in roles]
    # 纯未来用途没有可比较的角色分，逐条保住双暴及全部有效属性，固定攻生防忽略。
    useful = {k: v for k, v in stats.items() if k not in _FLAT}
    return [tuple(p.uid for p in peers if all(
        dict(p.stats).get(k, 0) >= value for k, value in useful.items()))]


def _guard_last_double(items, rows, idle, demands, rule_protection, text_catalog):
    """常规替代已满足后，再保护最高分角色的双暴选择。只给同款之间指定一个固定保留件。"""
    by_uid = {item.uid: item for item in items}
    pending = defaultdict(list)
    for item, row in zip(items, rows):
        groups = row.get("idle_replacements")
        if not groups or not _DOUBLE_CRIT <= dict(item.stats).keys():
            continue
        scores = dict(item.scores)
        roles = _current_roles(item, scores, demands)
        if not roles:
            continue  # 纯未来用途已逐项验证双暴及有效词条。
        best = max(scores[r] for r in roles)
        signature = _double_signature(item)
        copies = {p.uid for p in idle[signature[0]] if _double_signature(p) == signature}
        # 前一轮按角色顺序生成替代组。只从同角色的有效上位中取双暴，避免拼用其他角色的分数。
        required = [tuple(sorted(copies | {uid for uid in group if _DOUBLE_CRIT <= dict(by_uid[uid].stats).keys()}))
                    for role, group in zip(roles, groups, strict=True) if scores[role] == best]
        if all(required):
            for group in required:
                # 若已有必留组是它的子集，保存时已能保证至少留一件。
                if not any(set(existing).issubset(group) for existing in groups):
                    groups.append(group)
            row["replacement_uids"] = sorted(set(row["replacement_uids"]) | copies)
        else:
            pending[signature].append(row)

    for candidates in pending.values():
        # 若全组原本都将弃置，用冻结身份定一件，余下各件保存时必须仍有这个空闲副本。
        usable = [r for r in candidates if not any(action in {"lock", "discard"}
                  for action, _ in rule_protection.get(r["uid"], ()))]
        keeper = min(usable, key=lambda r: r["uid"], default=None)
        for row in candidates:
            if keeper is not None and row is not keeper:
                row["idle_replacements"].append((keeper["uid"],))
                row["replacement_uids"] = sorted({*row["replacement_uids"], keeper["uid"]})
                continue
            row.update(decision="keep", model_decision="keep", dynamic_rule_matches={"future": "keep"},
                       replacement_uids=[], idle_replacements=[], reserve_groups=[], reasons=[
                           localized_text(text_catalog, "warehouse.reserve.last_double",
                                          "最高分角色缺少更高分的空闲双暴件或同款，保留最后一件")])


def _guard_idle_replacements(items, rows, demands, rule_protection, text_catalog):
    # 先冻结本轮确定保留的空闲件，防止两件待弃置装备互为证明或结果依赖输入顺序。
    idle = defaultdict(list)
    for item, row in zip(items, rows):
        if (row["decision"] == "keep" and item.reserve_evidence and valid_stats(item.stats, 4)
                and not (item.equipped or item.locked or item.discarded)
                and not any(action in {"lock", "discard"} for action, _ in rule_protection.get(item.uid, ()))):
            idle[_physical_group(item)].append(item)
    for item, row in zip(items, rows):
        if row["decision"] != "discard" or row["element_conflict"]:
            continue
        groups = _idle_upgrades(item, idle[_physical_group(item)], demands)
        if not groups:
            continue
        if all(groups):
            row["idle_replacements"] = groups
            row["replacement_uids"] = sorted({uid for group in groups for uid in group})
            row["reasons"].append(localized_text(text_catalog, "warehouse.reserve.idle_found",
                                               "各用途都有符合要求的空闲替代"))
        else:
            row.update(decision="keep", model_decision="keep", dynamic_rule_matches={"future": "keep"},
                       replacement_uids=[], reserve_groups=[], reasons=[
                           localized_text(text_catalog, "warehouse.reserve.idle_missing",
                                          "双暴或高分装备缺少空闲上位，保留此件")])
    _guard_last_double(items, rows, idle, demands, rule_protection, text_catalog)


def grouped_reserves(items, policy, baseline, protected, rule_protection, demands, target,
                     incomplete, text_catalog, *, control=False):
    """先固定配装，剩余装备才竞争备用。每个用途单独排名，同一件可以覆盖多种用途。"""
    protected = set(protected) | {uid for uid, rules in rule_protection.items()
                                  if any(action in {'keep', 'lock'} for action, _ in rules)}
    grade = policy.get("grade", {}).get("grade")
    qualified = set()
    pools = defaultdict(list)
    below_threshold = {}
    covered = defaultdict(list)
    held, premium, conflicts, comparable = {}, set(), set(), set()
    for item in items:
        scores = dict(item.scores)
        if (grade and item.kind == "drive" and item.eligible_roles
                and reaches_drive_threshold(max(scores.get(r, 0) for r in item.eligible_roles), item.area, grade)):
            # 得分率是额外硬保护；达标物品不占普通备用名额，也不能在同组压缩时被释放。
            qualified.add(item.uid)
            continue
        if priority_combo(item.stats):
            premium.add(item.uid)
            continue
        if (incomplete or item.uid in baseline or item.uid in protected or item.locked or item.equipped
                or item.discarded or not item.reserve_evidence or not valid_stats(item.stats, 4)):
            continue
        if item.kind == "tape":
            if not item.suit_id or not item.main_stat:
                continue
        elif not item.shape_id or not valid_stats(item.drive_main, 2):
            continue
        group = _physical_group(item)
        if wrong_element(item):
            conflicts.add(item.uid)
            continue
        if (item.kind == "tape" and item.suit_id not in SUIT_ELEMENT_MAINS
                and item.main_stat in SUIT_ELEMENT_MAINS.values() and item.main_stat != SUIT_ELEMENT_MAINS["Suit12"]
                and not item.eligible_roles):
            # 通用或新增套装缺少元素对应关系，不能把缺失当作元素冲突。
            continue
        for role in item.eligible_roles:
            if item.kind == "drive" and not demands.get(role, {}).get(item.shape_id):
                continue
            if scores.get(role, 0) > 0:
                pools[("current_" + item.kind, group, role)].append((item, (scores[role],)))
        # 满分驱动不能仅因某个角色有同分替代就失去最后一份词条组合。
        if item.kind == "drive" and any(scores.get(role, 0) >= item.area * 10 for role in item.eligible_roles):
            comparable.add(item.uid)
            signature = (item.quality, item.area, tuple(sorted(item.drive_main)), tuple(sorted(item.stats)))
            pools[("perfect", group + signature, "perfect")].append((item, ()))
        ranks, weak_directions = _directions(item, scores)
        for direction, rank in ranks.items():
            comparable.add(item.uid)
            pools[("future", group, direction)].append((item, rank))
        if weak_directions:
            below_threshold[item.uid] = (group, weak_directions)

    current, future = [], []
    picked = {}
    for (kind, group, use), members in sorted(pools.items()):
        # 真实角色按各自评分，未来用途按各自方向比较，严格同分以冻结身份打破平局。
        members.sort(key=lambda pair: (tuple(-v for v in pair[1]), pair[0].uid))
        count = 1 if kind == "perfect" else policy[kind]["reserve"]
        chosen = members[:count]
        if kind == "future" and control:
            chosen = []
        selected = [m.uid for m, _ in chosen]
        if kind == "future":
            picked[group, use] = tuple(selected)
        for item, _ in members:
            if item.uid in selected:
                held.setdefault(item.uid, "future" if kind == "perfect" else kind)
            else:
                covered[item.uid].append(tuple(selected))
        bucket = {"bucket": [*group, use], "required_uids": selected, "quota": len(selected)}
        if kind in {"future", "perfect"}:
            future.append(dict(bucket, profile="future:" + use))
        else:
            current.append(dict(bucket, before_best=members[0][1][0]))

    # 低于三条不产生保留名额。不能仅因没有当前适配就弃置，须有同组更合适的实际备用。
    for uid, (group, directions) in below_threshold.items():
        peers = [picked[group, key] for key in directions if (group, key) in picked]
        if len(peers) == len(directions):
            comparable.add(uid)
            covered[uid].extend(peers)

    rows = []
    for item in items:
        uid = item.uid
        matches, reasons = {}, []
        guards = [name for action, name in rule_protection.get(uid, ()) if action in ("keep", "lock")]
        groups = covered.get(uid, [])
        if uid in baseline:
            decision = matches["baseline"] = "lock"
            reasons.append(localized_text(text_catalog, "warehouse.reserve.baseline", "全角色配装所需装备"))
        elif uid in protected or item.equipped or item.locked:
            decision = "keep"
        elif uid in qualified:
            decision = matches["grade"] = "keep"
            reasons.append(localized_text(text_catalog, "warehouse.reserve.grade", "达到驱动保留得分率"))
        elif uid in conflicts:
            decision = matches["redundant"] = "discard"
            reasons.append(localized_text(text_catalog, "warehouse.reserve.wrong_element", "元素伤害主词条与套装不符"))
        elif uid in premium:
            decision = matches["future"] = "keep"
            reasons.append(localized_text(text_catalog, "warehouse.reserve.premium", "双暴与通用增伤组合保护"))
        elif uid in held:
            decision = matches[held[uid]] = "keep"
            reasons.append(localized_text(text_catalog, "warehouse.reserve.selected", "保留为同组备用"))
        elif uid in comparable and groups and (control or all(groups)):
            decision = matches["redundant"] = "discard"
            reasons.append(localized_text(text_catalog, "warehouse.reserve.covered", "同组各用途均已有备用"))
        else:
            decision = "review"
        rows.append(dict(uid=uid, decision=decision, model_decision=decision, dynamic_rule_matches=matches,
                         reasons=reasons, future_guards=guards, replacement_uids=sorted({u for g in groups for u in g}),
                         reserve_groups=groups if decision == "discard" else [], reserve_selected=uid in held,
                         premium_protected=uid in premium, priority_combo=priority_combo(item.stats),
                         element_conflict=uid in conflicts,
                         unmatched_confirmed=item.unmatched_confirmed, grade_qualified=uid in qualified,
                         similar_reserve_trimmed=False, reserve_budget_excluded=False))
    if not control:
        _guard_idle_replacements(items, rows, demands, rule_protection, text_catalog)
    return dict(algorithm="warehouse-grouped-reserves-v2", compact_reserves=True, rows=rows,
                drive_keep_grade=grade, current_buckets=current, future_buckets=future,
                reserve_budget={"target": target}, diversity_budget={}, violations=[],
                counts=dict(Counter(r["decision"] for r in rows)), executable=False)
