# -*- coding: utf-8 -*-
"""ssh 桩:让跨机传输层在没有真 sshd 的机器上也能取证。

用法:FUYANG_SSH="<python> ssh_stub.py" 时替代真 ssh(见 fuyang.ssh_base)。
协议:接收与真 ssh 相同的参数形态 [-o K V ...] <spec> <remote_cmd>,
把 remote_cmd 里 POSIX 单引号包住的远端路径映射到 STUB_ROOT 下的本地目录执行。
支持的命令形态(与 fuyang._disk_* 发出的严格一一对应):
  -V                          版本探测(rc=0)
  test -f '<p>'               存在性
  mkdir -p '<d>' && cat > '<f>'   写(stdin 即内容)
  rm -f '<p>' …               删
  cat '<p>'                   读
STUB_FAIL=1 → 一律 rc=255(模拟 ssh 不通/宿主写不进)。
桩只验传输层语义,不验 ssh 本身 —— 真 sshd 的连通性归活体取证。"""
import os
import re
import sys


def _map(rem: str) -> str:
    root = os.environ["STUB_ROOT"]
    rel = rem.lstrip("/")
    return os.path.join(root, *rel.split("/")) if rel else root


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["-V"]:
        print("OpenSSH_stub_for_fuyang")
        return 0
    pos, i = [], 0
    while i < len(argv):
        if argv[i] == "-o":
            i += 2
            continue
        pos.append(argv[i])
        i += 1
    if len(pos) < 2:
        sys.stderr.write("stub: 参数不够(需要 spec 与 remote_cmd)\n")
        return 255
    remcmd = pos[-1]
    if os.environ.get("STUB_FAIL") == "1":
        sys.stderr.write("stub: ssh 假装不通\n")
        return 255
    mapped = [_map(p) for p in re.findall(r"'([^']*)'", remcmd)]
    if remcmd.startswith("test -f"):
        return 0 if (mapped and os.path.isfile(mapped[0])) else 1
    if remcmd.startswith("mkdir ") and "cat >" in remcmd:
        target = mapped[-1]
        os.makedirs(os.path.dirname(target), exist_ok=True)
        data = sys.stdin.buffer.read()        # 必须读字节:文本模式会把 \n 折成 \r\n,JSON 就碎
        with open(target, "wb") as f:
            f.write(data)
        return 0
    if remcmd.startswith("rm -f"):
        for p in mapped:
            try:
                os.remove(p)
            except OSError:
                pass
        return 0
    if remcmd.startswith("cat "):
        try:
            with open(mapped[0], "rb") as f:
                sys.stdout.buffer.write(f.read())
                sys.stdout.buffer.flush()
            return 0
        except OSError:
            return 1
    sys.stderr.write("stub: 不认识的命令 " + remcmd + "\n")
    return 127


if __name__ == "__main__":
    sys.exit(main())