# -*- coding: utf-8 -*-
"""
福羊 (FUYANG) — 病毒式代理最小试验品 v0.2.1
==========================================
把《病毒式代理设计.md》的机制做成可运行的模拟器:
  - 设备两级状态机:未受控(静默待唤醒) / 受控(可传播)
  - 一机一副本 + 内容哈希去重
  - 三条传播通道:主动推送 / 被动接收(鉴权) / 载体传递(跨邻接)
  - 两级授权:受控设备层内自治传播,未受控设备不得传播
  - 硬约束:设备数 budget / TTL 自毁 / 鉴权指令 / 总闸 kill switch
  - 看门狗:复活 = 恢复被清理设备的覆盖(非增殖副本)
  - 孪生互备:一机两实例租约互斥(360 壁纸式)
  - 伪装三层:命名层 + 时机抖动(beacon 相位) + 流量形状(成簇突发)
  - dry-run:只规划不执行
  - 控制端外化:全网状态落盘 state.json,ctl(任意会话)/ GUI 两条控制通道互为主备
  - 真实传播:设备可绑真实宿主目录,落地=真写文件,回执=真落 ack.json,
    并可随时做「磁盘⇔状态」对账(ctl verify),状态不许比磁盘乐观

用法:
  python fuyang.py demo     #  scripted 演示场景(推荐先看这个)
  python fuyang.py chan     #  三通道 + 伪装专题演示
  python fuyang.py twin     #  孪生互备专题
  python fuyang.py play     #  交互模式,自己当指挥端敲命令
  python fuyang.py ctl ...  #  无会话控制端:状态落盘 state.json,任何会话/脚本可接管
  python gui.py             #  桌面 GUI 控制端(独立于 Jcode 会话)
"""
import hashlib
import json
import os
import random
import subprocess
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

# ---- 真实传播层:把模拟设备绑到真实宿主目录,落地=真写文件 ----
REAL_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hosts")
UNIT_FILE = "viral_unit.json"   # 落地副本本体(病毒单元)
ACK_FILE  = "ack.json"          # 宿主回执(副本自证:真收到、真跑过)

# ---- 跨机传输(ssh):宿主可以在远端机器上,文件操作经 ssh 落盘 ----
# FUYANG_SSH 可替换 ssh 命令(测试用桩);探不出来就诚实拒绝绑定,不假装。
_SSH_PROBE_CACHE = {}

def ssh_base() -> list:
    """ssh 调用前缀:环境变量 FUYANG_SSH 可替换(取证用桩),缺省真 ssh"""
    parts = os.environ.get("FUYANG_SSH", "ssh").split()
    if parts and parts[-1].endswith(".py"):
        parts = [sys.executable] + parts
    return parts

def ssh_available() -> bool:
    """探 ssh 在不在。探不出来 = False(诚实),不抛异常不假装"""
    key = " ".join(ssh_base())
    if key not in _SSH_PROBE_CACHE:
        try:
            r = subprocess.run(ssh_base() + ["-V"],
                               capture_output=True, timeout=10)
            _SSH_PROBE_CACHE[key] = (r.returncode == 0)
        except (OSError, subprocess.TimeoutExpired):
            _SSH_PROBE_CACHE[key] = False
    return _SSH_PROBE_CACHE[key]

def shq(s: str) -> str:
    """POSIX 单引号包裹(防路径里空格/特殊字符被壳吃掉)"""
    return "'" + s.replace("'", "'\\''") + "'"

def ssh_target(spec: str) -> list:
    """user@host[:port] → ssh 目标参数。Windows OpenSSH 不认 [user@host]:port,
    只认分开的 -p;所以端口在这里拆,拼成 [..., '-p', port, host]。
    不带端口就原样返回(纯 user@host / host)。"""
    host, sep, port = spec.rpartition(":")
    if sep and host and port.isdigit() and ("@" in spec or ":" not in host):
        return ["-p", port, host]
    return [spec]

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
    ("被动接收", "入站同步"),
    ("请求拒绝", "入站请求被拒"),
    ("载体同步", "仓库同步"),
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
    beacon_phase: int = -1     # beacon 相位(时机抖动伪装,懒初始化)
    real: str = ""             # 真实宿主目录(空=纯模拟,非空=落地写真文件)
    host_spec: str = ""        # 跨机宿主 user@host(空=本地目录;非空=d.real 是远端路径,经 ssh 传输)
    pending_ack: bool = False  # 真副本已落地但宿主回执未到(C2 不当成已确认)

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
    beacon_interval: int = 4          # 伪装:beacon 周期(相位逐机错开)

