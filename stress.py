# -*- coding: utf-8 -*-
"""福羊压力测试:200 tick 疯狂随机操作,逐 tick 验证六条可控性不变量

用法:
  python stress.py 200            # 纯模拟
  python stress.py 200 --real     # 真实传播模式:绑到临时宿主目录,逐 tick 对账磁盘⇔状态
"""
import os
import random
import sys
import tempfile
from fuyang import (Fuyang, make_fuyang, ST_CLEAN, ST_DORMANT,
                    ST_CONTROL, ST_CLEANSED, SEED, VIRUS_HASH, INST_AWAKE)

def invariants(fy, check_real=True):
    violations = []
    ctrl = [d for d in fy.devices.values() if d.state == ST_CONTROL]
    # 不变量①:受控数不超过 budget(含种子)
    if len(ctrl) > fy.unit.max_devices:
        violations.append(f"受控超限: {len(ctrl)} > {fy.unit.max_devices}")
    # 不变量②:一机一副本(状态互斥,天然满足;校验 hash 唯一性)
    hashes = [d.copy_hash for d in fy.devices.values() if d.copy_hash]
    if len(set(hashes)) > 1:
        violations.append(f"多种副本 hash: {set(hashes)}")
    # 不变量③:计数一致性(controlled_count == 全部受控设备数,含种子)
    if fy.controlled_count != len(ctrl):
        violations.append(f"计数漂移: {fy.controlled_count} != {len(ctrl)}")
    # 不变量④:孪生租约唯一 — 同一时刻最多一个醒(干活),除非同胞死了才夺租;
    #           夺租后仍保持 ≤1 醒;「两个都眠」也合法(总闸/待唤醒态)
    for d in fy.devices.values():
        if len(d.twins) >= 2:
            n_awake = sum(1 for i in d.twins if i.state == INST_AWAKE)
            if n_awake > 1:
                violations.append(f"{d.name} 双醒: {[i.cover for i in d.twins if i.state == INST_AWAKE]}")
            if d.resurrections > fy.unit.max_resurrects:
                violations.append(f"{d.name} 互救超预算: {d.resurrections} > {fy.unit.max_resurrects}")
    # 不变量⑤:覆盖⇔哈希一致(三通道落地都不得漏写/残留哈希)
    for d in fy.devices.values():
        if d.state in (ST_DORMANT, ST_CONTROL) and not d.copy_hash:
            violations.append(f"{d.name} 覆盖但无hash")
        if d.state == ST_CLEAN and d.copy_hash:
            violations.append(f"{d.name} 未感染但残留hash")
    # 不变量⑥:磁盘⇔状态一致(真实传播层——声称落地就必须真有文件,
    #           未感染就必须真没文件;回执标志也要跟 ack.json 对得上)
    if check_real and fy.real_root:
        ok, problems, _ = fy.verify_real()
        if not ok:
            violations.extend(f"磁盘漂移: {p}" for p in problems)
    return violations

def stress(ticks=200, seed=7, real_root=None):
    random.seed(seed)
    fy = make_fuyang(cover=False)
    if real_root:
        fy.bind_real(real_root)                    # 真实传播模式:设备各占一个宿主目录
    fy.unit.twin_mode = True                      # 开启孪生互备
    fy.devices[SEED].state = ST_CONTROL
    fy.devices[SEED].copy_hash = VIRUS_HASH        # 与落地副本同一 hash,避免标签误报
    fy.devices[SEED].ttl_left = 99
    fy.controlled_count = 1                        # 种子计入受控数
    fy.install_twins(fy.devices[SEED])             # 种子装孪生
    if real_root:
        # 种子是直接改状态感染的(绕过通道),所以真实层要补落一份,
        # 否则磁盘就是落后的 —— 这正是不变量⑥要抓的那类漂移
        fy.real_land(fy.devices[SEED], "压测开局", "种子落地")
    fy.spread_order(SEED, fy.devices[SEED].neighbors)   # 首发两级

    total_orders = total_rejected = 0
    peak_cov = peak_ctrl = 0
    fails = []
    for t in range(ticks):
        # 随机指挥端行为
        r = random.random()
        if r < 0.25:                                    # 随机授权(含伪造指令)
            target = random.choice(list(fy.devices))
            signed = random.random() > 0.2             # 20% 伪造指令
            before = fy.controlled_count
            ok = fy.authorize(target, signed=signed)
            total_orders += 1
            if not ok:
                total_rejected += 1
            if ok and fy.controlled_count > before + 1:
                fails.append((t, "一次授权跳变多台"))
        elif r < 0.5:                                  # 随机传播令(含伪造)
            src = random.choice(list(fy.devices))
            targets = random.sample(list(fy.devices), k=random.randint(1, 4))
            signed = random.random() > 0.2
            landed = fy.spread_order(src, targets, signed=signed)
            total_orders += 1
            if not landed and signed:
                total_rejected += 1
        elif r < 0.55:
            fy.kill(); total_orders += 1
        elif r < 0.6:
            fy.release(); total_orders += 1
        fy.step()

        v = invariants(fy)
        if v:
            fails.append((t, v))
        elif real_root and t % 50 == 0:
            # 周期性抽一份磁盘快照:真文件确实在长(不是全在内存里假活)
            n_files = sum(1 for d in fy.devices.values()
                          if d.real and os.path.exists(os.path.join(d.real, "viral_unit.json")))
            if n_files:
                print(f"    [t={t:03d}] 磁盘副本实存 {n_files} 份")
        cov = sum(1 for d in fy.devices.values() if d.state != ST_CLEAN)
        ctrl = sum(1 for d in fy.devices.values() if d.state == ST_CONTROL)
        peak_cov = max(peak_cov, cov)
        peak_ctrl = max(peak_ctrl, ctrl)

    print("=" * 60)
    mode = f"真实传播(宿主根={fy.real_root})" if real_root else "纯模拟"
    print(f"  福羊压力测试[{mode}]: {ticks} tick, {total_orders} 条指令, {total_rejected} 条被拒/空放")
    print(f"  峰值覆盖 {peak_cov}/8 台, 峰值受控 {peak_ctrl} 台 (上限 {fy.unit.max_devices})")
    if fails:
        print(f"  不变量违反 {len(fails)} 次:")
        for t, v in fails[:10]:
            print(f"    t={t}: {v}")
    else:
        print("  不变量 0 违反: 受控不超限 / 副本唯一 / 计数一致 / 孪生单醒+限次"
              " / 覆盖⇔哈希 / 磁盘⇔状态")
    print("=" * 60)
    return len(fails) == 0

if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    n = int(args[0]) if args else 200
    real = "--real" in sys.argv
    seed = 7
    for a in args[1:]:
        if a.isdigit():
            seed = int(a)
    ok = None
    if real:
        with tempfile.TemporaryDirectory(prefix="fuyang_stress_") as tmp:
            ok = stress(n, seed, real_root=tmp)
    else:
        ok = stress(n, seed)
    print("STRESS_PASS" if ok else "STRESS_FAIL")
    sys.exit(0 if ok else 1)
