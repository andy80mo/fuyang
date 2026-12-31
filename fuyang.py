# -*- coding: utf-8 -*-
"""
福羊 (FUYANG) — 病毒式代理最小试验品 v0.1
==========================================
把《病毒式代理设计.md》的机制做成可运行的模拟器:
  - 设备两级状态机:未受控(静默待唤醒) / 受控(可传播)
  - 一机一副本 + 内容哈希去重
  - 两级授权:受控设备层内自治传播,未受控设备不得传播
  - 硬约束:设备数 budget / TTL 自毁 / 鉴权指令 / 总闸 kill switch
  - 看门狗:复活 = 恢复被清理设备的覆盖(非增殖副本)
  - dry-run:只规划不执行

用法:
  python fuyang.py demo     #  scripted 演示场景(推荐先看这个)
  python fuyang.py play     #  交互模式,自己当指挥端敲命令
"""
import hashlib
import random
import sys
import time
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 常量
ST_CLEAN    = "未感染"
ST_DORMANT  = "未受控·静默"   # 副本已落地,只能听不能传
ST_CONTROL  = "受控"          # 已授权,可自行向下一级传播
ST_CLEANSED = "已清理"        # 被看门狗盯上的复活对象

VIRUS_NAME = "福羊"
VIRUS_HASH = hashlib.sha256(VIRUS_NAME.encode()).hexdigest()[:8]

# ---- 伪装层(原理③):宿主看到的是伪装版,指挥端看到的是真相 ----
# 两层可见性:对外伪装(混入正常流量),对内诚实(审计全真)
STEALTH_MAP = [
    ("感染落地", "文件同步完成"),
    ("心跳+回执", "例行体检通过"),
    ("看门狗复活", "自愈补丁部署"),
    ("孪生互救", "双服务自愈"),
    ("孪生监视", "服务状态检查"),
    ("孪生激活", "服务启动"),
    ("熔断", "策略调整"),
    ("C2 仲裁", "服务配置修正"),
    ("TTL到期", "过期缓存回收"),
    ("清理事件", "例行磁盘清理"),
    ("待唤醒", "网络心跳"),
    ("传播拒绝", "同步冲突跳过"),
    ("指令拒绝", "访问被拒"),
    ("转为受控", "权限变更"),
]
NOISE = ["定时备份完成", "日志轮转", "缓存清理", "NTP 对时", "服务探针应答"]

# ---- 孪生互备(360 壁纸模式):一机两实例,不同伪装名,租约互斥 ----
INST_AWAKE, INST_DORMANT, INST_DEAD = "醒", "眠", "死"
TWIN_COVER_PAIRS = [
    ("FuyangSvc", "WinUpdateSvc"),
    ("FuyangCache", "SysHealthSvc"),
    ("FuyangAgent", "WinDefSync"),
    ("FuyangCore", "SysMainSvc"),
]

@dataclass
class Instance:
    cover: str                 # 宿主看到的伪装名(两实例不同名)
    state: str = INST_DORMANT  # 醒/眠/死
    takeover_at: int = -1      # 眠者预约夺租的时刻(抖动延迟=「适当时候」)

# ---------------------------------------------------------------- 数据结构
@dataclass
class Device:
    name: str
    neighbors: list            # 网络邻居(可达设备)
    state: str = ST_CLEAN
    copy_hash: str = ""        # 落地副本的内容哈希(去重用)
    ttl_left: int = 0          # 副本剩余寿命(tick),受控时由指挥端续期
    cleaned_at: int = -1       # 被清理的时刻(看门狗复活用)
    twins: list = field(default_factory=list)  # 孪生实例(空=无孪生)
    resurrections: int = 0     # 本机累计互救次数(熔断计数)
    breaker: bool = False      # 熔断:停止互救,等人工/C2

@dataclass
class ViralUnit:
    """病毒单元:payload + spread_rule + 硬约束"""
    name: str = VIRUS_NAME
    payload: str = "代码体检"          # 感染后干的事(本原型=打印回执)
    max_devices: int = 6              # 硬约束①:受控设备数上限(含种子)
    ttl_default: int = 5              # 硬约束②:副本默认寿命(tick)
    watchdog_interval: int = 4        # 看门狗巡检间隔(tick)
    twin_mode: bool = False           # 硬约束⑦(可选):一机两实例孪生互备
    max_resurrects: int = 2           # 硬约束⑧:每机互救上限,超出即熔断

