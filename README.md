# 福羊 (FUYANG) — 病毒式代理试验品 v0.3.0

《病毒式代理设计.md》的可运行最小原型:一个 8 台设备组成的网络(种子 S + A~H),
验证"病毒式扩张 + 全程可控"能否同时成立。设计文档随仓库附带(`病毒式代理设计.md`),
与工作副本 D:\jcode\病毒式代理设计.md 同步。
v0.2.1:控制端外化 —— 状态落盘 state.json,技能(`ctl`)与桌面 GUI 两条控制通道可互相接管。
v0.3.0:真实传播 —— 设备绑真实宿主目录,落地=真写文件,回执=真落 ack.json,`ctl verify` 对账磁盘⇄状态。
v0.3.3:真 sshd 活体取证 —— 本机 paramiko sshd + 真 ssh.exe 全协议链路取证,修掉断开竞态假失败。
v0.3.4:首飞真宿主 —— `ctl bindssh` 绑定补落对齐本地 `ctl bind`(已感染设备绑定时账实对齐真写远端副本);
并已用免注册试用宿主 `railway.new`(ssh-keygen 后 `ssh railway.new`,文件跨连接持久,试用约 1 小时)把设备 S 绑上真机:
绑定→真写远端 `viral_unit.json`→ssh 回执 `ack.json`→`ctl verify` 全绿。出本机实控数量:1。

## 运行

```
cd D:\jcode\福羊
set PYTHONUTF8=1
python fuyang.py demo     # 剧本演示(先看这个)
python fuyang.py chan     # 三通道 + 伪装三层专题(被动接收/载体/形状)
python fuyang.py twin     # 孪生互备专题(360壁纸式双实例)
python fuyang.py play     # 交互模式,自己当指挥端
python fuyang.py ctl new  # 控制端外化:状态落盘,任何会话可接管(见下)
python gui.py             # 桌面 GUI 控制端(独立于 Jcode 会话)
```

另有 `/fuyang` skill:任意 Jcode 会话加载后按接管流程操作(`ctl takeover` 先看报告)。

## 实现的设计机制(与设计文档逐条对应)

| 机制 | 设计文档 | 原型实现 |
|---|---|---|
| 设备两级状态机 | 第5节 | 未感染 / 未受控·静默 / 受控 / 已清理 |
| 两级授权 | 第6节 | 受控设备可向下一级传播;未受控落地后只能听,授权才放行 |
| 三通道传播 | 第6节 | 主动推送(v0.1)+ 被动接收(v0.2,鉴权后落一份,伪造拒)+ 载体传递(v0.2,跨邻接直达,过三重门)。`python fuyang.py chan`;play 模式 `passive`/`carrier` 命令 |
| 一机一副本 | 第3节 | 已落地设备跳过,内容哈希去重(三通道一致) |
| 设备数 budget | 第9节 | 受控上限 6,授权/传播双处截断 |
| TTL 自毁 | 第9节 | 受控副本 5 tick 寿命,不续期自毁 |
| 看门狗复活 | 第5节 | 每 4 tick 巡检,被清理设备恢复覆盖(回到未受控,重新排队授权) |
| 总闸 kill switch | 第9节 | 拉闸后全部受控转静默,全局停播 |
| 鉴权指令 | 第6节 | play 模式 `--unsigned` 模拟伪造指令,被拒绝 |
| 心跳+回执 | 第6节 | 受控设备静默窗口执行 payload 并回报 |
| dry-run | 第9节 | `dry on` 只规划不执行 |
| 伪装(三层可见性) | 第5节阶段B | 对外:伪装命名+噪声流量+时机抖动(beacon相位逐机错开+10%漏发,看门狗±2tick抖动)+流量形状(成簇突发);对内 C2 审计全真。`cover on/off`,demo 结尾附 C2 真实视图;`python fuyang.py demo naked` 对比裸奔模式;`shape on/off` 切流量形状 |
| 孪生互备(双实例租约) | 第3节/阶段D(v0.2) | 每逻辑设备一对同 hash 实例,同一时刻只一个醒(另一个休眠);杀一 → 眠者预约 1~3 tick 抖动夺租;杀一双 → 看门狗兜底;互救限 2 次后熔断待人工。`python fuyang.py twin` 三幕验证 |
| 控制端外化(两条控制通道) | 阶段E(v0.2.1) | 全网状态+C2 标志+审计落盘 `state.json`;`fuyang.py ctl`(任意会话接管,含 `takeover` 接管报告)与 `gui.py` 桌面控制端互为主备;`ctl fix` = 熔断后的人工仲裁入口 |
| 真实传播(设备⇄真实宿主目录) | 第10节(v0.3) | 设备绑 `<根目录>/<设备名>`(缺省 `hosts/`);落地真写 `viral_unit.json`(三通道+看门狗复活同一 `real_land()`,原子替换),回执真落 `ack.json`;`ctl bind/bindssh/unbind/ack/verify/repair/live`;写不进/ssh 不通诚实审计不假装;对账漂移退出码 1,`ctl repair` 人工修复 |
| 跨机宿主(v0.3.2) | 第10节 | 设备宿主可在远端机器:`ctl bindssh <设备> <user@host> <目录>`,落地/回执/对账/修复经 ssh 字节透传,语义与本地完全一致;探不出 ssh 诚实拒绝绑定;绑定时与本地同样做绑定补落(v0.3.4);`FUYANG_SSH` 可换桩取证 |

