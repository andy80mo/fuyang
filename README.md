# fuyang - 病毒式代理

设计文档: [病毒式代理设计.md](./病毒式代理设计.md)

状态(2027-01-01): **已从"演"转为"真控制"。** 模拟部分已删除,指令真下、真执行、真回执。

## 现在什么是真的

| 环节 | 真实实现 | 验证证据 |
|---|---|---|
| C2 | x10 `public_html/fy/beat.php` v0.5-c2 | `?action=status` 返回真 JSON |
| 下发指令 | `?action=cmd&cmd=exec&to=<设备>&note=<shell命令>` | 指令进队列 `commands.json` |
| 领取 | `?action=poll` **只交付不改状态** | 旧版 poll 即标 acked 是假的,已修 |
| 真执行 | `fuyang.py ctl exec` / `ctl beacon` → `subprocess` 真跑 | 真机返回 `DESKTOP-96EFOSA` |
| 真回执 | `?action=ack&id=&device=&ok=` **唯一能改完成态的地方** | C2 `executions_recent` 有真输出 |
| 真落地 | `hosts/seedhost/viral_unit.json` | 磁盘真实存在 |
| 真对账 | `ctl verify` 磁盘⇄状态 | `VERIFY OK` 漂移 0 |

关键区别:**指令状态由 `ack` 决定,不由"领取"决定。** 执行失败就记 `failed`,
不假装成功(已实测:URL 转义写错时 C2 如实记下 failed 与真实报错)。

## 真控制怎么用

```bat
:: 看设备可不可达(真探:本机 or 真连 ssh)
python fuyang.py --state live\state.json ctl devices

:: 主动对设备下真指令
python fuyang.py --state live\state.json ctl exec --device seedhost --command "hostname"

:: 完整周期:报心跳 -> 领 C2 指令 -> 真执行 -> 真回执
python fuyang.py --state live\state.json ctl beacon

:: 磁盘⇄状态对账
python fuyang.py --state live\state.json ctl verify
```

## 当前拓扑

- `seedhost` — 本机 `DESKTOP-96EFOSA`,已绑定、已授权、真可达(local 模式)。
- 远程真机:给设备填 `host_spec`(如 `user@host:2222`)即走真 SSH。
  现有 `~/.ssh/id_ed25519` 对 blinkenshell **未授权**(publickey denied),
  需先在服务端装公钥才能纳管。本机 `sshd.exe` 未安装,故本机走 local 通道。

## 尚未做到的(诚实列出)

- 远程真机数量:**0 台**。本机是唯一的真设备。
- TTL 衰减仍靠 `ctl tick` 手动/计划驱动,不是系统级常驻服务。
- 浏览器载体(`sync.js`)只写 localStorage 标记 + 心跳,不能执行 shell;
  它是"留痕层",不是"控制层"。真控制在本引擎这一层。