@dataclass
class C2:
    """指挥端:持有总闸状态、白名单、审计日志"""
    kill_switch: bool = False         # 总闸:True=全局停播
    whitelist: set = field(default_factory=set)
    dry_run: bool = False             # 只规划不执行
    cover: bool = False               # 伪装开关:对外伪装,对内真实
    shape: bool = False               # 流量形状伪装:事件成簇突发,非均匀节奏
    audit: list = field(default_factory=list)
    _pending: list = field(default_factory=list)   # 形状伪装待发事件
    _last_tick: int = 0

    def log(self, tick, msg):
        line = f"[t={tick:02d}] {msg}"
        self.audit.append(line)                    # 对内诚实:审计永远记真相
        self._last_tick = tick
        if self.cover:
            shown = f"[t={tick:02d}] {msg}"
            for k, v in STEALTH_MAP:
                shown = shown.replace(k, v)
            if self.shape:
                self._pending.append(shown)        # 攒批:成簇发射
                self._flush(force=len(self._pending) >= 6)
            else:
                print(shown)
                if random.random() < 0.25:         # 噪声:混入正常流量,掩盖节奏
                    print(f"[t={tick:02d}] · {random.choice(NOISE)}")
        else:
            print(line)

    def _flush(self, force=False):
        """流量形状:成簇突发 + 可变噪声垫场,外界看不出稳定节拍"""
        if not self._pending or (not force and random.random() > 0.5):
            return
        for _ in range(random.randint(0, 2)):      # 突发前的噪声垫场
            print(f"[t={self._last_tick:02d}] · {random.choice(NOISE)}")
        while self._pending:
            shown = self._pending.pop(0)
            print(shown)
            if random.random() < 0.2:
                print(f"[t={self._last_tick:02d}] · {random.choice(NOISE)}")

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
        self.carrier_holder = ""    # 载体当前所在设备(空=未拾取)
        self.carrier_infected = False  # 载体是否已携带副本
        self.watchdog_next = unit.watchdog_interval   # 下次看门狗巡检(带抖动)
        self.real_root = ""            # 真实宿主根目录(空=纯模拟)
        self.loaded_rev = 0            # 载入时 state.json 的 revision(并发写检测用)
        self.fresh = True              # 新局(ctl new):不继承旧 revision,不报并发警告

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
            if not self.real_land(t, from_name, "主动推送"):
                continue                                   # 真实写不进 → 本次不落地(不假装)
            t.state = ST_DORMANT                          # 落地=未受控静默
            t.copy_hash = VIRUS_HASH
            landed.append(tname)
            self.c2.log(self.tick, f"感染落地: {from_name} → {tname} (未受控,待唤醒)")
            self.install_twins(t)                         # 孪生模式:落地即双实例
        return landed

    # ---------- 通道②:被动接收(未感染方主动请求,副本鉴权后落一份) ----------
    def passive_receive(self, requester: str, host: str, signed: bool = True):
        """被动接收:未感染设备主动连入已感染副本,鉴权通过才落副本。
        鉴权失败(未签名)→拒;总闸/dry-run/去重同样生效。"""
        r, h = self.devices[requester], self.devices[host]
        if h.state not in (ST_DORMANT, ST_CONTROL):
            self.c2.log(self.tick, f"请求拒绝: {host} 尚未感染,无法接收 {requester}")
            return False
        if not signed:
            self.c2.log(self.tick, f"请求拒绝: {requester} 接入请求未鉴权 → 拒")
            return False
        if r.state != ST_CLEAN:
            self.c2.log(self.tick, f"去重: {requester} 已有副本,被动接收跳过")
            return False
        if self.c2.kill_switch:
            self.c2.log(self.tick, f"请求拒绝: 总闸拉下,{requester} 接入请求停播")
            return False
        if self.c2.dry_run:
            self.c2.log(self.tick, f"[dry-run] 被动接收将向 {requester} 落副本")
            return False
        if not self.real_land(r, f"{host}(被动)", "被动接收"):
            return False
        r.state = ST_DORMANT
        r.copy_hash = VIRUS_HASH
        self.c2.log(self.tick, f"被动接收: {requester} → {host} 请求鉴权通过,落副本(未受控,待唤醒)")
        self.install_twins(r)
        return True

    # ---------- 通道③:载体传递(ViralUnit 随介质走,不受网络邻接限制) ----------
    def carrier_move(self, dest_name: str = ""):
        """载体同步:介质在设备间移动;感染设备把副本写上介质,
        介质接入新设备即尝试落地(绕过 BFS 前沿,可直达非邻居)。"""
        cur = self.devices.get(self.carrier_holder) if self.carrier_holder else None
        if cur and cur.state in (ST_DORMANT, ST_CONTROL):
            self.carrier_infected = True                  # 感染设备把副本写上介质
        if dest_name:
            dest = self.devices[dest_name]
        else:
            others = [n for n in self.devices if n != self.carrier_holder]
            dest = self.devices[random.choice(others)]
        self.carrier_holder = dest.name
        if not self.carrier_infected:
            self.c2.log(self.tick, f"载体同步: {dest.name} 拾取空介质(尚无副本)")
            return
        self.c2.log(self.tick, f"载体同步: 介质携带副本接入 {dest.name}(绕过网络邻接)")
        if dest.state in (ST_DORMANT, ST_CONTROL, ST_CLEANSED):
            self.c2.log(self.tick, f"去重: {dest.name} 已有副本,载体落地跳过")
            return
        if self.c2.kill_switch:
            self.c2.log(self.tick, f"载体同步: 总闸拉下,{dest.name} 暂缓落地")
            return
        if self.c2.dry_run:
            self.c2.log(self.tick, f"[dry-run] 载体将向 {dest.name} 落地副本")
            return
        if not self.real_land(dest, self.carrier_holder or "介质", "载体传递"):
            return
        dest.state = ST_DORMANT
        dest.copy_hash = VIRUS_HASH
        self.c2.log(self.tick, f"载体同步: {dest.name} 落地副本(未受控,待唤醒)")
        self.install_twins(dest)

    # ---------- 真实传播层:模拟设备 ⇄ 真实宿主目录 ----------
    # 设计原则:状态(state.json)是账本,磁盘是事实。两者不一致就是对账问题,
    # 而不是「以状态为准」。写不进 → 落地失败(状态回滚),删不掉 → 漂移上报。
    def bind_real(self, root: str = REAL_ROOT) -> int:
        """把每台模拟设备绑到真实宿主目录 root/<设备名>/。
        绑定只声明真实身份,不立刻落副本;已感染设备补落一份(账实对齐)。"""
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as e:
            self.c2.log(self.tick, f"绑定失败: 真实根目录建不出来({type(e).__name__}) → 保持纯模拟")
            return 0
        n = 0
        for name, d in self.devices.items():
            path = os.path.join(root, name)
            try:
                os.makedirs(path, exist_ok=True)
                probe = os.path.join(path, ".probe")       # 写探针:只读目录在这里就暴雷
                with open(probe, "w", encoding="utf-8") as f:
                    f.write("x")
                os.remove(probe)
            except OSError as e:
                d.real = ""
                self.c2.log(self.tick,
                            f"绑定失败: {name} → {path} 不可写({type(e).__name__}),该设备保持纯模拟")
                continue
            d.real = path
            n += 1
        self.real_root = root
        self.c2.log(self.tick, f"真实绑定: {n}/{len(self.devices)} 台设备 → {root}(落地将写真文件)")
        backfilled = 0
        for d in self.devices.values():
            if d.real and d.state in (ST_DORMANT, ST_CONTROL) and not self._real_unit_exists(d):
                if self.real_land(d, "绑定补落", "账实对齐"):
                    backfilled += 1
        if backfilled:
            self.c2.log(self.tick, f"真实补落: {backfilled} 台已感染设备补上磁盘副本")
        return n

    def unbind_real(self):
        """解绑:清空真实身份(磁盘目录与文件保留,不替用户删数据)"""
        n = sum(1 for d in self.devices.values() if d.real)
        for d in self.devices.values():
            d.real, d.pending_ack = "", False
        self.real_root = ""
        self.c2.log(self.tick, f"真实解绑: {n} 台设备回到纯模拟(磁盘文件保留)")

    def _real_unit_exists(self, d: "Device") -> bool:
        return bool(d.real) and self._disk_exists(d, UNIT_FILE)

    # ---- 磁盘抽象:本地目录与跨机 ssh 走同一套口子,上层不感知差异 ----
    def _remote_path(self, d: "Device", fname: str) -> str:
        return d.real.rstrip("/") + "/" + fname

    def _ssh(self, d: "Device", remote_cmd: str, stdin_text: str = ""):
        """跨机传输:经 ssh 在宿主上执行一条 POSIX 命令。
        诚实失效:ssh 不通/命令非零/超时 → (False, 原因),不假装成功。"""
        # stdin 给字节、stdout 收字节:Windows 文本通道会把 \n 折成 \r\n,JSON 会碎;
        # 字节通道保真 —— 真 ssh 的管道本来就是字节透传。
        base = (ssh_base() + ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
                              "-o", "ConnectTimeout=5"]
                + ssh_target(d.host_spec) + [remote_cmd])
        try:
            r = subprocess.run(base, input=stdin_text.encode("utf-8"),
                               capture_output=True, timeout=20)
            if r.returncode == 0:
                return True, r.stdout.decode("utf-8", "replace")
            detail = (r.stderr.decode("utf-8", "replace")
                      or r.stdout.decode("utf-8", "replace")).strip()
            if detail:
                return False, detail.splitlines()[-1]
            return False, f"rc={r.returncode}"
        except subprocess.TimeoutExpired:
            return False, "ssh 超时(20s)"
        except OSError as e:
            return False, type(e).__name__

    def _disk_exists(self, d: "Device", fname: str) -> bool:
        if not d.host_spec:
            return os.path.exists(os.path.join(d.real, fname))
        ok, _ = self._ssh(d, "test -f " + shq(self._remote_path(d, fname)))
        return ok

    def _disk_write(self, d: "Device", fname: str, text: str):
        """写文件(跨机时顺带 mkdir -p)。返回 (ok, 失败原因)。"""
        if not d.host_spec:
            p = os.path.join(d.real, fname)
            tmp = p + f".tmp{os.getpid()}"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(text)
                os.replace(tmp, p)
                return True, ""
            except OSError as e:
                return False, type(e).__name__
        p = self._remote_path(d, fname)
        return self._ssh(d, "mkdir -p " + shq(os.path.dirname(p)) +
                         " && cat > " + shq(p), stdin_text=text)

    def _disk_remove(self, d: "Device", *fnames):
        """删文件(只删存在的;不存在不算失败)。返回 (ok, 卡住描述)。"""
        if not d.host_spec:
            stuck = ""
            for fn in fnames:
                p = os.path.join(d.real, fn)
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError as e:
                    stuck = f"{fn} 删不掉({type(e).__name__})"
            return (not stuck), stuck
        present = [f for f in fnames if self._disk_exists(d, f)]
        if not present:
            return True, ""
        ok, err = self._ssh(d, "rm -f " + " ".join(
            shq(self._remote_path(d, f)) for f in present))
        return ok, ("" if ok else err)

    def _disk_read(self, d: "Device", fname: str):
        """读文件。返回 (ok, 文本)。"""
        if not d.host_spec:
            try:
                with open(os.path.join(d.real, fname), encoding="utf-8") as f:
                    return True, f.read()
            except (OSError, ValueError) as e:
                return False, type(e).__name__
        ok, dtext = self._ssh(d, "cat " + shq(self._remote_path(d, fname)))
        return ok, ("" if not ok else dtext)

    # ---- 跨机绑定/解绑 ----
    def bind_ssh(self, name: str, spec: str, rdir: str) -> bool:
        """跨机绑定:把设备绑到远端宿主(ssh)上的一个目录。
        三连探:ssh 在不在 → 能不能建目录 → 能不能写(.probe)。
        任一环失败 → 回滚原绑定状态 + 诚实记审计,不假装绑上。"""
        d = self.devices.get(name)
        if d is None:
            self.c2.log(self.tick, f"指令拒绝: 绑定对象 {name} 不在拓扑里")
            return False
        if not ssh_available():
            self.c2.log(self.tick,
                        f"绑定失败: {name} → {spec} 探不出 ssh"
                        f"({os.environ.get('FUYANG_SSH', 'ssh')}),保持原状")
            return False
        old = (d.host_spec, d.real)
        d.host_spec, d.real = spec, (rdir.rstrip("/") or "/")
        ok, err = self._disk_write(d, ".probe", "x")
        if ok:
            self._disk_remove(d, ".probe")
            self.c2.log(self.tick,
                        f"跨机绑定: {name} → {spec}:{d.real}(落地将真写远端文件)")
            if d.state in (ST_DORMANT, ST_CONTROL) and not self._real_unit_exists(d):
                if self.real_land(d, "绑定补落", "账实对齐"):
                    self.c2.log(self.tick, f"真实补落: {name} 补上远端磁盘副本")
            return True
        d.host_spec, d.real = old
        self.c2.log(self.tick,
                    f"绑定失败: {name} → {spec}:{rdir} 写不进({err}),保持原状")
        return False

    def unbind_ssh(self, name: str) -> bool:
        """跨机解绑:清绑定标志回纯模拟(远端文件保留,不替用户删数据)"""
        d = self.devices.get(name)
        if d is None or not d.host_spec:
            self.c2.log(self.tick, f"指令拒绝: {name} 没有跨机绑定可解")
            return False
        d.host_spec, d.real, d.pending_ack = "", "", False
        self.c2.log(self.tick, f"跨机解绑: {name} 回到纯模拟(远端文件保留)")
        return True

    def real_land(self, d: "Device", src: str, via: str) -> bool:
        """真实落地:向宿主(本地目录或跨机 ssh)原子写 viral_unit.json。
        诚实失效模式:写不进(只读/磁盘满/被占用/ssh 不通)→ 返回 False,
        调用方不得改状态,状态就不会假装「已落地」。"""
        if not d.real:
            return True                                     # 未绑定真实宿主 = 纯模拟
        doc = {
            "virus": VIRUS_NAME, "hash": VIRUS_HASH,
            "device": d.name, "host": d.real, "spec": d.host_spec,
            "landed_at": self.tick, "from": src, "via": via,
            "payload": self.unit.payload, "ttl_left": d.ttl_left,
        }
        ok, err = self._disk_write(d, UNIT_FILE,
                                   json.dumps(doc, ensure_ascii=False, indent=1))
        if not ok:
            self.c2.log(self.tick,
                        f"落地失败: {d.name} 宿主写不进({err}) → 本次不落地")
            return False
        if self._disk_exists(d, ACK_FILE):
            self._disk_remove(d, ACK_FILE)                 # 重新落地:旧回执作废
        d.pending_ack = True
        d.copy_hash = VIRUS_HASH              # 副本落地 → 哈希记账跟着落(不变量⑤)
        where = f"{d.host_spec}:{d.real}" if d.host_spec else d.real
        self.c2.log(self.tick, f"真实落地: {d.name} → {where}(来自 {src}/{via})")
        return True

    def real_unland(self, d: "Device", reason: str):
        """真实卸载:TTL 自毁/被清理 → 删磁盘副本与回执。
        删不掉就诚实上报(verify 会抓到这条漂移),不假装清干净了。"""
        if not d.real:
            # 纯模拟无磁盘可删,但哈希记账照样得清 —— 不变量⑤讲的是
            # 「记账⇄感染状态」,不是「记账⇄磁盘」。曾因此漏:未绑定期间
            # 被清理的设备留下脏哈希,绑定后对账才爆(gui 冒烟 flaky 的根因)。
            d.copy_hash = ""
            return True
        stuck = ""
        ok_rm, stuck = self._disk_remove(d, UNIT_FILE, ACK_FILE)
        if not ok_rm:
            self.c2.log(self.tick, f"卸载失败: {d.name} {stuck} → 磁盘与状态将漂移")
            return False
        d.pending_ack = False
        d.copy_hash = ""                      # 副本没了 → 哈希记账也得清(不变量⑤)
        self.c2.log(self.tick, f"真实卸载: {d.name} 副本与回执已删除({reason})")
        return True

    def real_ack(self, name: str, note: str = "") -> bool:
        """宿主回执:副本自己写 ack.json,证明「真收到、真跑过」。
        没回执文件的落地 = 只落了一半,C2 不当成已确认。"""
        d = self.devices.get(name)
        if d is None:
            self.c2.log(self.tick, f"指令拒绝: 回执对象 {name} 不在拓扑里")
            return False
        if not d.real:
            self.c2.log(self.tick, f"指令拒绝: {name} 未绑定真实宿主,回执无处可落")
            return False
        if not self._real_unit_exists(d):
            self.c2.log(self.tick, f"请求拒绝: {name} 磁盘上无副本,回执无据可凭")
            return False
        doc = {"device": d.name, "host": d.real, "spec": d.host_spec,
               "hash": VIRUS_HASH,
               "acked_at": self.tick, "state": d.state,
               "note": note or "副本已就位,等待授权"}
        ok, err = self._disk_write(d, ACK_FILE,
                                   json.dumps(doc, ensure_ascii=False, indent=1))
        if not ok:
            self.c2.log(self.tick, f"回执失败: {name} 写不进 ack.json({err})")
            return False
        d.pending_ack = False
        self.c2.log(self.tick, f"真实回执: {name} 落盘 ack.json({note or '默认备注'})")
        return True

    def verify_real(self):
        """磁盘⇔状态对账。返回 (ok, 问题列表, 统计)。
        规则:状态称感染(DORMANT/CONTROL) ⇔ 磁盘有 viral_unit.json;
             回执标志⇔ ack.json 存在;副本内容 hash/设备名必须对得上;
             磁盘上多出的宿主目录(野副本)也要报。
        未绑定宿主的设备不计漂移(它本就声明为纯模拟,磁盘无物可比),
        只进 stats['unbound'] 供人看 —— 否则「一台绑不上」会把整次对账钉成红的。"""
        problems = []
        if not self.real_root and not any(d.real for d in self.devices.values()):
            return True, ["(未绑定真实宿主,纯模拟态;ctl bind 开启)"], {
                "landed": 0, "acked": 0, "pending": 0, "unbound": len(self.devices)}
        seen, stats = set(), {"landed": 0, "acked": 0, "pending": 0, "unbound": 0}
        for d in self.devices.values():
            if not d.real:
                stats["unbound"] += 1
                continue
            seen.add(os.path.normcase(os.path.abspath(d.real)))
            has = self._real_unit_exists(d)
            infected = d.state in (ST_DORMANT, ST_CONTROL)
            if infected and not has:
                problems.append(f"{d.name} 状态={d.state} 但磁盘无副本(状态比磁盘乐观)")
            if not infected and has:
                problems.append(f"{d.name} 状态={d.state} 但磁盘仍有副本(卸载未清)")
            # 不变量⑤:哈希记账必须与感染状态一致。只查磁盘不查记账的话,
            # 「状态未感染却还挂着副本哈希」这类脏账对账是看不见的。
            if infected and not d.copy_hash:
                problems.append(f"{d.name} 状态={d.state} 但记录无副本哈希(不变量⑤)")
            if not infected and d.copy_hash:
                problems.append(f"{d.name} 状态={d.state} 但记录仍留副本哈希(不变量⑤)")
            if has:
                stats["landed"] += 1
                dok, dtext = self._disk_read(d, UNIT_FILE)
                doc = None
                if dok:
                    try:
                        doc = json.loads(dtext)
                    except ValueError:
                        problems.append(f"{d.name} 副本不是合法 JSON")
                else:
                    problems.append(f"{d.name} 副本读不出({dtext})")
                if doc is not None:
                    if doc.get("hash") != VIRUS_HASH:
                        problems.append(f"{d.name} 副本 hash={doc.get('hash')} ≠ {VIRUS_HASH}")
                    if doc.get("device") != d.name:
                        problems.append(f"{d.name} 副本内容指向 {doc.get('device')}(串台)")
                has_ack = self._disk_exists(d, ACK_FILE)
                if has_ack:
                    stats["acked"] += 1
                    if not d.pending_ack:
                        pass                                # 已确认,正常
                    else:
                        problems.append(f"{d.name} 磁盘已有 ack.json 但状态说回执未到")
                elif d.pending_ack:
                    stats["pending"] += 1
                else:
                    problems.append(f"{d.name} 状态说回执已到但磁盘无 ack.json")
        if os.path.isdir(self.real_root):
            for ent in sorted(os.listdir(self.real_root)):
                p = os.path.join(self.real_root, ent)
                if os.path.isdir(p) and os.path.normcase(os.path.abspath(p)) not in seen:
                    problems.append(f"{ent}/ 磁盘上有宿主目录但拓扑里没有(野副本)")
        return (not problems), problems, stats

    def repair_real(self, name: str = "") -> list:
        """人工修复入口:把对账抱出来的漂移真正修好(而不是只报警)。
        两个方向都得修,修不了就诚实返回失败:
          状态称感染但磁盘无副本 → 补落一份(重新落地,回执重新等待);
          状态未感染但磁盘仍有副本 → 删掉残留副本(卸载)。
        未绑定宿主的设备无物可修,跳过。name 为空 = 修全部漂移设备。"""
        if name and name not in self.devices:
            self.c2.log(self.tick, f"指令拒绝: 修复对象 {name} 不在拓扑里")
            return [f"FAIL:无此设备 {name}"]
        targets = ([self.devices[name]] if name else list(self.devices.values()))
        fixed, failed = [], []
        for d in targets:
            if not d.real:
                continue
            has = self._real_unit_exists(d)
            infected = d.state in (ST_DORMANT, ST_CONTROL)
            disk_ok = True
            if infected and not has:
                disk_ok = self.real_land(d, "人工修复", "对账修复")
                fixed.append(f"{d.name} 补落副本") if disk_ok \
                    else failed.append(f"{d.name} 补落写不进")
            elif not infected and has:
                disk_ok = self.real_unland(d, "人工对账修复")
                fixed.append(f"{d.name} 删除残留副本") if disk_ok \
                    else failed.append(f"{d.name} 残留副本删不掉")
            # 记账层:磁盘修好(或本就一致)之后,把脏的哈希记账也抹正。
            # 磁盘那一步没修成时不动记账 —— 否则就是「磁盘空着、账上说有副本」的假对齐。
            if disk_ok:
                if d.state in (ST_DORMANT, ST_CONTROL):
                    if d.copy_hash != VIRUS_HASH:
                        d.copy_hash = VIRUS_HASH
                        fixed.append(f"{d.name} 补回副本哈希记账")
                elif d.copy_hash:
                    d.copy_hash = ""
                    fixed.append(f"{d.name} 清掉脏哈希记账")
        if fixed or failed:
            self.c2.log(self.tick, "人工修复: " +
                        ("; ".join(fixed) if fixed else "无项成功") +
                        ((" | 修不了: " + "; ".join(failed)) if failed else ""))
        return fixed + [f"FAIL:{f}" for f in failed]

    def kill(self):
        """总闸:全局停播,受控设备一律转静默(同步回收计数,防预算门失真)。
        注意:总闸只停传播,不卸磁盘副本 —— 卸载是另一个动作(TTL/清理)。"""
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

    def fix_breaker(self, name: str) -> bool:
        """人工/C2 仲裁:熔断复位(设计上熔断后等人工,这就是那个人工入口)"""
        d = self.devices.get(name)
        if d and d.breaker:
            d.breaker = False
            d.resurrections = 0
            self.c2.log(self.tick, f"C2 仲裁(人工): {name} 熔断复位,互救计数清零")
            return True
        return False

    # ---------- 孪生互备(360 壁纸模式) ----------
    def install_twins(self, d: Device):
        """给设备装一对孪生实例(两个不同伪装名),默认一醒一眠"""
        if d.twins or not self.unit.twin_mode:
            return
        pair = TWIN_COVER_PAIRS[sum(map(ord, d.name)) % len(TWIN_COVER_PAIRS)]
        d.twins = [Instance(cover=pair[0], state=INST_AWAKE),
                   Instance(cover=pair[1], state=INST_DORMANT)]
        self.c2.log(self.tick, f"孪生部署: {d.name} 装入双实例 {pair[0]}(醒)/{pair[1]}(眠)")

    def step_twins(self, watchdog_now: bool = False):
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
            if all(i.state == INST_DEAD for i in d.twins) and watchdog_now:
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
        wd = t >= self.watchdog_next          # 看门狗巡检(间隔带抖动,时机伪装)
        self.step_twins(wd)

        # 1) 受控设备:beacon 心跳 + 静默时执行 payload + 自治传播(层内,不需逐边审批)
        for d in self.devices.values():
            if d.state == ST_CONTROL and not self.c2.kill_switch:
                d.ttl_left -= 1
                if d.beacon_phase < 0:        # 首次:分配相位(时机抖动基线)
                    d.beacon_phase = random.randint(0, self.unit.beacon_interval - 1)
                # 时机伪装:周期 beacon 但相位逐机错开 + 10% 漏发(不打均匀随机)
                if (t + d.beacon_phase) % self.unit.beacon_interval == 0 and random.random() > 0.1:
                    self.receipts.append((d.name, t, self.unit.payload))
                    if random.random() < 0.3:
                        self.c2.log(t, f"心跳+回执: {d.name} 执行「{self.unit.payload}」OK,可达")
                    if d.real and d.pending_ack:
                        self.real_ack(d.name, note=f"beacon 自动回执(payload={self.unit.payload})")
                if d.ttl_left <= 0:                      # TTL 到期自毁
                    d.state = ST_CLEAN
                    d.copy_hash = ""
                    self.controlled_count -= 1
                    self.real_unland(d, "TTL 到期自毁")
                    self.c2.log(t, f"TTL到期: {d.name} 副本自毁 → {ST_CLEAN}")

        # 2) 未受控设备:只能听。监听新邻居请求,但绝不主动传播
        for d in self.devices.values():
            if d.state == ST_DORMANT and random.random() < 0.15:
                self.c2.log(t, f"待唤醒: {d.name} 收到邻居接入请求,排队等授权(不自行传播)")

        # 2b) 通道②被动接收:未感染设备主动请求接入已感染副本(15% 请求未鉴权→拒)
        if random.random() < 0.08:
            cands = [n for n, d in self.devices.items() if d.state == ST_CLEAN]
            if cands:
                req = random.choice(cands)
                hosts = [n for n in self.devices[req].neighbors
                         if self.devices[n].state in (ST_DORMANT, ST_CONTROL)]
                if hosts:
                    self.passive_receive(req, random.choice(hosts),
                                         signed=random.random() > 0.15)

        # 2c) 通道③载体传递:介质随机移动;感染设备写副本,新宿主尝试落地
        if random.random() < 0.10:
            self.carrier_move()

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
                self.real_unland(v, "被清理(杀软)")
                self.c2.log(t, f"清理事件: {v.name} 副本被清除 → {ST_CLEANSED}")

        # 4) 看门狗:周期巡检(带抖动),复活=恢复覆盖(掉线/被清设备补一份,非增殖)
        if wd:
            for d in self.devices.values():
                if d.state == ST_CLEANSED and self.controlled_count < self.unit.max_devices:
                    if self.c2.dry_run:
                        self.c2.log(t, f"[dry-run] 看门狗将复活 {d.name}")
                        continue
                    if not self.real_land(d, "看门狗", "复活补落"):
                        self.c2.log(t, f"复活失败: {d.name} 磁盘写不进,保持已清理等人工")
                        continue
                    d.state = ST_DORMANT                 # 复活后回到未受控,重新排队授权
                    d.copy_hash = VIRUS_HASH
                    self.c2.log(t, f"看门狗复活: {d.name} 恢复覆盖 → 未受控待唤醒")
            self.watchdog_next = t + self.unit.watchdog_interval + random.randint(0, 2)   # 下次巡检±抖动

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