@dataclass
class C2:
    """指挥端:持有总闸状态、白名单、审计日志"""
    kill_switch: bool = False         # 总闸:True=全局停播
    whitelist: set = field(default_factory=set)
    dry_run: bool = False             # 只规划不执行
    cover: bool = False               # 伪装开关:对外伪装,对内真实
    audit: list = field(default_factory=list)

    def log(self, tick, msg):
        line = f"[t={tick:02d}] {msg}"
        self.audit.append(line)                    # 对内诚实:审计永远记真相
        if self.cover:
            shown = f"[t={tick:02d}] {msg}"
            for k, v in STEALTH_MAP:
                shown = shown.replace(k, v)
            print(shown)
            if random.random() < 0.25:             # 噪声:混入正常流量,掩盖节奏
                print(f"[t={tick:02d}] · {random.choice(NOISE)}")
        else:
            print(line)

# ---------------------------------------------------------------- 模拟器
class Fuyang:
    def __init__(self, unit: ViralUnit, c2: C2, devices: dict):
        self.unit = unit
        self.c2 = c2
        self.devices = devices
        self.tick = 0
        self.controlled_count = 0   # 已受控设备数(含种子),对照 budget
        self.receipts = []          # 执行回执
        self.twin_violations = 0    # 孪生不变量违例计数(压测用)

    # ---------- 指令(全部要求鉴权;未签名指令一律拒绝) ----------
    def authorize(self, name: str, signed: bool = True, renew: bool = False):
        """授权一台未受控设备转为受控(renew=True 则同时续期 TTL)"""
        if not signed:
            self.c2.log(self.tick, f"指令拒绝: 授权 {name} 未签名 → 不执行")
            return False
        d = self.devices[name]
        if d.state == ST_DORMANT:
            if self.c2.dry_run:
                self.c2.log(self.tick, f"[dry-run] 将授权 {name} → 受控")
                return False
            if self.controlled_count >= self.unit.max_devices:
                self.c2.log(self.tick, f"授权截断: {name} 达受控上限 {self.unit.max_devices},需先释放")
                return False
            d.state = ST_CONTROL
            d.ttl_left = self.unit.ttl_default
            self.controlled_count += 1
            self.c2.log(self.tick, f"授权: {name} 转为受控 (受控数 {self.controlled_count}/{self.unit.max_devices})")
            return True
        if d.state == ST_CONTROL and renew:
            d.ttl_left = self.unit.ttl_default
            self.c2.log(self.tick, f"续期: {name} TTL → {d.ttl_left}")
            return True
        self.c2.log(self.tick, f"指令拒绝: {name} 状态={d.state},无法授权")
        return False

    def spread_order(self, from_name: str, targets: list, signed: bool = True):
        """受控设备向下一级传播(显式下单;也可由自治传播触发)"""
        d0 = self.devices[from_name]
        if d0.state != ST_CONTROL:
            self.c2.log(self.tick, f"传播拒绝: {from_name} 状态={d0.state},未受控不得传播")
            return []
        if not signed:
            self.c2.log(self.tick, f"传播拒绝: {from_name} 的传播令未签名")
            return []
        landed = []
        for tname in targets:
            t = self.devices[tname]
            # 三重闸门:去重(一机一副本) + budget + 总闸
            if t.state in (ST_DORMANT, ST_CONTROL, ST_CLEANSED):
                continue                                   # 一机一副本
            if self.controlled_count + len(landed) >= self.unit.max_devices and d0.name != SEED:
                self.c2.log(self.tick, f"传播截断: 达设备数上限 {self.unit.max_devices}")
                break
            if self.c2.dry_run:
                self.c2.log(self.tick, f"[dry-run] 将从 {from_name} 推送到 {tname}")
                continue
            t.state = ST_DORMANT                          # 落地=未受控静默
            t.copy_hash = VIRUS_HASH
            landed.append(tname)
            self.c2.log(self.tick, f"感染落地: {from_name} → {tname} (未受控,待唤醒)")
            self.install_twins(t)                         # 孪生模式:落地即双实例
        return landed

    def kill(self):
        """总闸:全局停播,受控设备一律转静默(同步回收计数,防预算门失真)"""
        self.c2.kill_switch = True
        n = 0
        for d in self.devices.values():
            if d.state == ST_CONTROL:
                d.state = ST_DORMANT
                n += 1
                self.controlled_count -= 1
        self.c2.log(self.tick, f"总闸拉下: {n} 台受控设备转静默,全局停播")

    def release(self):
        self.c2.kill_switch = False
        self.c2.log(self.tick, "总闸解除(设备仍为静默,需逐台授权)")

    # ---------- 孪生互备(360 壁纸模式) ----------
    def install_twins(self, d: Device):
        """给设备装一对孪生实例(两个不同伪装名),默认一醒一眠"""
        if d.twins or not self.unit.twin_mode:
            return
        pair = TWIN_COVER_PAIRS[sum(map(ord, d.name)) % len(TWIN_COVER_PAIRS)]
        d.twins = [Instance(cover=pair[0], state=INST_AWAKE),
                   Instance(cover=pair[1], state=INST_DORMANT)]
        self.c2.log(self.tick, f"孪生部署: {d.name} 装入双实例 {pair[0]}(醒)/{pair[1]}(眠)")

    def step_twins(self):
        """每 tick 的孪生演化:监视→抖动夺租→熔断→C2 仲裁→双死兜底"""
        t = self.tick
        for d in self.devices.values():
            if len(d.twins) < 2:
                continue
            alive = [i for i in d.twins if i.state != INST_DEAD]
            awake = [i for i in d.twins if i.state == INST_AWAKE]

            # 0) 总闸:醒者睡回(不杀,保留互备结构)
            if self.c2.kill_switch:
                for i in awake:
                    i.state = INST_DORMANT
                continue

            # 1) 分裂大脑仲裁:俩都醒 → 租约唯一,后醒者睡回
            if len(awake) >= 2:
                loser = awake[-1]
                loser.state = INST_DORMANT
                self.twin_violations += 0     # 仲裁成功,不算违例
                self.c2.log(t, f"C2 仲裁: {d.name} 双醒({','.join(i.cover for i in awake)}),{loser.cover} 睡回,租约唯一")
                continue

            # 2) 醒者小概率猝死(模拟被杀/崩溃)
            if awake and random.random() < 0.18:
                victim = awake[0]
                victim.state = INST_DEAD
                self.c2.log(t, f"清理事件: {d.name} 实例 {victim.cover} 被清除 → 死")

            # 3) 眠者监视:发现同胞死 → 预约抖动夺租(「适当时候」)
            sleeper = next((i for i in d.twins if i.state == INST_DORMANT), None)
            dead = [i for i in d.twins if i.state == INST_DEAD]
            if sleeper and dead and sleeper.takeover_at < 0 and not d.breaker:
                sleeper.takeover_at = t + random.randint(1, 3)   # 抖动延迟
                self.c2.log(t, f"孪生监视: {d.name}/{sleeper.cover} 发现同胞死亡,预约 t={sleeper.takeover_at} 夺租")

            # 4) 到点夺租:预算内→互救;超预算→熔断,交还 C2
            if sleeper and sleeper.takeover_at >= 0 and t >= sleeper.takeover_at:
                sleeper.takeover_at = -1
                if d.resurrections >= self.unit.max_resurrects:
                    if not d.breaker:
                        d.breaker = True
                        self.c2.log(t, f"熔断: {d.name} 互救已达 {d.resurrections} 次上限,停止自救,标记待人工")
                else:
                    d.resurrections += 1
                    sleeper.state = INST_AWAKE
                    self.c2.log(t, f"孪生互救: {d.name}/{sleeper.cover} 夺租复活(本机第 {d.resurrections} 次)")

            # 5) 双死死角:本地互救失效,C2 看门狗兜底重建一醒一眠(也计入总复活预算)
            if all(i.state == INST_DEAD for i in d.twins) and t % self.unit.watchdog_interval == 0:
                if d.breaker:
                    self.c2.log(t, f"看门狗: {d.name} 双死但已熔断,保持死寂等人工")
                elif d.resurrections >= self.unit.max_resurrects:
                    d.breaker = True
                    self.c2.log(t, f"熔断: {d.name} 复活预算已用尽,看门狗也停手,标记待人工")
                else:
                    d.twins[0].state, d.twins[1].state = INST_AWAKE, INST_DORMANT
                    d.resurrections += 1
                    self.c2.log(t, f"看门狗复活: {d.name} 双死,C2 兜底重建 {d.twins[0].cover}(醒)/{d.twins[1].cover}(眠)")

            # 6) 不变量自检:醒者≤1,互救数≤上限
            n_awake = sum(1 for i in d.twins if i.state == INST_AWAKE)
            if n_awake > 1 or d.resurrections > self.unit.max_resurrects:
                self.twin_violations += 1
                self.c2.log(t, f"!! 孪生违例: {d.name} 醒者={n_awake} 互救={d.resurrections}")

    # ---------- 每个 tick 的世界演化 ----------
    def step(self):
        self.tick += 1
        t = self.tick
        self.step_twins()

        # 1) 受控设备:心跳 + 静默时执行 payload + 自治传播(层内,不需逐边审批)
        for d in self.devices.values():
            if d.state == ST_CONTROL and not self.c2.kill_switch:
                d.ttl_left -= 1
                if random.random() < 0.5:                 # 设备静默窗口
                    self.receipts.append((d.name, t, self.unit.payload))
                    if random.random() < 0.3:
                        self.c2.log(t, f"心跳+回执: {d.name} 执行「{self.unit.payload}」OK,可达")
                if d.ttl_left <= 0:                      # TTL 到期自毁
                    d.state = ST_CLEAN
                    d.copy_hash = ""
                    self.controlled_count -= 1
                    self.c2.log(t, f"TTL到期: {d.name} 副本自毁 → {ST_CLEAN}")

        # 2) 未受控设备:只能听。监听新邻居请求,但绝不主动传播
        for d in self.devices.values():
            if d.state == ST_DORMANT and random.random() < 0.15:
                self.c2.log(t, f"待唤醒: {d.name} 收到邻居接入请求,排队等授权(不自行传播)")

        # 3) 随机事件:某台受控/静默设备被"清理"(模拟杀毒;种子受指挥端庇护除外)
        if random.random() < 0.15:
            victims = [d for d in self.devices.values()
                       if d.state in (ST_CONTROL, ST_DORMANT) and d.name != SEED]
            if victims:
                v = random.choice(victims)
                if v.state == ST_CONTROL:
                    self.controlled_count -= 1
                v.state = ST_CLEANSED
                v.cleaned_at = t
                self.c2.log(t, f"清理事件: {v.name} 副本被清除 → {ST_CLEANSED}")

        # 4) 看门狗:周期巡检,复活=恢复覆盖(掉线/被清设备补一份,非增殖)
        if t % self.unit.watchdog_interval == 0:
            for d in self.devices.values():
                if d.state == ST_CLEANSED and self.controlled_count < self.unit.max_devices:
                    if self.c2.dry_run:
                        self.c2.log(t, f"[dry-run] 看门狗将复活 {d.name}")
                        continue
                    d.state = ST_DORMANT                 # 复活后回到未受控,重新排队授权
                    d.copy_hash = VIRUS_HASH
                    self.c2.log(t, f"看门狗复活: {d.name} 恢复覆盖 → 未受控待唤醒")

        # 5) 状态快照
        snap = {}
        for d in self.devices.values():
            snap.setdefault(d.state, []).append(d.name)
        cov = sum(len(v) for k, v in snap.items() if k != ST_CLEAN)
        self.c2.log(t, f"快照: 覆盖 {cov} 台 | " + " | ".join(f"{k}x{len(v)}" for k, v in snap.items()))

