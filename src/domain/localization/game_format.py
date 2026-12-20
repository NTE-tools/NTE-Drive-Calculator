# 游戏译文占位符与已审校的格式例外，导出和导入共用。
import hashlib
import re

PARAM = re.compile(r"\{[^{}]*\}|%(?:\d+\$)?[dfs]|</?[\w]+(?:\s[^>]*)?>|</>")


# 逐对核验 1.5.12 的强调标记、词条链接次数差异及韩文书名号。
# 仅当原文与译文同时未变时放行；参数及其他版本仍须通过严格校验。
_REVIEWED_PAIRS = frozenset({
    "08205427d244ad1831684b878d718560079d2868b1b98322601979cacc38b099",  # en GA_Sagiri_starExtra2_des
    "1bcd3b8fb40148b0608c86dfc2631c6136b4a617267dc81500ff2dccfc800e96",  # en GA_Fadia_star2_des
    "432b9f89cf473f81c68be1fb81ff0eb92352499b4a5866eccc1c62cdb44c5c63",  # en GA_Fadia_star5_des
    "2c1454ca43903a556d61393458251eb5db399f0e80904c30732d4cd1797e4498",  # en GA_Fadia_star6_des
    "2d6849d9518fed6365a2a8d89c8b7825a743429b34bb0b38d7eca04bce6589fb",  # ko GA_Fadia_star6_des
    "5ac8d9cfa036bb0c49ebb3c5e726a4ad944f9af6fdcca79fe506893adccae734",  # en GA_Fadia_starExtra1_des
    "ecd0bd6bb074a858cd5c8880619b75d3789d19411a2525430749b2bdb4c0bdaf",  # en GA_daffodill_star5_des
    "fe3c6817c6de7ac0a853ac4be6b9f81063b550886b02775894fbdec55e2aadb8",  # ko Trailclone_exp_Des
    "d18109c1d99187348cb85394e7a7461a5e9d13e7c2de74acd946fd9688681eb9",  # ko DLC_bank_Safety_Des
    "fd673ec9d6c018da16d9468fd4925efe7fec7048c98e1baabbc6d8367adf3a15",  # ko GA_Chiichan_Skill_background
    "9093d14681a27589a7cb88ef3ce62758283743db568769ab866215929f3d6219",  # en GA_Exe_Passive_3_des
    "2939981c35046eeb0733abfc2fccb1280553c437f6b8231481ed58f5091101eb",  # en GA_Fadia_Skill_des
    "5f461eee64c71aaf53550cc06ae4eb0e37d661d6fe50d4acdeaebb89e56dae19",  # en GA_Fadia_UtraSkill_des
    "06bc570743c887a772d721d9206c1b180322c19b7dbcaef5713e6fac1a3b3797",  # ko GameplayAbilityTipsData_Anhunqujuqingjiesuo
    "ab4132b499a7ea43db7d91367fb62e4b887a2cd4ffbab0ac1548355e54f9ba70",  # en GA_Linko_Passive_2_des
})


def compatible_format(source, target):
    left, right = sorted(PARAM.findall(source)), sorted(PARAM.findall(target))
    if left == right:
        return True
    if [v for v in left if not v.startswith("<")] != [v for v in right if not v.startswith("<")]:
        return False
    return hashlib.sha256((source + "\0" + target).encode()).hexdigest() in _REVIEWED_PAIRS