def _new_network() -> Fuyang:
    """标准开局:新网络 + 种子 S 受控(ttl=99)。ctl new 与 GUI 新网络共用"""
    fy = make_fuyang()
    fy.devices[SEED].state = ST_CONTROL
    fy.devices[SEED].copy_hash = VIRUS_HASH
    fy.devices[SEED].ttl_left = 99
    fy.controlled_count = 1
    fy.c2.log(0, f"新网络:种子 {SEED} 受控")
    return fy

# ---------------------------------------------------------------- 持久化:控制端外化
# 控制端不再是「某个会话」,而是 state.json:任何 Jcode 会话(ctl)、
# 任何脚本、桌面 GUI 都能读它/写它 → 会话删了,控制端还在。
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

def _acquire_state_lock(timeout: float = 3.0) -> bool:
    """排他锁(O_EXCL 锁文件)。拿到返回 True;超时返回 False(调用方诚实降级)。
    锁主崩溃不留死锁:锁龄超 10 秒视为陈旧,抢过来。"""
    lock = STATE_FILE + ".lock"
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.monotonic() - os.path.getmtime(lock) > 10:
                    os.remove(lock)
                    continue
            except OSError:
                continue
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.03)

def save_state(fy: "Fuyang"):
    """全网 + C2 状态落盘(原子替换,防写一半崩溃留半个文件)"""
    # 并发两道门(必须在构建 data 之前:告警要能随当次落盘进审计):
    # ①锁文件防两个进程同时写;②revision 检测覆盖式踩人。
    # 锁超时也不假装:照写(pid 唯一 tmp 仍原子),但审计记一笔。
    got_lock = _acquire_state_lock()
    if not got_lock:
        fy.c2.log(fy.tick, "state.json 锁等待超时:仍落盘(pid 唯一 tmp 原子替换),并发写按 last-write-wins")
    base_rev = 0
    if not fy.fresh and os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                base_rev = json.load(f).get("revision", 0)
        except (OSError, ValueError):
            pass
    if not fy.fresh and base_rev > fy.loaded_rev:
        fy.c2.log(fy.tick, f"并发写警告: 本次基于 rev={fy.loaded_rev} 的旧状态,"
                          f"文件已到 rev={base_rev},覆盖将踩掉对方未落盘的变更")
    data = {
        "version": 1,
        "tick": fy.tick,
        "controlled_count": fy.controlled_count,
        "twin_violations": fy.twin_violations,
        "carrier_holder": fy.carrier_holder,
        "carrier_infected": fy.carrier_infected,
        "watchdog_next": fy.watchdog_next,
        "real_root": fy.real_root,
        "unit": dict(vars(fy.unit)),
        "c2": {
            "kill_switch": fy.c2.kill_switch,
            "whitelist": sorted(fy.c2.whitelist),
            "dry_run": fy.c2.dry_run,
            "cover": fy.c2.cover,
            "shape": fy.c2.shape,
            "audit": fy.c2.audit[-400:],       # 审计封顶,防无限膨胀
        },
        "devices": {},
    }
    for name, d in fy.devices.items():
        data["devices"][name] = {
            "neighbors": d.neighbors, "state": d.state,
            "copy_hash": d.copy_hash, "ttl_left": d.ttl_left,
            "cleaned_at": d.cleaned_at, "resurrections": d.resurrections,
            "breaker": d.breaker, "beacon_phase": d.beacon_phase,
            "real": d.real, "host_spec": d.host_spec,
            "pending_ack": d.pending_ack,
            "twins": [{"cover": t.cover, "state": t.state, "takeover_at": t.takeover_at}
                      for t in d.twins],
        }
    data["revision"] = base_rev + 1
    tmp = f"{STATE_FILE}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)
    fy.loaded_rev = data["revision"]
    fy.fresh = False
    if got_lock:
        try:
            os.remove(STATE_FILE + ".lock")
        except OSError:
            pass

