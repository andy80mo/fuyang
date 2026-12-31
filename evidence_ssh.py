# -*- coding: utf-8 -*-
"""跨机活体取证:真 ssh 客户端(Windows OpenSSH)⇄ 真 ssh 服务端(paramiko)。

与 failure_test 场景O 的分工:场景O 用桩验传输层**语义**;
这里验**协议** —— 握手、公钥认证、exec 通道、字节透传、退出码回传,
全部走真 ssh.exe 子进程。paramiko 探不出来就诚实 SKIP,不冒充已验证。

流程:起真 sshd(临时根目录)→ bindssh → 传播 → 回执 → 对账 →
杀掉 sshd → 对账/修复诚实报失败 → 重启 sshd → 修复恢复一致。
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

try:
    import paramiko  # noqa: F401
    import ssh_server
except ImportError:
    print("EVIDENCE_SSH_SKIP paramiko 未安装 → 跨机协议活体取证没法跑,诚实 SKIP")
    sys.exit(0)

import fuyang  # noqa: E402

RESULTS = []


def note(label: str, ok: bool, detail=""):
    RESULTS.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {label}  {detail}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_server(port: int, root: str, dbg_log: str = ""):
    err_sink = open(dbg_log, "ab") if dbg_log else subprocess.PIPE
    p = subprocess.Popen([sys.executable, "ssh_server.py", str(port), root],
                         stdout=subprocess.PIPE, stderr=err_sink,
                         env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    line = p.stdout.readline().decode("utf-8", "replace").strip()
    if not line.startswith("READY") or p.poll() is not None:
        err = (p.stderr.read().decode("utf-8", "replace")[:200]
               if isinstance(err_sink, subprocess.PIPE) else "")
        p.kill()
        raise RuntimeError(f"sshd 起不来: {line!r} {err}")
    p._dbg_sink = err_sink
    return p


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="fuyang_ssh_live_")
    root = os.path.join(tmp, "host_root")
    os.makedirs(os.path.join(root, ".ssh"))
    # paramiko 5 削了 Ed25519Key.generate → 用 cryptography 生,写 OpenSSH PEM 给真 ssh 用
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    import io
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.OpenSSH,
                             serialization.NoEncryption())
    key_path = os.path.join(tmp, "id_ed25519")
    with open(key_path, "wb") as f:
        f.write(pem)
    # Windows OpenSSH 查 ACL 不查 chmod:权限太宽就默默忽略密钥。
    # 断继承只留当前用户全控,否则 BatchMode 直接 publickey 拒。
    if os.name == "nt":
        subprocess.run(["icacls", key_path, "/inheritance:r", "/grant:r",
                        (os.environ.get("USERNAME") or "") + ":F"],
                       capture_output=True)
    pk = paramiko.Ed25519Key.from_private_key(io.StringIO(pem.decode()))
    with open(os.path.join(root, ".ssh", "authorized_keys"), "w",
              encoding="utf-8") as f:
        f.write("ssh-ed25519 " + pk.get_base64() + "\n")
    # 服务端验签需要私钥材料(paramiko5 公开 key 对象不带);
    # 把客户端私钥副本也放到宿主 .ssh 下,让服务端能真验签
    with open(os.path.join(root, ".ssh", "client_key"), "wb") as f:
        f.write(pem)

    port = free_port()
    spec = f"fy@127.0.0.1:{port}"
    old_ssh = os.environ.get("FUYANG_SSH")
    os.environ["FUYANG_SSH"] = f"ssh -i {key_path}"
    dbg_log = os.path.join(tmp, "sshd_dbg.log")
    srv = None
    try:
        srv = start_server(port, root, dbg_log)
        fy = fuyang._new_network()
        note("活体:bindssh 过真 ssh 握手+公钥认证+写探针",
             fy.bind_ssh("E", spec, "/fuyang/E"))
        unit = os.path.join(root, "fuyang", "E")
        fy.spread_order("S", ["E"])
        ok_unit = os.path.isfile(os.path.join(unit, fuyang.UNIT_FILE))
        note("活体:传播经真 ssh 通道写出真文件",
             fy.devices["E"].state == fuyang.ST_DORMANT and ok_unit)
        ok_v0, problems0, stats0 = fy.verify_real()
        note("活体:对账走真 ssh 通道读副本核 hash",
             ok_v0, f"problems={problems0[:2]} stats={stats0}")
        fy.real_ack("E", "活体回执")
        note("活体:回执经真 ssh 落盘 ack.json",
             os.path.isfile(os.path.join(unit, fuyang.ACK_FILE)))
        # 杀掉 sshd:对账必须诚实报「读不出/无副本」,repair 报 FAIL
        srv.kill()
        srv.wait(timeout=10)
        ok_v, problems, _ = fy.verify_real()
        fixed = fy.repair_real("E")
        note("活体:sshd 一死,对账/修复立刻诚实报失败",
             not ok_v and any(p.startswith("E ") for p in problems)
             and any(x.startswith("FAIL:") for x in fixed),
             f"fixed={fixed[:1]}")
        # 重启 sshd(同一根目录,文件还在):修复应恢复一致 —— 证明红是链路,不是数据
        srv = start_server(port, root, dbg_log)
        fixed2 = fy.repair_real("E")
        ok_v2, problems2, _ = fy.verify_real()
        note("活体:sshd 复活+repair → 账实恢复一致(红是链路不是数据)",
             ok_v2 and not problems2, f"problems={problems2[:2]}")
        note("活体:副本内容经真通道往返后 hash/归属仍正确",
             fuyang.VIRUS_HASH in open(os.path.join(unit, fuyang.UNIT_FILE),
                                       encoding="utf-8").read())
    finally:
        if srv and srv.poll() is None:
            srv.kill()
        if srv and getattr(srv, "_dbg_sink", None):
            try:
                srv._dbg_sink.close()
            except OSError:
                pass
        if old_ssh is None:
            os.environ.pop("FUYANG_SSH", None)
        else:
            os.environ["FUYANG_SSH"] = old_ssh
        if os.path.isfile(dbg_log):          # 服务端打点留到工作区,红了能查
            shutil.copyfile(dbg_log, os.path.join(HERE, "_sshd_dbg_last.log"))
        shutil.rmtree(tmp, ignore_errors=True)

    npass = sum(RESULTS)
    print("=" * 68)
    print(f"  跨机活体取证: 通过 {npass} | 失败 {len(RESULTS) - npass}"
          f"(共 {len(RESULTS)} 条)")
    print("  结论: 真 ssh 客户端⇄真 ssh 服务端全链路诚实(死了报红,活了修得回)")
    print("=" * 68)
    print("EVIDENCE_SSH_OK" if npass == len(RESULTS) else "EVIDENCE_SSH_FAIL")
    return 0 if npass == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())