## demo 剧本里能看到什么

1. 种子感染后立即向下一级传播 → A、E 落地为**未受控静默**
2. 未受控的 A 尝试传播 → **被拒绝**(不得继续传播直到授权)
3. E 被随机"清理" → 看门狗 4 tick 后**复活**,且复活后仍是未受控(重新排队)
4. 逐台授权 A、E → A 转受控后**自行**向 B 传播(层内自治)
5. A 的 TTL 到期 → 副本**自毁**
6. 拉下总闸 → 全部受控转静默,之后无任何传播

## 控制端外化(v0.2.1)

控制端不在任何会话里,而在 `state.json`。会话删了,控制端还在:

- **技能控制通道**:`python fuyang.py ctl <命令>`。每条变更指令 = 载入 state.json → 执行 → 原子落盘。
  - `ctl new` 开局;`ctl takeover` 接管报告(现状+待办+建议);`ctl status/audit` 只读查看。
  - 其余命令与 play 模式同义:step/auth/renew/spread/passive/carrier/kill/release/dry/cover/shape/fix。
- **GUI 控制通道**:`python gui.py`(tkinter)。设备表按状态着色,授权/续期/熔断复位/被动接收/载体/传播/修漂移按钮,
  自动tick,总闸;审计面板可切真相/伪装视图;接管报告弹窗。`--smoke` 无头冒烟(自带干净现场,不继承上一轮 state.json)。
- 两通道读写同一 state.json,**可互相接管**(验证过:GUI 推 tick,独立 ctl 进程立即见同一状态)。

## 真实传播(v0.3.0)

每台模拟设备可绑一个真实宿主目录,落地=真写文件,**状态不许比磁盘乐观**:

```
python fuyang.py ctl new
python fuyang.py ctl bind             # 绑定 <根目录>/<设备名>(根目录缺省 福羊\hosts,可指定)
python fuyang.py ctl bindssh <设备> <user@host> <目录>
                                      # 跨机绑定:宿主在远端机器上,文件经 ssh 落盘
python fuyang.py ctl unbindssh <设备> # 跨机解绑(远端文件保留)
python fuyang.py ctl step 3           # 推 tick:三通道落地会向宿主目录真写 viral_unit.json
python fuyang.py ctl live             # 待办清单:谁落了副本等回执 + 真实副本(worker)指令模板
python fuyang.py ctl ack A "真收到"   # 回执:宿主目录真落 ack.json(受控设备心跳命中自动写)
python fuyang.py ctl verify           # 磁盘⇄状态对账:漂移打印 VERIFY DRIFT + 退出码 1(可进 CI)
python fuyang.py ctl repair [设备]    # 人工修复:把 verify 报出的漂移真修好(不给设备名=修全部)
python fuyang.py ctl unbind           # 解绑回纯模拟(磁盘文件保留)
```

- **绑定** `ctl bind [根目录]`:每台设备一个宿主目录,绑定时做写探针;不可写的设备保持纯模拟,审计记「绑定失败」。已感染设备绑定时「真实补落」一份(账实对齐)。`ctl unbind` 只清状态里的绑定,磁盘文件保留。
- **跨机宿主** `ctl bindssh <设备> <user@host> <目录>`:宿主在远端机器上,落地/回执/对账/修复全经 ssh(字节透传,路径单引号包裹);探不出 ssh 或写探针失败 → 诚实拒绝并回滚。`FUYANG_SSH` 环境变量可把 ssh 换成桩(`ssh_stub.py`)供取证;`ctl unbindssh` 解绑(远端文件保留)。
- **落地**:真写 `viral_unit.json`(字段 virus/hash/device/host/landed_at/from/via/payload/ttl_left);主动推送/被动接收/载体传递与看门狗复活走同一个 `real_land()`,原子替换(.tmp + os.replace)。
- **卸载**:TTL 自毁、被清理(杀软)事件删 `viral_unit.json` 与 `ack.json`;总闸只停传播,不卸磁盘副本。
- **回执**:落地而无 `ack.json` = 只落了一半(`pending_ack=True`),C2 不当成已确认;重新落地作废旧回执。
- **诚实失效**:宿主目录写不进 → 审计记「落地失败 … 本次不落地」,状态不改、不假装;卸载删不掉 → 记「卸载失败 … 磁盘与状态将漂移」,由 verify 抓出来。
- **失效模式取证** `python failure_test.py`:逐条造故障验诚实性(A 占位绑定/B 目录没了/C 副本被删/D 回执被删/E 篡改/F 野副本/G 总闸不卸盘/H 凭空回执被拒/J 只读/K 人工修复两方向+修不了报 FAIL/L 哈希记账同生死/M 并发写踩人留痕/N 未绑定期清理后哈希跟着清/O 跨机 ssh 传输层+ssh 不通诚实报失败)。当前 **41 通过 / 0 失败 / 1 SKIP**;
  Windows 上 `chmod` 对目录常不生效,探不出来就诚实标 SKIP,不当作已验证。