def load_state():
    """从 state.json 重建模拟器;无状态文件返回 None"""
    if not os.path.exists(STATE_FILE):
        return None
    with open(STATE_FILE, encoding="utf-8") as f:
        data = json.load(f)
    unit = ViralUnit(**data["unit"])
    c2 = C2(kill_switch=data["c2"]["kill_switch"],
            whitelist=set(data["c2"]["whitelist"]),
            dry_run=data["c2"]["dry_run"], cover=data["c2"]["cover"],
            shape=data["c2"]["shape"], audit=list(data["c2"]["audit"]))
    devices = {}
    for name, dd in data["devices"].items():
        devices[name] = Device(
            name=name, neighbors=list(dd["neighbors"]), state=dd["state"],
            copy_hash=dd["copy_hash"], ttl_left=dd["ttl_left"],
            cleaned_at=dd["cleaned_at"], resurrections=dd["resurrections"],
            breaker=dd["breaker"], beacon_phase=dd["beacon_phase"],
            real=dd.get("real", ""), pending_ack=dd.get("pending_ack", False),
            host_spec=dd.get("host_spec", ""),
            twins=[Instance(cover=t["cover"], state=t["state"], takeover_at=t["takeover_at"])
                   for t in dd["twins"]],
        )
    fy = Fuyang(unit, c2, devices)
    fy.tick = data["tick"]
    fy.controlled_count = data["controlled_count"]
    fy.twin_violations = data["twin_violations"]
    fy.carrier_holder = data["carrier_holder"]
    fy.carrier_infected = data["carrier_infected"]
    fy.watchdog_next = data["watchdog_next"]
    fy.real_root = data.get("real_root", "")
    fy.loaded_rev = data.get("revision", 0)
    fy.fresh = False
    return fy

