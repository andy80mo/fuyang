# -*- coding: utf-8 -*-
"""活体取证:真跑 ctl 命令序列(子进程 + 真磁盘 + 真退出码),逐项判定。

与 failure_test.py 的分工:
  failure_test.py  在进程内直接调对象,注入各种失效,验返回值与审计留痕;
  evidence_live.py 走真 CLI 子进程,验「人照着文档敲命令」时看到什么、退出码是什么。
本脚本会清空 state.json 与 hosts/,跑完留在原地供人复查。
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
env = dict(os.environ, PYTHONIOENCODING="utf-8")
UNIT_FILE = "viral_unit.json"


def run(*args):
    r = subprocess.run(["python", "fuyang.py"] + list(args),
                       capture_output=True, env=env, shell=True, cwd=HERE)
    out = (r.stdout or b"").decode("utf-8", "replace").rstrip()
    err = (r.stderr or b"").decode("utf-8", "replace").strip()
    print(f"\n$ fuyang.py {' '.join(args)}   [exit={r.returncode}]")
    for line in out.splitlines():
        print("  " + line)
    if err:
        print("  STDERR: " + err[:300])
    return r.returncode, out


def read_state():
    with open("state.json", encoding="utf-8") as f:
        return json.load(f)


def write_state(doc):
    with open("state.json", "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)


if os.path.exists("state.json"):
    os.remove("state.json")
if os.path.isdir("hosts"):
    shutil.rmtree("hosts")

codes, outs = {}, {}
codes["new"], _ = run("ctl", "new")
codes["bind"], outs["bind"] = run("ctl", "bind")
codes["spread"], _ = run("ctl", "spread", "S", "A", "E")
codes["verify_ok"], outs["v1"] = run("ctl", "verify")
codes["live"], outs["live"] = run("ctl", "live")

# ---- 正向漂移:状态说感染,磁盘副本被人手工删掉 ----
a_unit = os.path.join("hosts", "A", UNIT_FILE)
removed = os.path.exists(a_unit)
if removed:
    os.remove(a_unit)
codes["verify_drift"], outs["v2"] = run("ctl", "verify")

# ---- 人工修复:补回被删的副本 ----
codes["repair"], outs["repair"] = run("ctl", "repair", "A")
codes["verify_fixed"], outs["v4"] = run("ctl", "verify")

# ---- 反向漂移:状态说没感染,磁盘上却还躺着副本 ----
# 直接改 state.json 造这个情形(比等 TTL 演化确定得多,也不会被自毁抢先)
doc = read_state()
doc["devices"]["A"]["state"] = "未感染"
write_state(doc)
codes["verify_rev"], outs["v3"] = run("ctl", "verify")

# ---- 人工修复:删掉残留副本 ----
codes["repair_rev"], outs["repair_rev"] = run("ctl", "repair", "A")
codes["verify_final"], outs["v5"] = run("ctl", "verify")

# ---- 修复入口的边界:拓扑外设备名必须被拒 ----
codes["repair_bogus"], outs["bogus"] = run("ctl", "repair", "ZZZ")

print("\n" + "=" * 68)
print("  取证结论")
print("=" * 68)
checks = [
    ("ctl new 成功", codes["new"] == 0),
    ("ctl bind 全部绑定 8/8", "n=8/8" in outs["bind"]),
    ("spread 落地 3 台", codes["spread"] == 0),
    ("漂移前 verify 一致 exit=0", codes["verify_ok"] == 0 and "VERIFY OK" in outs["v1"]),
    ("live 列出待回执宿主", "A:" in outs["live"] and "E:" in outs["live"]),
    ("live 标出纯模拟台数", "纯模拟" in outs["live"]),
    ("磁盘副本存在过(才能删)", removed),
    ("删副本后 verify 报漂移 exit=1",
     codes["verify_drift"] == 1 and "VERIFY DRIFT" in outs["v2"]),
    ("漂移条目指向 A", any(l.strip().startswith("! A ") for l in outs["v2"].splitlines())),
    ("漂移时 verify 给出修复入口提示", "ctl repair" in outs["v2"]),
    ("ctl repair A 补落副本", codes["repair"] == 0 and "A 补落副本" in outs["repair"]),
    ("修完后 verify 恢复一致 exit=0",
     codes["verify_fixed"] == 0 and "VERIFY OK" in outs["v4"]),
    ("反向漂移被抓:状态干净但磁盘有残留 → exit=1",
     codes["verify_rev"] == 1 and "VERIFY DRIFT" in outs["v3"]),
    ("反向漂移条目说「卸载未清」", "卸载未清" in outs["v3"]),
    ("ctl repair 删掉残留副本",
     codes["repair_rev"] == 0 and "删除残留副本" in outs["repair_rev"]),
    ("残留副本真的从磁盘消失", not os.path.exists(a_unit)),
    ("修完后 verify 最终一致 exit=0",
     codes["verify_final"] == 0 and "VERIFY OK" in outs["v5"]),
    ("拓扑外设备名被拒(不崩溃)",
     codes["repair_bogus"] == 1 and "FAIL:无此设备 ZZZ" in outs["bogus"]),
]
bad = 0
for name, ok in checks:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    bad += 0 if ok else 1
print("=" * 68)
print("  " + ("LIVE_EVIDENCE_OK" if bad == 0 else f"LIVE_EVIDENCE_FAIL({bad})"))
sys.exit(0 if bad == 0 else 1)