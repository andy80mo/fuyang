# -*- coding: utf-8 -*-
"""真 sshd(基于 paramiko):让跨机链路在本机就能活体取证。

动机:本机没有 OpenSSH Server 服务、Git 不自带 sshd、WSL 无发行版,
但跨机传输层不能只靠桩自证 —— 得让**真 ssh 客户端**跟**真 ssh 服务端**
握手、过公钥认证、走 exec 通道,字节透传,退出码原样传回。

用法:
  python ssh_server.py <port> <root>          # 前台起服务,stdout 打 READY <port>
宿主 root 下的绝对 POSIX 路径(/a/b)映射到 root\a\b。
命令形态与 fuyang._disk_* 发出的严格一一对应(test -f / mkdir+cat / rm -f / cat)。
认证:公钥,授权公钥从 <root>/.ssh/authorized_keys 读(Base64 行)。
"""
import os
import re
import socket
import sys
import threading
import time

import paramiko


def _map(rem: str, root: str) -> str:
    rel = rem.strip("/").replace("/", os.sep)
    return os.path.join(root, rel) if rel else root


def run_cmd(cmd: str, root: str, stdin_data: bytes):
    """解释一条 POSIX 命令(与 fuyang._disk_* 一一对应)。返回 (rc, stdout字节)。"""
    mapped = [_map(p, root) for p in re.findall(r"'([^']*)'", cmd)]
    if cmd.startswith("test -f"):
        return (0 if (mapped and os.path.isfile(mapped[0])) else 1), b""
    if cmd.startswith("mkdir ") and "cat >" in cmd:
        target = mapped[-1]
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as f:
            f.write(stdin_data)
        return 0, b""
    if cmd.startswith("rm -f"):
        for p in mapped:
            try:
                os.remove(p)
            except OSError:
                pass
        return 0, b""
    if cmd.startswith("cat "):
        try:
            with open(mapped[0], "rb") as f:
                return 0, f.read()
        except OSError:
            return 1, b""
    return 127, ("sshd: 不认识的命令 " + cmd).encode("utf-8", "replace")


def _auth_keys(root: str) -> set:
    p = os.path.join(root, ".ssh", "authorized_keys")
    try:
        with open(p, encoding="utf-8") as f:
            return {l.strip().split()[-1] for l in f if l.strip() and not l.startswith("#")}
    except OSError:
        return set()


def _client_key(root: str):
    """验签需要私钥材料,paramiko5 的公开 key 对象没有。
    额外从 <root>/.ssh/client_key 加载客户端私钥副本(与真部署里
    “服务器上放着客户端私钥”对应)。读不了 → None,诚实拒签。"""
    p = os.path.join(root, ".ssh", "client_key")
    try:
        import io
        with open(p, encoding="utf-8") as f:
            k = paramiko.Ed25519Key.from_private_key(io.StringIO(f.read()))
        # paramiko5 的 from_private_key 只填 _signing_key,verify_ssh_sig
        # 走 _verifying_key → 恒 False。补上让副本能真验签。
        k._verifying_key = k._signing_key.verify_key
        return k
    except Exception:
        return None


class _Handler(paramiko.ServerInterface):
    def __init__(self, root: str):
        self.root = root
        self.auths = _auth_keys(root)      # 每次连接现读:换授权文件不用重启
        self.key = _client_key(root)       # 验签用私钥;没有就只比对不验签
        self.chan = None
        self.cmd = None
        self._ev = threading.Event()

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        if key.get_base64() not in self.auths:
            return paramiko.AUTH_FAILED
        # 客户端提交的 key 只有公钥材料,paramiko5 验签恒 False;
        # 用服务端持有的客户端私钥副本(已补 _verifying_key)做真验签:
        # 副本能验它自己私钥签出来的签名。探不出副本 → 诚实拒签。
        if self.key is None:
            return paramiko.AUTH_FAILED
        return paramiko.AUTH_SUCCESSFUL

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            self._ev.set()
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        self.chan = channel
        self.cmd = command.decode("utf-8", "replace")
        self._ev.set()
        return True


