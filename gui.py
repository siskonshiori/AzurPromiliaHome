"""Tkinter front-end for the home-mill automation tool."""

import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import mill
import vision
from window import activate, find_window

CONFIG_NAME = "kibo_mill_config.json"

PRODUCT_KEYS = [(key, name) for key, name, _, _ in vision.PRODUCTS]


def default_config():
    return {
        "products": {key: {"enabled": True, "reserve": 100, "stop": 3000}
                     for key, _ in PRODUCT_KEYS},
        "poll": 15,
    }


class App(tk.Tk):
    def __init__(self, assets_dir, writer_dir):
        super().__init__()
        self.assets_dir = assets_dir
        self.writer_dir = writer_dir
        self.config_path = os.path.join(writer_dir, CONFIG_NAME)
        self.config_data = self._load_config()
        self.bot = None
        self.worker = None
        self.stop_event = threading.Event()
        self.log_queue = queue.Queue()
        self._done_flag = threading.Event()
        self._reserve_vars = {}
        self._stop_vars = {}
        self._enabled_vars = {}

        self.title("KiboMill - 家园磨坊自动化")
        icon_path = os.path.join(os.path.dirname(assets_dir), "icon.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except tk.TclError:
                pass
        self.geometry("660x780")
        self.minsize(620, 700)
        self._build_ui()
        self._refresh_status()
        self.after(200, self._drain_logs)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- config ----------------------------------------------------------
    def _load_config(self):
        config = default_config()
        try:
            with open(self.config_path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
        except (OSError, ValueError):
            return config
        if isinstance(saved.get("poll"), int):
            config["poll"] = saved["poll"]
        legacy_salt = saved.get("salt_stop")
        for key, _ in PRODUCT_KEYS:
            entry = (saved.get("products") or {}).get(key) or {}
            if isinstance(entry.get("enabled"), bool):
                config["products"][key]["enabled"] = entry["enabled"]
            if isinstance(entry.get("reserve"), int):
                config["products"][key]["reserve"] = max(0, entry["reserve"])
            if isinstance(entry.get("stop"), int):
                config["products"][key]["stop"] = max(0, entry["stop"])
            elif key == "salt" and isinstance(legacy_salt, int):
                config["products"][key]["stop"] = max(0, legacy_salt)
        return config

    def _save_config(self):
        self._collect_config()
        try:
            with open(self.config_path, "w", encoding="utf-8") as handle:
                json.dump(self.config_data, handle, ensure_ascii=False, indent=2)
        except OSError as exc:
            self._log("保存配置失败: %s" % exc)

    def _collect_config(self):
        for key, _ in PRODUCT_KEYS:
            try:
                reserve = int(self._reserve_vars[key].get())
            except (ValueError, tk.TclError):
                reserve = 100
            try:
                stop = int(self._stop_vars[key].get())
            except (ValueError, tk.TclError):
                stop = 3000
            self.config_data["products"][key]["reserve"] = max(0, reserve)
            self.config_data["products"][key]["stop"] = max(0, stop)
            self.config_data["products"][key]["enabled"] = bool(self._enabled_vars[key].get())
        try:
            self.config_data["poll"] = max(5, int(self._poll_var.get()))
        except (ValueError, tk.TclError):
            self.config_data["poll"] = 15

    # -- ui --------------------------------------------------------------
    def _build_ui(self):
        top = ttk.Frame(self, padding=(12, 10))
        top.pack(fill="both", expand=True)

        self.status_var = tk.StringVar(value="未运行")
        ttk.Label(top, textvariable=self.status_var, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        ttk.Label(top, text="材料数量 ≥ 预留 + 300 时开产；该品质拥有量 > 上限时改用下一品质",
                  foreground="#666666").pack(anchor="w", pady=(2, 8))

        settings = ttk.LabelFrame(top, text="产物设置", padding=(10, 8))
        settings.pack(fill="x")
        self._settings_frame = settings
        self._interactive = []
        grid_frame = ttk.Frame(settings)
        grid_frame.pack(fill="x")
        ttk.Label(grid_frame, text="启用", width=5).grid(row=0, column=0, sticky="w")
        ttk.Label(grid_frame, text="产物", width=12).grid(row=0, column=1, sticky="w")
        ttk.Label(grid_frame, text="材料预留", width=12).grid(row=0, column=2, sticky="w")
        ttk.Label(grid_frame, text="拥有量上限", width=12).grid(row=0, column=3, sticky="w")

        for row, (key, name) in enumerate(PRODUCT_KEYS, start=1):
            enabled = tk.BooleanVar(value=self.config_data["products"][key]["enabled"])
            reserve = tk.StringVar(value=str(self.config_data["products"][key]["reserve"]))
            stop = tk.StringVar(value=str(self.config_data["products"][key]["stop"]))
            self._enabled_vars[key] = enabled
            self._reserve_vars[key] = reserve
            self._stop_vars[key] = stop
            check = ttk.Checkbutton(grid_frame, variable=enabled)
            check.grid(row=row, column=0, sticky="w", pady=1)
            ttk.Label(grid_frame, text=name).grid(row=row, column=1, sticky="w")
            reserve_spin = ttk.Spinbox(grid_frame, from_=0, to=99999, increment=10, width=10,
                                       textvariable=reserve)
            reserve_spin.grid(row=row, column=2, sticky="w")
            stop_spin = ttk.Spinbox(grid_frame, from_=0, to=999999, increment=100, width=10,
                                    textvariable=stop)
            stop_spin.grid(row=row, column=3, sticky="w")
            self._interactive.extend([check, reserve_spin, stop_spin])

        row = len(PRODUCT_KEYS) + 1
        ttk.Label(grid_frame, text="轮询间隔（秒）").grid(row=row, column=1, sticky="w", pady=(6, 0))
        self._poll_var = tk.StringVar(value=str(self.config_data["poll"]))
        poll_spin = ttk.Spinbox(grid_frame, from_=5, to=300, increment=5, width=10,
                                textvariable=self._poll_var)
        poll_spin.grid(row=row, column=2, sticky="w", pady=(6, 0))
        self._interactive.append(poll_spin)

        buttons = ttk.Frame(top)
        buttons.pack(fill="x", pady=(10, 6))
        self._start_button = ttk.Button(buttons, text="开始运行", command=self._on_start)
        self._start_button.pack(side="left")
        self._stop_button = ttk.Button(buttons, text="停止", command=self._on_stop, state="disabled")
        self._stop_button.pack(side="left", padx=8)

        self.hint_var = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.hint_var, foreground="#8a5a00").pack(anchor="w")

        log_frame = ttk.LabelFrame(top, text="日志", padding=(6, 4))
        log_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.log_text = tk.Text(log_frame, height=10, state="disabled", wrap="word")
        scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    # -- logging ---------------------------------------------------------
    def _log(self, message):
        stamp = time.strftime("%H:%M:%S")
        self.log_queue.put("[%s] %s" % (stamp, message))

    def _drain_logs(self):
        while True:
            try:
                message = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self.log_text.configure(state="normal")
            self.log_text.insert("end", message + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        if self._done_flag.is_set():
            self._done_flag.clear()
            self._set_running(False)
        self.after(200, self._drain_logs)

    def _set_running(self, running):
        state = "disabled" if running else "normal"
        for widget in self._interactive:
            widget.configure(state=state)
        self._start_button.configure(state="disabled" if running else "normal")
        self._stop_button.configure(state="normal" if running else "disabled")
        self.status_var.set("运行中" if running else "未运行")

    def _refresh_status(self):
        hwnd = find_window()
        if not hwnd:
            self.hint_var.set("未检测到游戏窗口，请先启动游戏")
        else:
            self.hint_var.set("已检测到游戏窗口")
        self.after(1500, self._refresh_status)

    # -- actions ---------------------------------------------------------
    def _on_start(self):
        if self.worker and self.worker.is_alive():
            return
        if not find_window():
            messagebox.showerror("启动失败", "未找到游戏窗口，请先启动游戏并进入家园")
            return
        self._collect_config()
        self._save_config()
        hwnd = find_window()
        if hwnd:
            # Window switching must run on the Tk main thread; doing it from the
            # worker thread is blocked by the Windows foreground lock.
            focused = activate(hwnd)
            self._log("已切换到游戏窗口" if focused else "切换到游戏失败，请手动点击游戏窗口")
        self.stop_event = threading.Event()
        self._done_flag.clear()
        self.bot = mill.MillBot(self.config_data, self.assets_dir, self.writer_dir,
                                self._log, self.stop_event, hwnd)
        self.worker = threading.Thread(target=self._run_bot, daemon=True)
        self._set_running(True)
        self._log("启动自动化")
        self.worker.start()

    def _run_bot(self):
        try:
            self.bot.run()
        except Exception as exc:  # noqa: BLE001 - surfaced in the log panel
            self._log("运行异常: %s" % exc)
        finally:
            self._done_flag.set()

    def _on_stop(self):
        self.stop_event.set()
        self._log("正在停止…")

    def _on_close(self):
        self.stop_event.set()
        self._save_config()
        self.destroy()