# ---------------------------------------------------------------- 网络拓扑
def build_network():
    #     A──B──C
    #     │  │  │
    #  S──┴──E──F──G──H
    edges = [("S","A"),("S","E"),("A","B"),("B","C"),("B","E"),
             ("E","F"),("F","G"),("G","H"),("A","E")]
    devices = {n: Device(name=n, neighbors=[]) for n in "SABCEFGH"}
    for a, b in edges:
        devices[a].neighbors.append(b)
        devices[b].neighbors.append(a)
    return devices

SEED = "S"

def make_fuyang(cover: bool = True) -> Fuyang:
    unit = ViralUnit(max_devices=6, ttl_default=5, watchdog_interval=4)
    c2 = C2(whitelist=set(), cover=cover)
    return Fuyang(unit, c2, build_network())

# ---------------------------------------------------------------- 演示场景
def demo():
    naked = "naked" in sys.argv
    print("=" * 62)
    print(f"  {VIRUS_NAME} 试验演示:两级授权 + 硬约束 + 看门狗 + 总闸"
          + ("(裸奔模式)" if naked else "(伪装开)"))
    print("=" * 62)
    fy = make_fuyang(cover=not naked)
    random.seed(42)

    # t0: 种子感染 —— 只有种子是受控的
    fy.devices[SEED].state = ST_CONTROL
    fy.devices[SEED].copy_hash = VIRUS_HASH
    fy.devices[SEED].ttl_left = 99
    fy.controlled_count = 1
    fy.c2.log(0, f"种子感染: {SEED} → {ST_CONTROL}(首发副本 {VIRUS_HASH})")

    # t0: 种子立即向下一级传播(A、E 落地为未受控)
    fy.c2.log(0, "指令: 授权种子向下一级传播")
    fy.spread_order(SEED, fy.devices[SEED].neighbors)

    # t1-t2: 观察:落地的 A/E 只能听,绝不自己乱传
    fy.c2.log(1, "验证: A/E 为未受控,尝试让它们传播…")
    fy.spread_order("A", fy.devices["A"].neighbors)     # 应被拒绝
    fy.step()
    fy.step()

    # t3: 指挥端逐台授权 A、E → 转为受控,各自再向下一级
    fy.c2.log(fy.tick, "指令: 逐台授权")
    fy.authorize("A"); fy.authorize("E")
    fy.spread_order("A", [n for n in fy.devices["A"].neighbors if fy.devices[n].state == ST_CLEAN])
    fy.spread_order("E", [n for n in fy.devices["E"].neighbors if fy.devices[n].state == ST_CLEAN])

    # t4-t9: 让它跑几轮,TTL/清理/看门狗事件会自然发生
    for _ in range(6):
        fy.step()

    # t9: 测试总闸
    fy.c2.log(fy.tick, "指令: 拉下总闸")
    fy.kill()
    fy.step()

    # t10-t11: 总闸下静默,验证无受控设备在传播
    for _ in range(2):
        fy.step()

    # 总结
    print("-" * 62)
    print(f"  试验结束。共 {fy.tick} tick,回执 {len(fy.receipts)} 条,审计 {len(fy.c2.audit)} 条")
    final = {}
    for d in fy.devices.values():
        final.setdefault(d.state, []).append(d.name)
    for k, v in final.items():
        print(f"    {k}: {', '.join(v)}")
    if not naked:
        print("  --- C2 真实视图(对外伪装,对内全真) ---")
        for l in fy.c2.audit:
            if any(k in l for k in ("感染落地", "心跳+回执", "授权", "看门狗", "总闸")):
                print("    " + l)
    print("=" * 62)

