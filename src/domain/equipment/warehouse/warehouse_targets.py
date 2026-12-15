# 将冻结建议投影为本次状态目标，供预览、移除复算与采用校验共用。
def recommendation_targets(rows):
    targets={}
    for row in rows:
        if row.get('predecessor_fixed'):
            target = row.get('fixed_state_target')
            before = 'locked' if row.get('original_locked') else 'discarded' if row.get('original_discarded') else 'normal'
            if row.get('state_known', True) and target in {'normal', 'locked', 'discarded'} and target != before:
                targets[row['uid']] = target
            continue
        if row.get('original_locked') or not row.get('state_known',True):
            continue
        if row['decision']=='lock':
            targets[row['uid']]='locked'
        elif row['decision']=='discard' and not row.get('original_discarded') and not row.get('original_equipped'):
            targets[row['uid']]='discarded'
        elif row['decision']=='keep' and row.get('original_discarded'):
            targets[row['uid']]='normal'
    return targets


def discarded_after_targets(rows, targets):
    return {row['uid'] for row in rows
            if targets.get(row['uid'],'discarded' if row.get('original_discarded') else 'normal')=='discarded'}


def preview_summary(result):
    """按整批校验后的净变化计数。评级和未匹配是重叠的证据维度，不累加为库存数。"""
    rows = result["rows"]
    targets = recommendation_targets(rows)
    discarded = discarded_after_targets(rows, targets)
    retained = len(rows) - len(discarded)
    target = result["reserve_budget"]["target"]
    return {
        "retained": retained, "target": target, "excess": max(0, retained - target) if target else 0,
        "discard": sum(s == "discarded" for s in targets.values()),
        "lock": sum(s == "locked" for s in targets.values()),
        "restore": sum(s == "normal" for s in targets.values()),
        "review": sum(r["decision"] == "review" and not r.get("original_discarded") for r in rows),
        "grade": sum(r.get("grade_qualified", False) and r["uid"] not in discarded for r in rows),
        "unmatched": sum(bool(r.get("unmatched_confirmed")) for r in rows),
        "spares": sum(r.get("reserve_selected", False) and r["uid"] not in discarded for r in rows),
        "high": sum(r.get("best_current_grade") == "ACE" and targets.get(r["uid"]) == "discarded" for r in rows),
        "tapes": sum(r.get("kind") == "tape" and targets.get(r["uid"]) == "discarded" for r in rows),
        "drives": sum(r.get("kind") == "drive" and targets.get(r["uid"]) == "discarded" for r in rows),
        "equipped": sum(bool(r.get("original_equipped")) and r["uid"] not in discarded for r in rows),
    }