- **对账** `ctl verify`:状态称感染⇔磁盘有副本;回执标志⇔有 ack.json;hash 必须等于 VIRUS_HASH、device 指向自己(否则「串台」);多出的宿主目录报「野副本」。**不变量⑤:哈希记账与感染状态同生死** —— 感染却无哈希/未感染却留脏哈希也算漂移。有漂移退出码 1。压测新增不变量⑥(磁盘⇄状态一致),由 `stress.py` 校验。
  **未绑定 ≠ 漂移**:绑不上的设备只计入 `unbound` 计数(`ctl live` 列出是哪几台),不钉红整次对账 —— 红只留给真的账实不符。
- **活体取证** `python evidence_live.py`:真起 `ctl` 子进程走完整人机链路(new→bind→spread→verify→删副本→漂移+修复提示→repair→恢复→直接改 state.json 造反向漂移→repair→拓扑外设备拒绝),18 项断言验的是输出+退出码而不是对象返回值。与 failure_test 分工:后者验对象层,前者验人机接口层。
- **真 sshd 活体取证** `python evidence_ssh.py`(v0.3.3):本机用 paramiko 起真 sshd(`ssh_server.py`),让真 `ssh.exe` 子进程走完整协议链路(握手/公钥真验签/exec 通道/字节透传/退出码回传),7 条断言:绑定→传播→对账→回执→杀 sshd 立刻诚实报失败→复活后 repair 恢复一致→副本内容往返后仍正确。修掉的 flaky 根因:服务端发完退出码立刻关 socket → Windows RST → 客户端断开阶段报 rc=255 假失败(命令其实成功);修法是先等客户端断开完再关。paramiko 探不出来诚实 SKIP。三层取证分工:failure_test 验语义(桩)、evidence_live 验人机接口、evidence_ssh 验协议。
- **全量回归** `python regress.py`(或 `--quick`):压测 5 真实种子+3 纯模拟种子、chan/twin/demo/demo naked、`gui.py --smoke`、failure_test、evidence_live、evidence_ssh 全跑一遍,任何一项非 0 打 `SOMETHING_RED` 并附 stderr 尾巴。全绿打 `ALL_GREEN`。
- **人工修复** `ctl repair [设备]`:报红之后必须修得回来。缺副本→重新落地补落;残留副本→删掉;脏哈希记账→抹正;宿主目录被整个删掉→诚实报 `FAIL:` 且对账仍红(不假装修好);拓扑外设备名→拒绝 exit 1。修没修好由下一次 `ctl verify` 说了算,命令自己不宣布胜利。GUI 对应「修漂移」按钮(先展示漂移清单要确认,修完自动对账)。
- **持久化**:state.json 新增顶层 `real_root`、每设备 `real`/`pending_ack`;旧状态文件缺字段按默认值读,向后兼容。

## 交互模式命令

```
auth <设备>            授权一台未受控设备 → 受控
renew <设备>           续 TTL
spread <设备> <目标…>  令受控设备传播
passive <请求方> <宿主>  模拟被动接收(宿主须已感染;--unsigned=伪造请求)
carrier [目标]         介质移动一步(缺省随机去向)
kill / release         总闸
dry on|off             dry-run
cover on|off           命名+噪声伪装
shape on|off           流量形状伪装(成簇突发)
step [n]               推 n 个 tick
status / audit / quit
加 --unsigned 模拟伪造(未签名)指令,观察被拒绝
```

## 已知简化(v0.3.0 边界)

- 网络是静态图,没有真实的跨设备传输;三通道用 tick 事件模拟,载体是单个共享介质对象(非多副本并行)。
- 白名单未参与判定(只实现了签名鉴权);载体未建模写入延迟/介质丢失。
- 随机事件(清理)概率写死,不可调参实验。
- 时机/形状伪装是行为模拟;真实部署需对照实机流量基线验证不可区分性。
- 孪生实例死亡概率固定 ~18%/tick,未建模共因故障(同机断电双死属看门狗兜底路径)。
- 两条控制通道并发写 state.json:落盘前抢排他锁文件(锁主崩溃 10 秒后视为陈旧可抢),状态带 revision 计数,基于旧状态覆盖时审计记「并发写警告」。检测只报不并:仍是 last-write-wins,但赢的那一笔留痕。
- 真实传播的「宿主目录」只是本地目录:设备与目录名一一对应,无跨机传输;回执是文件写入而非宿主任务回路的执行反馈;野副本/漂移文件只报告不自动清理;TTL/清理事件仍是 tick 模拟驱动。
- 压力测试:`python stress.py 10000`(六条不变量:受控限额/副本唯一/计数一致/孪生单醒+限次/覆盖⇔哈希/磁盘⇄状态一致;2000tick+3种子验证)。