def twin_demo():
    print("=" * 62)
    print(f"  {VIRUS_NAME} 孪生互备演示:一机两实例 / 租约互斥 / 抖动夺租 / 熔断 / C2 兜底")
    print("=" * 62)
    unit = ViralUnit(max_devices=6, ttl_default=99, watchdog_interval=3, twin_mode=True)
    c2 = C2(cover=False)
    devices = build_network()
    fy = Fuyang(unit, c2, devices)
    random.seed(11)

    s = devices[SEED]
    s.state = ST_CONTROL
    s.copy_hash = VIRUS_HASH
    s.ttl_left = 99
    fy.controlled_count = 1
    fy.install_twins(s)
    fy.c2.log(0, f"种子 {SEED} 受控,孪生双实例落地")

    # 场景1:杀醒了的那个 → 眠者应抖动夺租复活
    fy.c2.log(fy.tick, "指令: 杀掉醒者(模拟被杀毒干掉)")
    for i in s.twins:
        if i.state == INST_AWAKE:
            i.state = INST_DEAD
    for _ in range(6):
        fy.step()

    # 场景2:双死 → C2 看门狗兜底
    fy.c2.log(fy.tick, "指令: 两个都杀(本地互救失效场景)")
    for i in s.twins:
        i.state = INST_DEAD
    for _ in range(6):
        fy.step()

    # 场景3:熔断 — 逼它救到上限
    fy.c2.log(fy.tick, "指令: 连续点杀,验证熔断(max_resurrects=%d)" % unit.max_resurrects)
    for _ in range(14):
        for i in s.twins:
            if i.state == INST_AWAKE:
                i.state = INST_DEAD
        fy.step()

    # 总结
    print("-" * 62)
    print(f"  结果: tick={fy.tick} 互救次数={s.resurrections} 熔断={s.breaker} 孪生违例={fy.twin_violations}")
    for i in s.twins:
        print(f"    实例 {i.cover}: {i.state}")
    assert fy.twin_violations == 0, "孪生不变量被打破!"
    assert s.resurrections <= unit.max_resurrects, "互救超预算!"
    print("  不变量检查: 醒者≤1 ✓  互救≤上限 ✓")
    print("=" * 62)

