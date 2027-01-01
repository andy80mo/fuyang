# -*- coding: utf-8 -*-
"""
福羊 桌面 GUI 控制端 v0.3
==========================
第二条外化控制端:完全独立于 Jcode 会话存在。
与 `fuyang.py ctl` 读写同一个 state.json —— 两条控制端可互相接管
(任一条拉闸/授权/推 tick,另一条下次读取即见)。

真实传播:设备表新增「真实宿主」列,右侧新增 绑定宿主 / 宿主回执 / 磁盘对账
三个按钮 —— 桌面点三下就能把副本落到真实目录并做磁盘⇔状态对账。

用法:
  python gui.py           # 打开 GUI(桌面快捷方式:福羊控制端)
  python gui.py --smoke   # 无头冒烟:推若干 tick + 状态往返校验,不进主循环

已知简化:两个控制端同时写 state.json 时后写者胜(last-write-wins),
原子替换保证不会读半个文件;单人操作场景下无冲突。
"""
import contextlib
import io
import os
import random
import sys
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

import fuyang
from fuyang import (ST_CLEAN, ST_DORMANT, ST_CONTROL, ST_CLEANSED,
                    VIRUS_HASH, STEALTH_MAP)

STATE_COLOR = {
    ST_CONTROL:   "#d8f0d8",   # 受控:绿
    ST_DORMANT:   "#fdf3d0",   # 未受控·静默:黄
    ST_CLEANSED:  "#f6d5d5",   # 已清理:红
    ST_CLEAN:     "#f2f2f2",   # 未感染:灰
}


class FuyangGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("福羊控制端 · 外化 C2(state.json)")
        root.geometry("980x640")
        fy = fuyang.load_state()
        if fy is None:
            fy = fuyang._new_network()
            fuyang.save_state(fy)
        self.fy = fy
        self.auto_var = tk.BooleanVar(value=False)
        self.view_var = tk.StringVar(value="true")
        self.spread_var = tk.StringVar(value="")
        self._build()
        self.refresh()

    # ------------------------------------------------------------------ 布局
    def _build(self):
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")
        ttk.Button(top, text="推tick+1", command=lambda: self.do_step(1)).pack(side="left", padx=2)
        ttk.Button(top, text="推tick+10", command=lambda: self.do_step(10)).pack(side="left", padx=2)
        ttk.Checkbutton(top, text="自动tick", variable=self.auto_var,
                        command=self._auto_tick).pack(side="left", padx=6)
        ttk.Button(top, text="新网络", command=self.do_new).pack(side="left", padx=2)
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=6)
        ttk.Button(top, text="总闸", command=self.do_kill).pack(side="left", padx=2)
        ttk.Button(top, text="解除", command=self.do_release).pack(side="left", padx=2)
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=6)
        self._cover_var = tk.BooleanVar(value=self.fy.c2.cover)
        self._shape_var = tk.BooleanVar(value=self.fy.c2.shape)
        self._dry_var = tk.BooleanVar(value=self.fy.c2.dry_run)
        ttk.Checkbutton(top, text="伪装", variable=self._cover_var,
                        command=self._toggle_cover).pack(side="left", padx=2)
        ttk.Checkbutton(top, text="流量形状", variable=self._shape_var,
                        command=self._toggle_shape).pack(side="left", padx=2)
        ttk.Checkbutton(top, text="dry-run", variable=self._dry_var,
                        command=self._toggle_dry).pack(side="left", padx=2)

        mid = ttk.Frame(self.root, padding=(6, 0))
        mid.pack(fill="both", expand=True)

        # 左:设备表
        cols = ("name", "state", "ttl", "hash", "real", "twins", "breaker")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=10)
        heads = ("设备", "状态", "TTL", "副本hash", "真实宿主", "孪生", "熔断")
        widths = (50, 100, 45, 80, 150, 150, 45)
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w")
        self.tree.column("#0", width=0, stretch=False)
        self.tree.pack(side="left", fill="both", expand=True)
        for name, color in STATE_COLOR.items():
            self.tree.tag_configure(name, background=color)

        # 右:选中设备操作
        side = ttk.Frame(mid)
        side.pack(side="left", fill="y", padx=(8, 0))
        ttk.Label(side, text="选中设备:").pack(anchor="w")
        self.sel_label = ttk.Label(side, text="(无)", font=("Microsoft YaHei", 10, "bold"))
        self.sel_label.pack(anchor="w", pady=(0, 6))
        for text, fn in (("授权", self.do_auth), ("续期", self.do_renew),
                         ("熔断复位", self.do_fix), ("被动接收", self.do_passive),
                         ("载体移动", self.do_carrier)):
            ttk.Button(side, text=text, command=fn, width=12).pack(fill="x", pady=2)
        ttk.Label(side, text="传播到(空格分列):").pack(anchor="w", pady=(8, 0))
        row = ttk.Frame(side)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.spread_var, width=14).pack(side="left")
        ttk.Button(row, text="传播", command=self.do_spread).pack(side="left", padx=2)

        # 真实传播(设备⇄真实宿主目录)
        ttk.Separator(side, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(side, text="真实传播:", font=("Microsoft YaHei", 9, "bold")).pack(anchor="w")
        ttk.Button(side, text="绑定宿主", command=self.do_bind, width=12).pack(fill="x", pady=2)
        ttk.Button(side, text="宿主回执", command=self.do_ack, width=12).pack(fill="x", pady=2)
        ttk.Button(side, text="磁盘对账", command=self.do_verify, width=12).pack(fill="x", pady=2)
        ttk.Button(side, text="修漂移", command=self.do_repair, width=12).pack(fill="x", pady=2)

        ttk.Button(side, text="接管报告", command=self.do_takeover, width=12).pack(fill="x", pady=(8, 2))

        # 下:审计
        bottom = ttk.Frame(self.root, padding=6)
        bottom.pack(fill="both", expand=True)
        bar = ttk.Frame(bottom)
        bar.pack(fill="x")
        ttk.Radiobutton(bar, text="真相视图(审计)", variable=self.view_var,
                        value="true", command=self.refresh_audit).pack(side="left")
        ttk.Radiobutton(bar, text="伪装视图(宿主看到的)", variable=self.view_var,
                        value="cover", command=self.refresh_audit).pack(side="left", padx=8)
        self.audit = tk.Text(bottom, height=12, wrap="none",
                             font=("Consolas", 9), state="disabled")
        self.audit.pack(fill="both", expand=True)

        self.status = ttk.Label(self.root, text="", padding=(6, 3),
                                relief="groove", anchor="w")
        self.status.pack(fill="x", side="bottom")

        self.tree.bind("<<TreeviewSelect>>", lambda e: self.refresh_sel())

    # ------------------------------------------------------------------ 动作
    def _act(self, fn):
        """执行动作 → 落盘 → 刷新。两条控制端共用 state.json。"""
        fn()
        fuyang.save_state(self.fy)
        self.refresh()

    def do_step(self, n):
        def run():
            for _ in range(n):
                self.fy.step()
        self._act(run)

    def do_new(self):
        if not messagebox.askyesno("新网络", "重建网络?当前 state.json 将被覆盖。"):
            return
        def run():
            self.fy = fuyang._new_network()
            fuyang.save_state(self.fy)
        self._act(run)

    def _selected(self):
        sel = self.tree.selection()
        return self.fy.devices.get(sel[0]) if sel else None

    def do_auth(self):
        d = self._selected()
        if d:
            self._act(lambda: self.fy.authorize(d.name))

    def do_renew(self):
        d = self._selected()
        if d:
            self._act(lambda: self.fy.authorize(d.name, renew=True))

    def do_fix(self):
        d = self._selected()
        if d:
            self._act(lambda: self.fy.fix_breaker(d.name))

    def do_spread(self):
        d = self._selected()
        targets = self.spread_var.get().split()
        if d and targets:
            self._act(lambda: self.fy.spread_order(d.name, targets))

    def do_passive(self):
        d = self._selected()
        if not d:
            return
        infected = [x.name for x in self.fy.devices.values()
                    if x.name != d.name and x.state in (ST_CONTROL, ST_DORMANT)]
        requester = random.choice(infected) if infected else d.name
        self._act(lambda: self.fy.passive_receive(requester, d.name))

    def do_carrier(self):
        self._act(lambda: self.fy.carrier_move(""))

    # ---------------------------------------------------------- 真实传播动作
    def do_bind(self):
        root = filedialog.askdirectory(initialdir=fuyang.REAL_ROOT,
                                       title="选真实宿主根目录(设备将各占一个子目录)")
        if not root:
            return
        def run():
            self.fy.bind_real(root)
        self._act(run)

    def do_ack(self):
        d = self._selected()
        if not d:
            return
        note = simpledialog.askstring("宿主回执", f"{d.name} 的宿主备注:",
                                      initialvalue="副本已就位,等待授权")
        if note is None:
            return
        self._act(lambda: self.fy.real_ack(d.name, note))

    def do_verify(self):
        """磁盘⇔状态对账:结果弹窗(漂移逐条列出,不藏)"""
        ok, problems, stats = self.fy.verify_real()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fuyang.live_manifest(self.fy)
        win = tk.Toplevel(self.root)
        win.title("磁盘对账" + ("一致" if ok else " 有漂移"))
        win.geometry("700x520")
        txt = tk.Text(win, font=("Consolas", 9))
        txt.insert("1.0", f"对账结果: {'一致' if ok else '有漂移'}   "
                          f"磁盘副本={stats.get('landed', 0)} 已回执={stats.get('acked', 0)} "
                          f"待回执={stats.get('pending', 0)}\n\n")
        txt.insert("end", buf.getvalue())
        txt.config(state="disabled")
        txt.pack(fill="both", expand=True)
        self._act(lambda: None)          # 落盘 + 刷新(审计里多了对账痕迹)

    def do_repair(self):
        """人工修复:对账抱出来的漂移当场修(缺副本就补落,多副本就删掉)"""
        ok, problems, _ = self.fy.verify_real()
        if ok:
            messagebox.showinfo("修漂移", "对账一致,无漂移需修。")
            return
        detail = "\n".join(problems[:10])
        if not messagebox.askyesno("修漂移", "将对账抱出的漂移做人工修复:\n" + detail):
            return
        self._act(lambda: self.fy.repair_real())
        ok2, problems2, _ = self.fy.verify_real()
        if ok2:
            messagebox.showinfo("修漂移", "已修好,对账恢复一致。")
        else:
            messagebox.showwarning(
                "修漂移:仍有漂移",
                "修完仍不一致(磁盘写不进/删不掉):\n" + "\n".join(problems2[:10]))

    def do_kill(self):
        self._act(self.fy.kill)

    def do_release(self):
        self._act(self.fy.release)

    def _toggle_cover(self):
        self.fy.c2.cover = self._cover_var.get()
        self._act(lambda: None)

    def _toggle_shape(self):
        self.fy.c2.shape = self._shape_var.get()
        self._act(lambda: None)

    def _toggle_dry(self):
        self.fy.c2.dry_run = self._dry_var.get()
        self._act(lambda: None)

    def do_takeover(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fuyang.takeover_report(self.fy)
        win = tk.Toplevel(self.root)
        win.title("接管报告")
        win.geometry("560x460")
        txt = tk.Text(win, font=("Consolas", 9))
        txt.insert("1.0", buf.getvalue())
        txt.config(state="disabled")
        txt.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ 刷新
    def _auto_tick(self):
        if self.auto_var.get():
            self.do_step(1)
            self.root.after(700, self._auto_tick)

    def refresh(self):
        fy = self.fy
        self.tree.delete(*self.tree.get_children())
        for d in fy.devices.values():
            twins = ",".join(f"{t.cover}:{t.state}" for t in d.twins)
            ttl = str(d.ttl_left) if d.state == ST_CONTROL else "-"
            real = ""
            if d.real:
                real = d.real.split(os.sep)[-1] if os.sep in d.real else d.real
                real += " 待回执" if d.pending_ack else " 已回执"
            self.tree.insert("", "end", iid=d.name, tags=(d.state,),
                             values=(d.name, d.state, ttl,
                                     d.copy_hash or "-", real, twins,
                                     "熔断" if d.breaker else ""))
        self._cover_var.set(fy.c2.cover)
        self._shape_var.set(fy.c2.shape)
        self._dry_var.set(fy.c2.dry_run)
        carrier = fy.carrier_holder or "未拾取"
        if fy.carrier_holder and fy.carrier_infected:
            carrier += "(携副本)"
        kill = " [总闸停播]" if fy.c2.kill_switch else ""
        real = "纯模拟" if not fy.real_root else f"真实宿主={fy.real_root}"
        self.status.config(text=(f"tick={fy.tick}  受控={fy.controlled_count}/{fy.unit.max_devices}"
                                 f"  载体={carrier}{kill}  {real}  状态文件=fuyang/state.json"))
        self.refresh_sel()
        self.refresh_audit()

    def refresh_sel(self):
        d = self._selected()
        self.sel_label.config(text=d.name if d else "(无)")

    def refresh_audit(self):
        lines = self.fy.c2.audit
        if self.view_var.get() == "cover":
            out = []
            for l in lines:
                for k, v in STEALTH_MAP:
                    l = l.replace(k, v)
                out.append(l)
        else:
            out = lines
        self.audit.config(state="normal")
        self.audit.delete("1.0", "end")
        self.audit.insert("1.0", "\n".join(out))
        self.audit.see("end")
        self.audit.config(state="disabled")


def smoke():
    """无头冒烟:建 GUI → 推 tick → 断言状态往返一致 → 真实传播对账 → 退出

    必须自带干净现场:上一轮留下的 state.json 会把别人的状态为带进来
    (曾因此误报「未感染却有旧哈希」)。所以先把旧状态撑到一边,
    跑完再原样放回 —— 冒烟测试不得依赖执行顺序。"""
    backup = None
    if os.path.exists("state.json"):
        with open("state.json", encoding="utf-8") as f:
            backup = f.read()
        os.remove("state.json")
    try:
        _smoke_body()
    finally:
        if backup is not None:
            with open("state.json", "w", encoding="utf-8") as f:
                f.write(backup)
    print("GUI_SMOKE_OK")


def _smoke_body():
    import tempfile
    root = tk.Tk()
    root.withdraw()
    gui = FuyangGUI(root)
    for _ in range(5):
        gui.do_step(1)
    d0 = next(iter(gui.fy.devices.values()))
    gui.fy.authorize(d0.name)                    # 种子已受控,应走 renew 路径不炸
    gui.do_carrier()
    gui.do_takeover()
    back = fuyang.load_state()
    assert back is not None, "state.json 往返失败"
    assert back.tick == gui.fy.tick, "tick 不一致"
    assert back.controlled_count == gui.fy.controlled_count, "受控数不一致"
    for name, d in gui.fy.devices.items():
        dd = back.devices[name]
        assert dd.state == d.state and dd.copy_hash == d.copy_hash, f"{name} 状态不一致"
        if d.state in (ST_DORMANT, ST_CONTROL):
            assert dd.copy_hash, f"{name} 落地却无哈希(不变量⑤)"
        if d.state == ST_CLEAN:
            assert not dd.copy_hash, f"{name} 未感染却有哈希(不变量⑤)"

    # 真实传播:绑到临时宿主目录 → 落地→回执→对账必须一致
    with tempfile.TemporaryDirectory(prefix="fuyang_smoke_") as tmp:
        gui.fy.bind_real(tmp)
        assert all(d.real for d in gui.fy.devices.values()), "绑定后应全部有宿主目录"
        landed = [d for d in gui.fy.devices.values()
                  if d.state in (ST_DORMANT, ST_CONTROL)]
        assert landed, "冒烟场景里应有已落地设备"
        for d in landed:
            assert os.path.exists(os.path.join(d.real, fuyang.UNIT_FILE)), \
                f"{d.name} 声称落地但磁盘无副本"
            assert d.pending_ack, f"{d.name} 刚落地却不是待回执"
        ok, problems, stats = gui.fy.verify_real()
        assert ok, f"落地后对账不一致: {problems}"
        assert stats["landed"] == len(landed), "磁盘副本计数不对"
        assert stats["pending"] == len(landed), "待回执计数不对"
        for d in landed:
            assert gui.fy.real_ack(d.name, "冒烟回执"), f"{d.name} 回执失败"
            assert not d.pending_ack, f"{d.name} 回执后仍标待回执"
            assert os.path.exists(os.path.join(d.real, fuyang.ACK_FILE)), \
                f"{d.name} 回执后磁盘无 ack.json"
        ok2, problems2, stats2 = gui.fy.verify_real()
        assert ok2, f"回执后对账不一致: {problems2}"
        assert stats2["acked"] == len(landed), "已回执计数不对"
        # 人工造一条漂移:删磁盘副本但不动状态 → 对账必须报
        os.remove(os.path.join(landed[0].real, fuyang.UNIT_FILE))
        ok3, problems3, _ = gui.fy.verify_real()
        assert not ok3, "删了磁盘副本而对账仍报一致(对账失灵)"
        assert any(landed[0].name in p for p in problems3), "漂移未指向该设备"
        # 人工修复入口:删掉的副本要能真的修回来,修完对账恢复一致
        repaired = gui.fy.repair_real(landed[0].name)
        assert any("补落副本" in x for x in repaired), f"repair 没补回副本: {repaired}"
        assert os.path.exists(os.path.join(landed[0].real, fuyang.UNIT_FILE)), \
            "repair 声称补落但磁盘上没文件"
        ok4, problems4, _ = gui.fy.verify_real()
        assert ok4, f"repair 后对账仍不一致: {problems4}"
        assert gui.fy.devices[landed[0].name].copy_hash, "repair 后哈希记账仍为空(不变量⑤)"
    root.destroy()


if __name__ == "__main__":
    if "--smoke" in sys.argv:
        smoke()
    else:
        r = tk.Tk()
        FuyangGUI(r)
        r.mainloop()