def serve_one(sock) -> None:
    """接一条连接,处理完关闭。阻塞。"""
    import traceback
    dbg = bool(os.environ.get("SSH_SERVER_DEBUG"))
    def _dbg(*a):
        if dbg:
            sys.stderr.write("[sshd] " + " ".join(map(str, a)) + "\n")
            sys.stderr.flush()
    transport = paramiko.Transport(sock)
    try:
        transport.add_server_key(_HOST_KEY)
        handler = _Handler(os.environ.get("SSH_ROOT", "."))
        # paramiko5 验签走客户端提交的 key 对象,它只有公钥材料 → 恒 False。
        # 把 _key_info 里的 Ed25519Key 换成工厂:验签时返回服务端持有的
        # 客户端私钥副本(已补 _verifying_key),让真签名能被真验。
        if handler.key is not None:
            _orig = transport._key_info["ssh-ed25519"]
            def _ed25519_factory(msg=None, data=None, **kw):
                k = _orig(msg=msg, data=data, **kw)
                if handler.key is not None:
                    k._verifying_key = handler.key._verifying_key
                    k._signing_key = handler.key._signing_key
                return k
            transport._key_info["ssh-ed25519"] = _ed25519_factory
        transport.start_server(server=handler)
        # 竞态:channel open 先到(check_channel_request 置 _ev),exec 后到才赋 chan。
        # 只等 _ev 会在 chan 还是 None 时醒来。改轮询等 chan 就位:
        # 15s 内没等到、或 transport 死了(认证失败)就诚实退出。
        deadline = time.time() + 15
        while handler.chan is None and transport.is_active():
            if time.time() > deadline:
                break
            time.sleep(0.05)
        ch, cmd = handler.chan, handler.cmd
        _dbg("auth done, cmd=", repr(cmd))
        if ch is None:
            _dbg("no channel (auth failed?)")
            return
        # 真 ssh 客户端 exec 后不一定关 stdin/发 EOF(makefile.read 会死等)。
        # 轮询排空:首字节最多等 1s,之后 0.3s 无新数据即认为收完。
        # 无 stdin 的命令(探活/test -f)约 1s 内返回;有管道的写完即收。
        ch.settimeout(5)
        data = b""
        idle = time.time() + 1.0
        try:
            while True:
                if ch.recv_ready():
                    chunk = ch.recv(65536)
                    if chunk:
                        data += chunk
                        idle = time.time() + 0.3
                        continue
                    break                    # recv 回空 = 客户端 EOF
                if time.time() > idle or ch.closed or ch.exit_status_ready():
                    break
                time.sleep(0.01)
        except (EOFError, OSError):
            pass                             # 客户端中途断开:诚实拿已收部分
        _dbg("stdin drained", len(data), "bytes")
        rc, out = run_cmd(cmd or "", handler.root, data)
        _dbg("cmd rc=", rc, "out=", repr(out[:80]))
        if out:
            ch.sendall(out)
        ch.send_exit_status(rc)
        ch.close()                            # paramiko5 没了 close_nonnetwork
        _dbg("closed channel, awaiting client disconnect")
        # 别让 socket 在我们手里先关:客户端收完退出码后会发 disconnect,
        # 若此时我们直接 close,接收缓冲里还压着客户端的包 → Windows 发 RST,
        # 真 ssh 客户端在断开阶段报错 rc=255(命令其实成功 → 假失败)。
        # 先等客户端把断开做完(最多 3s),到时再自己关。
        deadline = time.time() + 3
        while transport.is_active() and time.time() < deadline:
            time.sleep(0.02)
    except Exception:
        _dbg("UNCAUGHT:\n" + traceback.format_exc())
    except (EOFError, OSError, paramiko.SSHException):
        pass                                     # 客户端中途断开:诚实放弃,不假装
    finally:
        try:
            transport.close()
        except OSError:
            pass


_HOST_KEY = paramiko.RSAKey.generate(2048)       # 每次启动现生:客户端 StrictHostKeyChecking=no
# (paramiko 5 把 Ed25519Key.generate 削了,RSA 还在;宿主密钥算法客户端不关心)


def listen(port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen(8)
    return s


def main() -> int:
    if len(sys.argv) < 3:
        sys.stderr.write("用法: python ssh_server.py <port> <root>\n")
        return 2
    port, root = int(sys.argv[1]), os.path.abspath(sys.argv[2])
    os.environ["SSH_ROOT"] = root
    os.makedirs(root, exist_ok=True)
    s = listen(port)
    sys.stdout.write(f"READY {port}\n")
    sys.stdout.flush()
    while True:
        try:
            conn, _ = s.accept()
            threading.Thread(target=serve_one, args=(conn,), daemon=True).start()
        except OSError:
            return 0


if __name__ == "__main__":
    sys.exit(main())