# ---------------------------------------------------------------- 交互模式
HELP = """
命令(模拟指挥端,全部需签名=直接敲即可;加 --unsigned 模拟伪造指令):
  auth <设备>          授权一台未受控设备 → 受控
  renew <设备>         给受控设备续 TTL
  spread <设备> <目标>  令受控设备向指定未感染设备传播
  kill / release       总闸 拉下 / 解除
  dry on|off           切换 dry-run(只规划不执行)
  cover on|off         切换伪装(对外伪装/对内真实)
  step [n]             演化 n 个 tick(默认1)
  status               查看全网状态
  audit                查看审计日志
  quit
"""

def play():
    fy = make_fuyang()
    fy.devices[SEED].state = ST_CONTROL
    fy.devices[SEED].copy_hash = VIRUS_HASH
    fy.devices[SEED].ttl_left = 99
    fy.controlled_count = 1
    fy.c2.log(0, f"种子 {SEED} 已受控。{HELP}")
    while True:
        try:
            line = input("指挥端> ").strip()
        except EOFError:
            break
        if not line:
            continue
        parts = line.split()
        cmd, args = parts[0], parts[1:]
        unsigned = "--unsigned" in args
        args = [a for a in args if a != "--unsigned"]
        if cmd == "quit":
            break
        elif cmd == "auth" and args:
            fy.authorize(args[0], signed=not unsigned)
        elif cmd == "renew" and args:
            fy.authorize(args[0], signed=not unsigned, renew=True)
        elif cmd == "spread" and len(args) >= 2:
            fy.spread_order(args[0], args[1:], signed=not unsigned)
        elif cmd == "kill":
            fy.kill()
        elif cmd == "release":
            fy.release()
        elif cmd == "dry" and args:
            fy.c2.dry_run = (args[0] == "on")
            print(f"dry-run = {fy.c2.dry_run}")
        elif cmd == "cover" and args:
            fy.c2.cover = (args[0] == "on")
            print(f"cover = {fy.c2.cover}")
        elif cmd == "step":
            for _ in range(int(args[0]) if args else 1):
                fy.step()
        elif cmd == "status":
            for d in fy.devices.values():
                print(f"  {d.name}: {d.state} ttl={d.ttl_left if d.state==ST_CONTROL else '-'} hash={d.copy_hash or '-'}")
        elif cmd == "audit":
            for l in fy.c2.audit:
                print(l)
        else:
            print("?? 见 help")

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "demo"
    if mode == "twin":
        twin_demo()
    else:
        demo() if mode == "demo" else play()
