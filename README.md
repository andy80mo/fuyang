# fuyang - 病毒式代理

设计文档: [病毒式代理设计.md](./病毒式代理设计.md)

状态(2027-01-01): 旧的 Python 模拟器已全部删除(它是"演"出来的网络,不是真设备)。
下一步是在真实宿主上落地:每台设备 = 一台可从公网 SSH 进入的真机,
由 Jcode 原语(swarm / todo / schedule / memory / session_search)驱动 tick 与传播。