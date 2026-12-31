# -*- coding: utf-8 -*-
"""全量回归:逐项取真退出码。任何一项非 0 就整体判红。

覆盖:
  压测      stress.py 真实模式 5 个种子 + 纯模拟 3 个种子(各 1000 tick)
  演示      chan / twin / demo / demo naked
  GUI       gui.py --smoke
  失效取证  failure_test.py(进程内注入失效,验返回值与审计留痕)
  活体取证  evidence_live.py(真 CLI 子进程,验人照文档敲命令的输出与退出码)
  跨机取证  evidence_ssh.py(真 ssh.exe ⇄ paramiko sshd,验协议层与死链路报红)

用法: python regress.py            # 跑全部
      python regress.py --quick    # 跳过压测,只跑演示与两套取证
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
env = dict(os.environ, PYTHONIOENCODING="utf-8")
quick = "--quick" in sys.argv

JOBS = []
if not quick:
    for s in (1, 2, 3, 7, 42):
        JOBS.append((f"stress_real_seed{s}",
                     ["python", "stress.py", "1000", "--real", str(s)]))
    for s in (1, 7, 42):
        JOBS.append((f"stress_sim_seed{s}", ["python", "stress.py", "1000", str(s)]))
JOBS += [
    ("chan", ["python", "fuyang.py", "chan"]),
    ("twin", ["python", "fuyang.py", "twin"]),
    ("demo", ["python", "fuyang.py", "demo"]),
    ("demo_naked", ["python", "fuyang.py", "demo", "naked"]),
    ("gui_smoke", ["python", "gui.py", "--smoke"]),
    ("failure_evidence", ["python", "failure_test.py"]),
    ("live_evidence", ["python", "evidence_live.py"]),
    ("ssh_evidence", ["python", "evidence_ssh.py"]),
]

codes = []
for name, cmd in JOBS:
    r = subprocess.run(cmd, capture_output=True, env=env, shell=True)
    codes.append(r.returncode)
    tail = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    mark = tail[-1][:60] if tail else ""
    print(f"{name:22s} exit={r.returncode}  {mark}", flush=True)
    if r.returncode != 0:                      # 红了就把失败尾巴打出来,别只给个码
        err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        for line in (err[-5:] if err else []):
            print(f"{'':22s}   stderr: {line[:100]}")

ok = all(c == 0 for c in codes)
print("ALL_GREEN" if ok else f"SOMETHING_RED {codes}")
sys.exit(0 if ok else 1)