CTL_HELP = """ctl —— 无会话控制端(状态在 state.json,任何会话/脚本可接管)
  new                        新网络(种子 S 受控)
  status                     全网状态
  step [n]                   演化 n tick(缺省 1)
  auth <设备> [--unsigned]   授权
  renew <设备>               续 TTL
  spread <设备> <目标…>      传播
  passive <请求方> <宿主> [--unsigned]   被动接收
  carrier [目标]             介质移动一步
  kill / release             总闸
  dry|cover|shape on|off     开关
  fix <设备>                 人工/C2 仲裁:熔断复位
  audit [n]                  最近 n 条审计(缺省 20)
  takeover                   接管报告(下一步该干什么)

真实传播(设备⇄真实宿主目录,落地=真写文件):
  bind [根目录]              把设备绑到 <根目录>/<设备名>(缺省 fuyang/hosts)
  unbind                     解绑回纯模拟(磁盘文件保留)
  bindssh <设备> <user@host> <目录>
                             跨机绑定:宿主在远端机器上,文件经 ssh 落盘
  unbindssh <设备>           跨机解绑(远端文件保留)
  ack <设备> [备注]          宿主回执:向宿主目录写 ack.json
  verify                     磁盘⇔状态对账(漂移即非零退出码)
  repair [设备]              人工修复对账漂移(缺副本就补落,多副本就删掉)
  live                       真实传播待办清单(给真实副本/worker 的指令)
"""

