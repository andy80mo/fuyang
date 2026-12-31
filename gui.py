# -*- coding: utf-8 -*-
"""
福羊 桌面 GUI 控制端 v0.1
==========================
第二条外化控制端:完全独立于 Jcode 会话存在。
与 `fuyang.py ctl` 读写同一个 state.json —— 两条控制端可互相接管
(任一条拉闸/授权/演化,另一条下次读取即见)。

用法:
  python gui.py           # 打开 GUI
  python gui.py --smoke   # 无头冒烟:演化若干 tick + 状态往返校验,不进主循环

已知简化:两个控制端同时写 state.json 时后写者胜(last-write-wins),
原子替换保证不会读半个文件;单人操作场景下无冲突。
"""
import contextlib
import io
import random
import sys
import tkinter as tk
from tkinter import ttk, messagebox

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
        ttk.Button(top, text="演化+1", command=lambda: self.do_step(1)).pack(side="left", padx=2)
        ttk.Button(top, text="演化+10", command=lambda: self.do_step(10)).pack(side="left", padx=2)
        ttk.Checkbutton(top, text="自动演化", variable=self.auto_var,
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
        cols = ("state", "ttl", "hash", "twins", "breaker")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=10)
        heads = ("设备", "状态", "TTL", "副本hash", "孪生", "熔断")
        widths = (60, 110, 50, 90, 200, 50)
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
            self.tree.insert("", "end", iid=d.name, tags=(d.state,),
                             values=(d.name, d.state, ttl,
                                     d.copy_hash or "-", twins,
                                     "熔断" if d.breaker else ""))
        self._cover_var.set(fy.c2.cover)
        self._shape_var.set(fy.c2.shape)
        self._dry_var.set(fy.c2.dry_run)
        carrier = fy.carrier_holder or "未拾取"
        if fy.carrier_holder and fy.carrier_infected:
            carrier += "(携副本)"
        kill = " [总闸停播]" if fy.c2.kill_switch else ""
        self.status.config(text=(f"tick={fy.tick}  受控={fy.controlled_count}/{fy.unit.max_devices}"
                                 f"  载体={carrier}{kill}  状态文件=fuyang/state.json"))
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
    """无头冒烟:建 GUI → 演化 → 断言状态往返一致 → 退出"""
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
    root.destroy()
    print("GUI_SMOKE_OK")


if __name__ == "__main__":
    if "--smoke" in sys.argv:
        smoke()
    else:
        r = tk.Tk()
        FuyangGUI(r)
        r.mainloop()