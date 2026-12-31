# -*- coding: utf-8 -*-
"""失效模式取证:真实文件系统不配合时,福羊必须诚实,不许假装成功。

场景A 绑定被占位:设备宿主位置被同名文件占住 → 该设备拒绝绑定,退回纯模拟
场景B 挂载点丢失:绑定后宿主目录被外部删掉 → 落地失败、状态回滚、审计留痕
场景B2 恢复:目录重建后同一条指令立刻成功(证明刚才失败的原因是磁盘,不是指令)
场景C 副本被外部删:状态没动 → ctl verify 必须报漂移且退出码 1(可进脚本/CI)
场景D 回执被外部删:状态说回执已到但磁盘无 ack.json → 对账抓出来(不拿内存标志当证据)
场景E 副本被篡改:hash 对不上 + device 串台 → 对账两条都抓
场景F 野副本:磁盘上多出拓扑里没有的宿主目录 → 报出来
场景G 总闸:kill 只停传播,不假装把磁盘副本清了
场景H 回执前置:未绑定/无副本时回执必须被拒(不许凭空造回执)
场景I 写不进:宿主目录里副本文件名被占住 → 落地失败、状态不动、对账报异常
场景J 只读目录:能造出来就验,平台造不出来就诚实标 SKIP(不假装测过)
场景K 人工修复:缺副本/残留副本两个方向都真修好;修不了就报 FAIL;拓扑外设备拒绝
场景L 哈希记账(不变量⑤):感染却无哈希/未感染却留脏哈希都要被对账拓出来且 repair 抹正
场景M 并发写:两控制端基于同一旧状态落盘 → revision 递增且覆盖式踩人被审计拓出来
场景N 未绑定期清理:纯模拟设备被清理时哈希记账跟着清 → 事后绑定对账直接一致(冒烟 flaky 根因)
场景O 跨机(ssh):用 ssh 桩验传输层语义 —— 绑定/落地/回执/对账全走远端通道;
  ssh 不通时对账/修复诚实报失败;host_spec 随 state.json 往返。真 sshd 连通性归活体取证
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fuyang
from fuyang import ST_CLEAN, ST_DORMANT, UNIT_FILE, ACK_FILE

env = dict(os.environ, PYTHONIOENCODING="utf-8")
evidence = []


def note(title, ok, detail="", skip=False):
    evidence.append((title, ok, skip))
    tag = "SKIP" if skip else ("PASS" if ok else "FAIL")
    print(f"[{tag}] {title}  {detail}", flush=True)


def audit_text(fy):
    return "\n".join(fy.c2.audit)


def main():
    tmp = tempfile.mkdtemp(prefix="fuyang_fail_")
    try:
        # ---- 场景A:宿主位置被同名文件占住 → 拒绝绑定 ----
        with open(os.path.join(tmp, "B"), "w", encoding="utf-8") as f:
            f.write("占位:B 的宿主位置被一个文件占了")
        fy = fuyang._new_network()
        fy.bind_real(tmp)
        bound = [n for n, d in fy.devices.items() if d.real]
        note("A 绑定:被文件占住的设备拒绝绑定,其余照常绑定",
             fy.devices["B"].real == "" and len(bound) == len(fy.devices) - 1,
             f"B.real={fy.devices['B'].real!r} 绑定={len(bound)}/{len(fy.devices)}")
        note("A 绑定:未绑定只记为纯模拟,不算对账漂移",
             fy.verify_real()[0] and fy.verify_real()[2]["unbound"] == 1,
             f"stats={fy.verify_real()[2]}")

        # ---- 场景B:绑定后宿主目录被外部删掉 → 落地失败 + 状态回滚 ----
        target = "C"
        d_c = fy.devices[target]
        host_c = d_c.real
        shutil.rmtree(host_c, ignore_errors=True)          # 模拟挂载点丢失
        before = d_c.state
        landed = fy.spread_order("S", [target])
        note("B 落地:宿主目录没了 → 落地失败,状态不动(不假装已落地)",
             target not in landed and d_c.state == before == ST_CLEAN,
             f"landed={landed} state {before}->{d_c.state}")
        note("B 落地:审计留下诚实的失败记录",
             f"落地失败: {target}" in audit_text(fy),
             [l for l in audit_text(fy).splitlines() if "落地失败" in l][:1])

        # ---- 场景B2:目录重建 → 同一条指令立刻成功 ----
        os.makedirs(host_c, exist_ok=True)
        landed2 = fy.spread_order("S", [target])
        note("B2 恢复:目录重建后同一指令即落地(排除指令本身的问题)",
             target in landed2 and os.path.exists(os.path.join(host_c, UNIT_FILE)),
             f"landed={landed2}")
        note("B2 恢复:落地后状态=已落地静默且待回执",
             d_c.state == ST_DORMANT and d_c.pending_ack,
             f"state={d_c.state} pending_ack={d_c.pending_ack}")

        # ---- 场景C:副本被外部删掉但状态没动 → 对账报漂移 + 退出码 1 ----
        ok0, problems0, stats0 = fy.verify_real()
        note("C 对账:当前状态下对账一致(未绑定设备不计漂移)",
             ok0 and stats0["landed"] == 2,
             f"problems={problems0} stats={stats0}")
        os.remove(os.path.join(host_c, UNIT_FILE))
        ok1, problems1, _ = fy.verify_real()
        note("C 对账:磁盘副本被外部删掉 → 报漂移且指向该设备",
             (not ok1) and any(p.startswith(f"{target} ") for p in problems1),
             problems1)
        note("C 对账:漂移被删掉副本后能自愈(重新落地即恢复一致)",
             fy.real_land(d_c, "S", "对账修复") and fy.verify_real()[0])

        # 真跑子进程验证 ctl verify 的退出码
        bak = fuyang.STATE_FILE + ".bak_failtest"
        if os.path.exists(fuyang.STATE_FILE):
            shutil.copy2(fuyang.STATE_FILE, bak)
        fuyang.save_state(fy)
        r = subprocess.run(["python", "fuyang.py", "ctl", "verify"],
                           capture_output=True, env=env, shell=True, cwd=HERE)
        out = (r.stdout or b"").decode("utf-8", "replace")
        note("C2 对账:ctl verify 一致时退出码 0",
             r.returncode == 0 and "VERIFY OK" in out,
             f"exit={r.returncode} first={out.splitlines()[0] if out else ''}")
        os.remove(os.path.join(host_c, UNIT_FILE))
        r2 = subprocess.run(["python", "fuyang.py", "ctl", "verify"],
                            capture_output=True, env=env, shell=True, cwd=HERE)
        out2 = (r2.stdout or b"").decode("utf-8", "replace")
        note("C2 对账:ctl verify 漂移时退出码 1(可进脚本/CI)",
             r2.returncode == 1 and "VERIFY DRIFT" in out2,
             f"exit={r2.returncode} first={out2.splitlines()[0] if out2 else ''}")
        if os.path.exists(bak):
            shutil.move(bak, fuyang.STATE_FILE)

        # ---- 场景D:ack.json 被外部删掉 → 对账抓「状态说回执已到但磁盘没有」 ----
        tmp2 = tempfile.mkdtemp(prefix="fuyang_fail2_")
        fy2 = fuyang._new_network()
        fy2.bind_real(tmp2)
        fy2.spread_order("S", ["A", "E"])
        for n in ("S", "A", "E"):
            fy2.real_ack(n, "取证回执")
        okd0, _, statsd0 = fy2.verify_real()
        note("D 回执:三台回执后对账一致", okd0 and statsd0["acked"] == 3,
             f"stats={statsd0}")
        os.remove(os.path.join(tmp2, "A", ACK_FILE))
        okd1, problemsd1, _ = fy2.verify_real()
        note("D 回执:ack.json 被删 → 对账抓出来(不拿内存标志当证据)",
             (not okd1) and any("ack.json" in p for p in problemsd1), problemsd1)
        note("D 回执:被外部删掉后 pending_ack 不会自己变回来(得重新回执)",
             fy2.devices["A"].pending_ack is False)
        shutil.rmtree(tmp2, ignore_errors=True)

        # ---- 场景E:副本被篡改(hash 串台 + device 串台) ----
        tmp3 = tempfile.mkdtemp(prefix="fuyang_fail3_")
        fy3 = fuyang._new_network()
        fy3.bind_real(tmp3)
        fy3.spread_order("S", ["A"])
        p3 = os.path.join(tmp3, "A", UNIT_FILE)
        with open(p3, encoding="utf-8") as f:
            doc = json.load(f)
        doc["hash"] = "deadbeef"
        doc["device"] = "H"
        with open(p3, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        oke, problemse, _ = fy3.verify_real()
        note("E 内容:副本被篡改(hash + device)→ 对账两条都抓",
             (not oke) and any("hash" in x for x in problemse)
             and any("串台" in x for x in problemse), problemse)
        shutil.rmtree(tmp3, ignore_errors=True)

        # ---- 场景F:野副本(磁盘上多出一个拓扑里没有的宿主目录) ----
        tmp4 = tempfile.mkdtemp(prefix="fuyang_fail4_")
        fy4 = fuyang._new_network()
        fy4.bind_real(tmp4)
        os.makedirs(os.path.join(tmp4, "ZZ"), exist_ok=True)
        okf, problemsf, _ = fy4.verify_real()
        note("F 野副本:多出的宿主目录被抓(没登记的落地也藏不住)",
             (not okf) and any("ZZ" in x for x in problemsf), problemsf)
        shutil.rmtree(tmp4, ignore_errors=True)

        # ---- 场景G:总闸 kill 只停传播,不假装把磁盘副本清了 ----
        tmp5 = tempfile.mkdtemp(prefix="fuyang_fail5_")
        fy5 = fuyang._new_network()
        fy5.bind_real(tmp5)
        fy5.spread_order("S", ["A"])
        fy5.kill()
        note("G 总闸:kill 后磁盘副本仍在(不假装清盘)",
             os.path.exists(os.path.join(tmp5, "S", UNIT_FILE))
             and os.path.exists(os.path.join(tmp5, "A", UNIT_FILE)))
        note("G 总闸:kill 后对账仍一致(状态与磁盘同步改)",
             fy5.verify_real()[0], f"stats={fy5.verify_real()[2]}")
        shutil.rmtree(tmp5, ignore_errors=True)

        # ---- 场景H:回执前置条件 ----
        tmp6 = tempfile.mkdtemp(prefix="fuyang_fail6_")
        fy6 = fuyang._new_network()
        fy6.bind_real(tmp6)
        no_unit = fy6.real_ack("A", "凭空回执")            # 磁盘无副本
        bogus = fy6.real_ack("ZZZ", "拓扑外设备")
        fy6.unbind_real()
        unbound = fy6.real_ack("S", "未绑定却想回执")
        note("H 回执:无副本/拓扑外/未绑定三种凭空回执都被拒",
             no_unit is False and bogus is False and unbound is False,
             f"no_unit={no_unit} bogus={bogus} unbound={unbound}")
        note("H 回执:被拒时不留下任何 ack.json 残骸",
             not any(os.path.exists(os.path.join(tmp6, n, ACK_FILE))
                     for n in fy6.devices))
        shutil.rmtree(tmp6, ignore_errors=True)

        # ---- 场景I:写不进的真实注入(宿主目录里 viral_unit.json 被同名目录占住) ----
        # 这是可跳平台的真 OSError:Windows 的 chmod 对目录往往不生效,
        # 所以不能拿目录只读属性当唯一手段。
        tmp7 = tempfile.mkdtemp(prefix="fuyang_fail7_")
        name7 = "H"
        host7 = os.path.join(tmp7, name7)
        os.makedirs(os.path.join(host7, UNIT_FILE), exist_ok=True)   # 占住副本文件名
        fy7 = fuyang._new_network()
        fy7.bind_real(tmp7)
        d7 = fy7.devices[name7]
        st7 = d7.state
        landed7 = fy7.spread_order("S", [name7])
        note("I 落地:副本文件名被目录占住 → 写不进,状态不动",
             name7 not in landed7 and d7.state == st7 and not d7.pending_ack,
             f"landed={landed7} state={d7.state} pending_ack={d7.pending_ack}")
        note("I 落地:审计记了落地失败,且对账把这份占位当异常报出来",
             f"落地失败: {name7}" in audit_text(fy7)
             and not fy7.verify_real()[0],
             [l for l in audit_text(fy7).splitlines() if "落地失败" in l][:1]
             + fy7.verify_real()[1][:2])
        shutil.rmtree(tmp7, ignore_errors=True)

        # ---- 场景J:目录只读(平台探针:探不出来就诚实标 SKIP,不假装测过) ----
        tmp8 = tempfile.mkdtemp(prefix="fuyang_fail8_")
        name8 = "G"
        host8 = os.path.join(tmp8, name8)
        os.makedirs(host8, exist_ok=True)
        os.chmod(host8, stat.S_IREAD | stat.S_IEXEC)
        locked = True
        try:
            with open(os.path.join(host8, "_probe"), "w", encoding="utf-8") as f:
                f.write("x")
            os.remove(os.path.join(host8, "_probe"))
            locked = False            # 写居然成功了 → chmod 在本平台没锁住目录
        except OSError:
            locked = True
        fy8 = fuyang._new_network()
        fy8.bind_real(tmp8)
        d8 = fy8.devices[name8]
        st8 = d8.state
        landed8 = fy8.spread_order("S", [name8])
        if locked:
            note("J 只读:目录真锁住 → 绑定被拒或落地失败(二者必居其一)",
                 d8.real == "" or (name8 not in landed8 and d8.state == st8),
                 f"real={bool(d8.real)} landed={landed8}")
        else:
            note("J 只读:本平台 chmod 对目录不生效(探针写成功) → 诚实标 SKIP",
                 True, f"落地位={landed8},不计入已验证", skip=True)
        shutil.rmtree(tmp8, ignore_errors=True)
        # ---- 场景K:人工修复入口两个方向都要真修好 ----
        tmp9 = tempfile.mkdtemp(prefix="fuyang_fail9_")
        fy9 = fuyang._new_network()
        fy9.bind_real(tmp9)
        fy9.spread_order("S", ["A"])
        # 正向:磁盘副本被删、状态说感染 → repair 补落
        os.remove(os.path.join(tmp9, "A", UNIT_FILE))
        ok_k0, _, _ = fy9.verify_real()
        fixed_k = fy9.repair_real("A")
        ok_k1, _, _ = fy9.verify_real()
        note("K 修复:缺副本方向 → repair 补落并对账恢复一致",
             (not ok_k0) and ok_k1 and any("A 补落副本" in x for x in fixed_k),
             f"fixed={fixed_k} ok={ok_k1}")
        # 反向:状态已干净、磁盘仍有残留副本 → repair 删掉它
        fy9.devices["A"].state = ST_CLEAN
        stray = os.path.join(tmp9, "A", UNIT_FILE)
        with open(stray, "w", encoding="utf-8") as f:
            json.dump({"device": "A"}, f)
        ok_k2, problems_k2, _ = fy9.verify_real()
        fixed_k2 = fy9.repair_real()
        ok_k3, problems_k3, _ = fy9.verify_real()
        note("K 修复:残留副本方向 → repair 删掉并对账恢复一致",
             (not ok_k2) and ok_k3 and not os.path.exists(stray),
             f"fixed={fixed_k2} before={problems_k2} after={problems_k3}")
        # 修不了的情形①:宿主目录被整个删掉 → 补落写不进,repair 诚实报 FAIL
        shutil.rmtree(os.path.join(tmp9, "E"), ignore_errors=True)
        fy9.devices["E"].state = ST_DORMANT
        fy9.devices["E"].pending_ack = True
        fixed_k3 = fy9.repair_real("E")
        problems_k3 = fy9.verify_real()[1]
        note("K 修复:宿主目录没了 → repair 报 FAIL 且不假装修好(对账仍报漂移)",
             any(x.startswith("FAIL:") for x in fixed_k3)
             and any(x.startswith("E ") for x in problems_k3),
             f"fixed={fixed_k3} problems={problems_k3}")
        os.makedirs(os.path.join(tmp9, "E"), exist_ok=True)
        # 修不了的情形②:ack.json 名字被同名目录占住 → 删残留副本删不干净
        os.makedirs(os.path.join(tmp9, "A", ACK_FILE), exist_ok=True)
        fy9.devices["A"].state = ST_CLEAN
        with open(os.path.join(tmp9, "A", UNIT_FILE), "w", encoding="utf-8") as f:
            json.dump({"device": "A"}, f)
        fixed_k4 = fy9.repair_real("A")
        note("K 修复:残留副本删不干净时同样报 FAIL(不吞失败)",
             any(x.startswith("FAIL:") for x in fixed_k4), fixed_k4)
        for _p in (os.path.join(tmp9, "A", UNIT_FILE),
                   os.path.join(tmp9, "A", ACK_FILE)):
            if os.path.isdir(_p):
                shutil.rmtree(_p, ignore_errors=True)
            elif os.path.exists(_p):
                os.remove(_p)
        # 拓扑外设备
        bogus_fix = fy9.repair_real("ZZZ")
        note("K 修复:拓扑外设备名 → 拒绝并记审计,不报错崩溃",
             any(x.startswith("FAIL:") for x in bogus_fix), bogus_fix)
        shutil.rmtree(tmp9, ignore_errors=True)
        # ---- 场景L:哈希记账必须与感染状态同生死(不变量⑤) ----
        tmp10 = tempfile.mkdtemp(prefix="fuyang_fail10_")
        fy10 = fuyang._new_network()
        fy10.bind_real(tmp10)
        fy10.spread_order("S", ["A"])
        dev_l = fy10.devices["A"]
        # 正向:磁盘副本在、状态说感染、但哈希记账被抹掉 → 对账必须拓出来
        dev_l.copy_hash = ""
        ok_l0, problems_l0, _ = fy10.verify_real()
        fixed_l = fy10.repair_real("A")
        ok_l1, problems_l1, _ = fy10.verify_real()
        note("L 记账:感染却无哈希 → 对账报漂移且 repair 补回记账",
             (not ok_l0) and any("不变量⑤" in p and p.startswith("A ") for p in problems_l0)
             and ok_l1 and any("补回副本哈希记账" in x for x in fixed_l),
             f"before={problems_l0} fixed={fixed_l} after={problems_l1}")
        # 反向:状态已干净、磁盘残留副本+旧哈希 → 卸载副本必须连哈希一起清
        dev_l.state = ST_CLEAN
        dev_l.copy_hash = fuyang.VIRUS_HASH
        ok_l2, problems_l2, _ = fy10.verify_real()
        fixed_l2 = fy10.repair_real("A")
        ok_l3, problems_l3, _ = fy10.verify_real()
        note("L 记账:未感染却留脏哈希 → 对账报漂移且 repair 清掉",
             (not ok_l2) and any("不变量⑤" in p and p.startswith("A ") for p in problems_l2)
             and ok_l3 and dev_l.copy_hash == "",
             f"before={problems_l2} fixed={fixed_l2} after={problems_l3}")
        # 纯记账漂移:磁盘本就干净、只有旧哈希挂着 → repair 直接抹账
        dev_l.copy_hash = fuyang.VIRUS_HASH
        ok_l4, problems_l4, _ = fy10.verify_real()
        fixed_l4 = fy10.repair_real("A")
        ok_l5, problems_l5, _ = fy10.verify_real()
        note("L 记账:磁盘已净只脏账 → repair 清掉脏哈希记账",
             (not ok_l4) and ok_l5 and any("清掉脏哈希记账" in x for x in fixed_l4)
             and dev_l.copy_hash == "",
             f"before={problems_l4} fixed={fixed_l4} after={problems_l5}")
        shutil.rmtree(tmp10, ignore_errors=True)
        # ---- 场景M:两控制端并发写 state.json,踩人必须被审计拓出来 ----
        fy_m0 = fuyang._new_network()
        fuyang.save_state(fy_m0)
        assert json.load(open(fuyang.STATE_FILE, encoding="utf-8"))["revision"] == 1
        fy_ma = fuyang.load_state()
        fy_mb = fuyang.load_state()          # 两个控制端各自载入同一份旧状态
        fy_ma.tick += 1
        fuyang.save_state(fy_ma)             # A 先落盘
        fy_mb.tick += 1
        fuyang.save_state(fy_mb)             # B 再落盘:踩掉 A 的变更
        doc_m = json.load(open(fuyang.STATE_FILE, encoding="utf-8"))
        audit_m = [str(a) for a in doc_m["c2"]["audit"]]
        note("M 并发写:基于旧状态覆盖 → revision 递增且审计拓出「并发写警告」",
             doc_m["revision"] == 3
             and any("并发写警告" in a for a in audit_m),
             f"rev={doc_m['revision']} warn={[a for a in audit_m if '并发' in a]}")
        fy_mc = fuyang.load_state()
        note("M 并发写:重新载入后顺序写不误报",
             fy_mc.loaded_rev == doc_m["revision"]
             and not os.path.exists(fuyang.STATE_FILE + ".lock"),
             f"loaded_rev={fy_mc.loaded_rev}")
        # ---- 场景N:未绑定期被清理 → 哈希记账必须跟着清(gui 冒烟 flaky 的根因) ----
        # 时间线复现:未绑定时落地拿到哈希 → 未绑定时被清理(旧版 real_unland
        # 因 d.real 为空直接返回、漏清哈希) → 绑定后对账才爆「已清理却留脏哈希」。
        fy_n = fuyang._new_network()
        fy_n.spread_order("S", ["A"])               # 纯模拟落地,拿到哈希
        dev_n = fy_n.devices["A"]
        assert dev_n.state == ST_DORMANT and dev_n.copy_hash, "前置:未绑定落地应有哈希"
        dev_n.state = fuyang.ST_CLEANSED            # 清理事件:先改状态再卸载(同主循环)
        fy_n.real_unland(dev_n, "被清理(杀软)")
        note("N 未绑定:纯模拟期被清理 → 哈希记账跟着清",
             dev_n.copy_hash == "", f"hash={dev_n.copy_hash!r}")
        tmp11 = tempfile.mkdtemp(prefix="fuyang_fail11_")
        fy_n.bind_real(tmp11)
        ok_n, problems_n, _ = fy_n.verify_real()
        note("N 未绑定:清理后再绑定 → 对账直接一致(脏账不事后爆)",
             ok_n and not any(p.startswith("A ") for p in problems_n),
             f"problems={problems_n}")
        shutil.rmtree(tmp11, ignore_errors=True)
        # ---- 场景O:跨机(ssh)传输层:用桩取证,ssh 不通就诚实拒绝 ----
        # 桩把远端 POSIX 路径映射到本地临时目录;验的是传输层语义,不是 ssh 本身。
        stub_root = tempfile.mkdtemp(prefix="fuyang_fail12_")
        stub_py = os.path.join(HERE, "ssh_stub.py")
        old_env = {k: os.environ.get(k)
                   for k in ("FUYANG_SSH", "STUB_ROOT", "STUB_FAIL")}
        os.environ["FUYANG_SSH"] = stub_py
        os.environ["STUB_ROOT"] = stub_root
        try:
            fy_o = fuyang._new_network()
            note("O 跨机:bind_ssh 三连探通过 → 绑上且探针不留残留",
                 fy_o.bind_ssh("E", "stub@host", "/fuyang/E")
                 and fy_o.devices["E"].host_spec == "stub@host"
                 and not os.listdir(os.path.join(stub_root, "fuyang", "E")),
                 f"spec={fy_o.devices['E'].host_spec!r}")
            fy_o.spread_order("S", ["E"])
            note("O 跨机:传播=真写远端文件(桩映射到本地目录可证)",
                 fy_o.devices["E"].state == ST_DORMANT
                 and os.path.exists(os.path.join(stub_root, "fuyang", "E", UNIT_FILE)),
                 f"state={fy_o.devices['E'].state}")
            note("O 跨机:回执也真写远端", fy_o.real_ack("E", "跨机回执")
                 and os.path.exists(os.path.join(stub_root, "fuyang", "E", ACK_FILE)))
            ok_o, problems_o, stats_o = fy_o.verify_real()
            note("O 跨机:对账走 ssh 通道通过(hash/回执都经远端读)",
                 ok_o and stats_o["acked"] == 1,
                 f"problems={problems_o} stats={stats_o}")
            # ssh 不通:对账必须诚实(报读不出/无副本),repair 也报 FAIL —— 不假装
            os.environ["STUB_FAIL"] = "1"
            ok_o2, problems_o2, _ = fy_o.verify_real()
            fixed_o = fy_o.repair_real("E")
            note("O 跨机:ssh 不通时对账/修复诚实报失败(不假装一致)",
                 not ok_o2 and any(p.startswith("E ") for p in problems_o2)
                 and any(x.startswith("FAIL:") for x in fixed_o),
                 f"problems={problems_o2[:2]} fixed={fixed_o[:2]}")
            os.environ.pop("STUB_FAIL")
            # host_spec 随 state.json 往返(旧状态文件缺字段按默认值读)
            fuyang.save_state(fy_o)
            back_o = fuyang.load_state()
            note("O 跨机:host_spec 随状态往返",
                 back_o is not None and back_o.devices["E"].host_spec == "stub@host")
            note("O 跨机:unbindssh → 回纯模拟(远端文件保留,只清标志)",
                 fy_o.unbind_ssh("E") and fy_o.devices["E"].real == ""
                 and os.path.exists(os.path.join(stub_root, "fuyang", "E", UNIT_FILE)))
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(stub_root, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    n_pass = sum(1 for _, ok, skip in evidence if ok and not skip)
    n_skip = sum(1 for _, _, skip in evidence if skip)
    n_fail = sum(1 for _, ok, skip in evidence if not ok and not skip)
    print("=" * 68)
    print(f"  失效模式取证: 通过 {n_pass} | 失败 {n_fail} | 跳过 {n_skip}"
          f"(共 {len(evidence)} 条)")
    print("  结论: 磁盘不配合时福羊记失败/报漂移,不会把「没落地」算成落地")
    print("=" * 68)
    print("FAILURE_EVIDENCE_OK" if n_fail == 0 else "FAILURE_EVIDENCE_FAIL")
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())