def takeover_report(fy: "Fuyang"):
    """接管报告:新控制端最需要的信息——现状 + 待办 + 入口命令"""
    flags = []
    if fy.c2.kill_switch: flags.append("总闸=停播")
    if fy.c2.dry_run: flags.append("dry-run=开")
    if fy.c2.cover: flags.append("伪装=开")
    if fy.c2.shape: flags.append("流量形状=开")
    print(f"=== 控制端接管报告(tick={fy.tick})===")
    print("标志: " + (", ".join(flags) or "全部正常"))
    print(f"受控: {fy.controlled_count}/{fy.unit.max_devices}(budget)")
    carrier = fy.carrier_holder or "未拾取"
    if fy.carrier_holder and fy.carrier_infected:
        carrier += "(携副本)"
    print(f"载体: {carrier}")
    pending = []
    print("--- 设备 ---")
    for d in fy.devices.values():
        line = f"  {d.name}: {d.state}"
        if d.state == ST_CONTROL:
            line += f" ttl={d.ttl_left}"
            if d.ttl_left <= 2:
                pending.append(f"{d.name} TTL 将尽({d.ttl_left}),建议 ctl renew {d.name}")
        elif d.state == ST_DORMANT:
            pending.append(f"{d.name} 副本已落地静默,待授权 → ctl auth {d.name}")
        if d.breaker:
            pending.append(f"{d.name} 熔断中,需人工仲裁 → ctl fix {d.name}")
        if d.twins:
            line += " 孪生=" + ",".join(f"{t.cover}:{t.state}" for t in d.twins)
        print(line)
    print("--- 待办 ---")
    for p in pending or ["  (无)"]:
        print("  * " + p if pending else p)
    print("--- 真实传播 ---")
    if not fy.real_root and not any(d.real for d in fy.devices.values()):
        print("  未绑定真实宿主(纯模拟态)→ python fuyang.py ctl bind / ctl bindssh")
    else:
        ok, problems, stats = fy.verify_real()
        print(f"  宿主根: {fy.real_root or '(无本地根,仅跨机宿主)'}")
        print(f"  磁盘副本 {stats.get('landed', 0)} 份 | 已回执 {stats.get('acked', 0)}"
              f" | 待回执 {stats.get('pending', 0)} | 纯模拟 {stats.get('unbound', 0)} 台"
              f" | 对账 {'一致' if ok else '有漂移'}")
        for p in problems[:8]:
            print(f"  ! {p}")
        if not ok:
            pending.append("磁盘与状态漂移 → ctl repair(人工修复入口)")
        if not ok or stats.get("pending", 0):
            print("  → python fuyang.py ctl verify / ctl live 看明细")
    print("--- 接管入口 ---")
    print("  python fuyang.py ctl step 1     # 演化一个 tick")
    print("  python fuyang.py ctl audit 20   # 看最近审计")
    print("  python gui.py                   # 或开桌面 GUI 控制端")

def live_manifest(fy: "Fuyang"):
    """真实传播待办清单:哪些宿主已落副本等回执、真实副本该干什么。
    这份清单就是给真实 Jcode 会话/swarm worker 的接口契约。"""
    print(f"=== 真实传播待办(tick={fy.tick})===")
    if not fy.real_root and not any(d.real for d in fy.devices.values()):
        print("尚未绑定真实宿主。先执行: python fuyang.py ctl bind [根目录]")
        print("(或跨机: python fuyang.py ctl bindssh <设备> <user@host> <目录>)")
        print(f"绑定后,落地就会在宿主目录里写真文件 {UNIT_FILE}")
        return
    ok, problems, stats = fy.verify_real()
    print(f"宿主根目录: {fy.real_root or '(无本地根,仅跨机宿主)'}")
    print(f"磁盘副本 {stats.get('landed', 0)} | 已回执 {stats.get('acked', 0)}"
          f" | 待回执 {stats.get('pending', 0)} | 纯模拟 {stats.get('unbound', 0)} 台"
          f" | 对账 {'一致' if ok else '有漂移'}")
    if stats.get("unbound"):
        names = [d.name for d in fy.devices.values() if not d.real]
        print(f"未绑定宿主(纯模拟,不参与落地): {' '.join(names)}")
    waiting = [d for d in fy.devices.values() if d.real and d.pending_ack]
    print("--- 待回执宿主(副本已落地,只差宿主自证)---")
    for d in waiting or []:
        host = f"{d.host_spec}:{d.real}" if d.host_spec else d.real
        print(f"  {d.name}: 状态={d.state} 宿主={host}")
        print(f"        真实副本应执行: python fuyang.py ctl ack {d.name} \"<宿主备注>\"")
    if not waiting:
        print("  (无)")
    print("--- 对账问题 ---")
    for p in problems or ["  (无)"]:
        print("  ! " + p if problems else p)
    if problems:
        print("  → 人工修复: python fuyang.py ctl repair        # 带设备名=只修一台")
    print("--- 给真实副本(worker)的指令模板 ---")
    print("  你是福羊副本,宿主目录已收到 viral_unit.json。请:")
    print("  1) 读它,确认 hash 与 device 字段指向你自己;")
    print("  2) 不得自行扩散(等 C2 授权);")
    print(f"  3) 写回执: python fuyang.py ctl ack <你的设备名> \"真收到、已就位\"")
    print("  4) 指挥端校验: python fuyang.py ctl verify   # 漂移→非零退出码")

def ctl(argv):
    """ctl:无会话控制端。每条变更指令 = 载入 state.json → 执行 → 落盘"""
    if not argv:
        print(CTL_HELP)
        return
    cmd, args = argv[0], argv[1:]
    unsigned = "--unsigned" in args
    args = [a for a in args if a != "--unsigned"]
    if cmd == "new":
        fy = _new_network()
        save_state(fy)
        print(f"CTL_OK new tick=0 seed={SEED}")
        return
    fy = load_state()
    if fy is None:
        print("无状态。先运行: python fuyang.py ctl new")
        return
    mutating = True
    if cmd == "status":
        mutating = False
        print(f"tick={fy.tick} 受控={fy.controlled_count}/{fy.unit.max_devices} "
              f"kill={fy.c2.kill_switch} dry={fy.c2.dry_run} "
              f"cover={fy.c2.cover} shape={fy.c2.shape}")
        for d in fy.devices.values():
            tw = ""
            if d.twins:
                tw = " 孪生=" + ",".join(f"{t.cover}:{t.state}" for t in d.twins)
            ttl = d.ttl_left if d.state == ST_CONTROL else "-"
            print(f"  {d.name}: {d.state} ttl={ttl} hash={d.copy_hash or '-'}{tw} breaker={d.breaker}")
    elif cmd == "audit":
        mutating = False
        n = int(args[0]) if args else 20
        for l in fy.c2.audit[-n:]:
            print(l)
    elif cmd == "takeover":
        mutating = False
        takeover_report(fy)
    elif cmd == "live":
        mutating = False
        live_manifest(fy)
    elif cmd == "verify":
        mutating = False
        ok, problems, stats = fy.verify_real()
        print(f"VERIFY {'OK' if ok else 'DRIFT'} tick={fy.tick} "
              f"landed={stats.get('landed', 0)} acked={stats.get('acked', 0)} "
              f"pending={stats.get('pending', 0)} unbound={stats.get('unbound', 0)}")
        for p in problems:
            print("  ! " + p)
        if not ok:
            print("  → 修: python fuyang.py ctl repair" +
                  (f" {args[0]}" if args else "     # 带设备名=只修一台"))
            raise SystemExit(1)
    elif cmd == "repair":
        if args and fy.devices.get(args[0]) is None:
            print(f"FAIL:无此设备 {args[0]}")
            raise SystemExit(1)
        fixed = fy.repair_real(args[0] if args else "")
        n_fail = sum(1 for x in fixed if x.startswith("FAIL:"))
        print(f"CTL_REPAIR 修好 {len(fixed) - n_fail} 项"
              f"{f',修不了 {n_fail} 项' if n_fail else ''}")
        for x in fixed:
            print("  * " + x)
        if not fixed:
            print("  (无漂移需修,或该设备未绑定宿主)")
        if n_fail:
            print("  → 修不了的项依旧计作漂移,ctl verify 仍会是红的")
            raise SystemExit(1)
    elif cmd == "bind":
        n = fy.bind_real(args[0] if args else REAL_ROOT)
        print(f"CTL_BIND n={n}/{len(fy.devices)} root={fy.real_root or '(绑定失败)'}")
    elif cmd == "bindssh" and len(args) >= 3:
        okk = fy.bind_ssh(args[0], args[1], args[2])
        print(f"CTL_BINDSSH {args[0]} → {args[1]}:{args[2]} {'OK' if okk else 'REJECTED'}")
    elif cmd == "unbindssh" and args:
        okk = fy.unbind_ssh(args[0])
        print(f"CTL_UNBINDSSH {args[0]} {'OK' if okk else 'REJECTED'}")
    elif cmd == "unbind":
        fy.unbind_real()
    elif cmd == "ack" and args:
        note = " ".join(args[1:])
        okk = fy.real_ack(args[0], note)
        print(f"CTL_ACK {args[0]} {'OK' if okk else 'REJECTED'}")
    elif cmd == "step":
        for _ in range(int(args[0]) if args else 1):
            fy.step()
    elif cmd == "auth" and args:
        fy.authorize(args[0], signed=not unsigned)
    elif cmd == "renew" and args:
        fy.authorize(args[0], signed=not unsigned, renew=True)
    elif cmd == "spread" and len(args) >= 2:
        fy.spread_order(args[0], args[1:], signed=not unsigned)
    elif cmd == "passive" and len(args) >= 2:
        fy.passive_receive(args[0], args[1], signed=not unsigned)
    elif cmd == "carrier":
        fy.carrier_move(args[0] if args else "")
    elif cmd == "kill":
        fy.kill()
    elif cmd == "release":
        fy.release()
    elif cmd in ("dry", "cover", "shape") and args:
        setattr(fy.c2, cmd, args[0] == "on")
        print(f"{cmd} = {args[0] == 'on'}")
    elif cmd == "fix" and args:
        if fy.devices.get(args[0]) is None:
            print(f"?? 无此设备 {args[0]}")
            return
        if not fy.fix_breaker(args[0]):
            print(f"{args[0]} 未熔断,无需仲裁")
    else:
        print("?? 见 ctl 帮助")
        print(CTL_HELP)
        return
    if mutating:
        save_state(fy)
        print(f"CTL_OK {cmd} tick={fy.tick}")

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

def channel_demo():
    print("=" * 62)
    print(f"  {VIRUS_NAME} 三通道演示:主动推送 + 被动接收(鉴权) + 载体传递(跨邻接)")
    print("  + 伪装三层:命名层 / 时机抖动 / 流量形状(成簇突发)")
    print("=" * 62)
    fy = make_fuyang(cover=True)
    fy.c2.shape = True                        # 流量形状伪装开
    random.seed(23)

    s = fy.devices[SEED]
    s.state = ST_CONTROL
    s.copy_hash = VIRUS_HASH
    s.ttl_left = 99
    fy.controlled_count = 1
    fy.c2.log(0, f"种子 {SEED} 受控(首发副本)")

    # 通道①主动推送 → A、B 落地
    fy.c2.log(fy.tick, "指令: 主动推送 S → A、B")
    fy.spread_order(SEED, ["A", "B"])

    # 通道②被动接收:C 主动请求接入 B。伪造请求被拒;鉴权通过才落地
    fy.c2.log(fy.tick, "指令: 验证被动接收(先伪造后鉴权)")
    fy.passive_receive("C", "B", signed=False)        # 未鉴权 → 拒
    fy.passive_receive("C", "B", signed=True)         # 鉴权通过 → C 落地
    fy.passive_receive("C", "B", signed=True)         # 再去重 → 拒

    # 通道③载体传递:介质从 S 直达 H(H 只邻 G,BFS 前沿到不了,载体可以)
    fy.c2.log(fy.tick, "指令: 载体传递 S→介质→H(跨邻接直达)")
    fy.carrier_holder = SEED
    fy.carrier_move("H")

    # 跑几 tick:观察形状伪装下的成簇发射 + 时机抖动 beacon
    fy.c2.log(fy.tick, "演化 8 tick(观察:事件成簇突发,beacon 相位错开)")
    for _ in range(8):
        fy.step()

    # 总结:C2 真实视图
    print("-" * 62)
    print("  --- C2 真实视图(上面是外界看到的伪装+形状,这里是对内真相) ---")
    for l in fy.c2.audit:
        if any(k in l for k in ("感染落地", "被动接收", "请求拒绝", "去重", "载体同步", "载体")):
            print("    " + l)
    print(f"  载体当前: 在 {fy.carrier_holder or '未拾取'},携带副本={fy.carrier_infected}")
    audit = "\n".join(fy.c2.audit)
    assert "被动接收: C → B 请求鉴权通过" in audit, "被动接收未发生!"
    assert "请求拒绝: C 接入请求未鉴权" in audit, "伪造请求未被拒!"
    assert "载体同步: H 落地副本" in audit, "载体传递未落地!"
    assert "去重: C 已有副本" in audit, "去重未生效!"
    print("  断言: 伪造拒 ✓  被动接收落地 ✓  载体跨邻接落地 ✓  去重 ✓")
    print("=" * 62)

# ---------------------------------------------------------------- 交互模式
HELP = """
命令(模拟指挥端,全部需签名=直接敲即可;加 --unsigned 模拟伪造指令):
  auth <设备>          授权一台未受控设备 → 受控
  renew <设备>         给受控设备续 TTL
  spread <设备> <目标>  令受控设备向指定未感染设备传播
  passive <请求方> <宿主>  模拟被动接收(宿主须已感染;--unsigned=伪造请求)
  carrier [目标]       介质移动一步(缺省随机去向;目标可选)
  kill / release       总闸 拉下 / 解除
  dry on|off           切换 dry-run(只规划不执行)
  cover on|off         切换伪装(对外伪装/对内真实)
  shape on|off         流量形状伪装(事件成簇突发)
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
        elif cmd == "passive" and len(args) >= 2:
            fy.passive_receive(args[0], args[1], signed=not unsigned)
        elif cmd == "carrier":
            fy.carrier_move(args[0] if args else "")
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
        elif cmd == "shape" and args:
            fy.c2.shape = (args[0] == "on")
            print(f"shape = {fy.c2.shape}")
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
    elif mode in ("chan", "channels"):
        channel_demo()
    elif mode == "ctl":
        ctl(sys.argv[2:])
    else:
        demo() if mode == "demo" else play()
