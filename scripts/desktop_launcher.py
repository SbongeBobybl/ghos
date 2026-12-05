"""GHOS desktop launcher: own local service, readiness-gated browser and clean exit."""
from __future__ import annotations
import argparse
import json
import logging
import os
from pathlib import Path
import socket
import sys
import threading
import time
import traceback
import uuid

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.attribution import DEVELOPMENT_NOTICE, PLATFORM_NAME, RELEASE_VERSION
from backend.runtime_paths import runtime_data_dir
from scripts.browser_launcher import last_browser_error, open_browser, wait_until_ready

def make_local_server(application, port=None):
    from werkzeug.serving import make_server
    if port is not None:
        return make_server("127.0.0.1", port, application, threaded=True)
    # Stable origin normally preserves browser state; an occupied port is never killed.
    for candidate in range(8000, 8013):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", candidate))
            except OSError:
                continue
        try:
            return make_server("127.0.0.1", candidate, application, threaded=True)
        except SystemExit:
            continue  # A different process may have won the bind race.
    return make_server("127.0.0.1", 0, application, threaded=True)

class DesktopService:
    def __init__(self, *, browser=True, port=None):
        self.browser = browser
        self.port = port
        self.instance = uuid.uuid4().hex
        self.url = None
        self.error = None
        self.browser_requested = None
        self.browser_error = None
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self.stop_requested = threading.Event()
        self.worker = threading.Thread(target=self._run, name="ghos-local-service", daemon=True)

    def start(self):
        self.worker.start()

    def _save_status(self, state):
        (runtime_data_dir()/"desktop-status.json").write_text(json.dumps({
            "state":state, "pid":os.getpid(), "url":self.url, "instance":self.instance,
            "browser_requested":self.browser_requested, "error":self.error,
            "browser_error":self.browser_error,
            "attribution":DEVELOPMENT_NOTICE, "release":RELEASE_VERSION,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    def _run(self):
        server = None
        try:
            from app import app
            app.config["LAUNCH_INSTANCE_ID"] = self.instance
            server = make_local_server(app, self.port)
            self.port = server.server_port
            self.url = f"http://127.0.0.1:{self.port}/#/overview"
            (runtime_data_dir()/"current_port.txt").write_text(str(self.port), encoding="ascii")
            serving = threading.Thread(target=server.serve_forever, name="ghos-http", daemon=True)
            serving.start()
            if not wait_until_ready(self.port, instance=self.instance, cancelled=self.stop_requested):
                if not self.stop_requested.is_set():
                    raise RuntimeError("本地服务未能就绪 请查看启动日志")
                return
            if self.browser and not self.stop_requested.is_set():
                self.browser_requested = open_browser(self.url)
                self.browser_error = last_browser_error()
            self.ready.set()
            self._save_status("ready")
            self.stop_requested.wait()
        except BaseException:
            self.error = traceback.format_exc()
            logging.exception("GHOS startup failed")
            self._save_status("failed")
        finally:
            if server is not None:
                server.shutdown()
                server.server_close()
            try:
                from backend.native_engine import native_engine
                native_engine.close()
            finally:
                if self.error is None:
                    self._save_status("stopped")
                self.stopped.set()

    def stop(self):
        self.stop_requested.set()

def build_window(service, *, no_browser=False):
    import tkinter as tk
    from tkinter import messagebox, ttk
    colors = {"canvas":"#f7f9f8", "surface":"#ffffff", "ink":"#252a30",
              "muted":"#52696c", "accent":"#197a70", "hover":"#14665e"}
    window = tk.Tk()
    window.title("GHOS")
    window.geometry("520x284")
    window.minsize(520,284)
    window.configure(bg=colors["canvas"])
    window.option_add("*Font", ("Microsoft YaHei UI", 11))
    frame = tk.Frame(window,bg=colors["canvas"],padx=28,pady=24)
    frame.pack(fill="both",expand=True)
    tk.Label(frame,text="GHOS",font=("Microsoft YaHei UI",22,"bold"),
             bg=colors["canvas"],fg=colors["ink"]).pack(anchor="w")
    status = tk.StringVar(value="正在启动平台")
    address = tk.StringVar(value="服务就绪后将自动打开浏览器" if not no_browser else "正在准备本地服务")
    tk.Label(frame,textvariable=status,bg=colors["canvas"],fg=colors["ink"],
             font=("Microsoft YaHei UI",13),pady=12).pack(anchor="w")
    tk.Label(frame,textvariable=address,bg=colors["canvas"],fg=colors["muted"],
             wraplength=450,justify="left").pack(anchor="w")
    url_text = tk.StringVar()
    url_field = tk.Entry(frame,textvariable=url_text,state="readonly",relief="flat",
        readonlybackground=colors["canvas"],fg=colors["muted"],exportselection=False)
    progress = ttk.Progressbar(frame,mode="indeterminate",length=448)
    progress.pack(fill="x",pady=(16,18))
    progress.start(16)
    buttons = tk.Frame(frame,bg=colors["canvas"])
    buttons.pack(fill="x")
    def open_page():
        if service.url and not open_browser(service.url):
            messagebox.showinfo("打开平台", (last_browser_error() or "浏览器未能打开")+
                "\n可点击复制地址后在已有浏览器中访问\n"+service.url, parent=window)
    open_button = tk.Button(buttons,text="打开平台",command=open_page,state="disabled",
        bg=colors["accent"],fg="white",activebackground=colors["hover"],activeforeground="white",
        relief="flat",padx=20,pady=9,takefocus=True)
    open_button.pack(side="left")
    def copy_address():
        if service.url:
            try:
                window.clipboard_clear()
                window.clipboard_append(service.url)
            except tk.TclError:
                address.set("剪贴板不可用 请选中下方地址手动复制")
                url_field.focus_set()
                url_field.selection_range(0, "end")
            else:
                address.set("地址已复制 可粘贴到现有浏览器")
    copy_button = tk.Button(buttons,text="复制地址",command=copy_address,state="disabled",
        bg=colors["surface"],fg=colors["ink"],relief="flat",padx=12,pady=9,takefocus=True)
    copy_button.pack(side="left",padx=(10,0))
    def quit_page():
        if not messagebox.askyesno("退出平台","退出将停止本窗口启动的平台\n是否继续",parent=window):
            return
        service.stop()
        open_button.configure(state="disabled")
        status.set("正在退出")
    tk.Button(buttons,text="退出",command=quit_page,bg=colors["surface"],fg=colors["ink"],
              relief="flat",padx=20,pady=9,takefocus=True).pack(side="left",padx=12)
    tk.Button(buttons,text="关于",command=lambda:messagebox.showinfo("关于 GHOS",
        DEVELOPMENT_NOTICE+"\n"+RELEASE_VERSION,parent=window),bg=colors["canvas"],
        fg=colors["muted"],relief="flat",padx=12,pady=9,takefocus=True).pack(side="right")
    window.protocol("WM_DELETE_WINDOW",quit_page)
    was_ready = False
    def poll():
        nonlocal was_ready
        if service.stopped.is_set():
            progress.stop()
            if service.error:
                status.set("启动失败")
                address.set("详情见本地数据目录中的 desktop.log")
                messagebox.showerror("启动失败", "平台未能启动\n日志位置\n"+str(runtime_data_dir()/"desktop.log"),parent=window)
                window.destroy()
            else:
                window.destroy()
            return
        if service.ready.is_set() and not was_ready:
            was_ready = True
            progress.stop();progress.pack_forget()
            status.set("平台服务已启动")
            address.set("可在浏览器中使用平台" if service.browser_requested is not False else
                        "当前权限下未自动开页 请复制地址在现有浏览器中访问")
            url_text.set(service.url)
            url_field.pack(fill="x", before=buttons, pady=(8,16))
            open_button.configure(state="normal")
            copy_button.configure(state="normal")
        window.after(150,poll)
    window.after(150,poll)
    return window

def self_test(report):
    from backend.native_engine import native_engine
    import numpy as np
    import torch
    import pyomo.environ as pyo
    import highspy
    values=torch.tensor([1.,2.]).numpy().tolist()
    model=pyo.ConcreteModel();model.x=pyo.Var(bounds=(1,None));model.obj=pyo.Objective(expr=model.x)
    solved=pyo.SolverFactory("appsi_highs").solve(model)
    health=native_engine.health()
    result={"ok":values==[1.,2.] and pyo.value(model.x)==1 and health.get("ok") is True,
        "torch":torch.__version__, "numpy":np.__version__, "milp_x":pyo.value(model.x),
        "native":health,"attribution":DEVELOPMENT_NOTICE, "frozen":bool(getattr(sys,"frozen",False))}
    Path(report).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    native_engine.close()
    return 0 if result["ok"] else 1

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--data-dir")
    parser.add_argument("--no-browser",action="store_true")
    parser.add_argument("--headless",action="store_true")
    parser.add_argument("--port",type=int)
    parser.add_argument("--quit-after",type=float)
    parser.add_argument("--self-test-report")
    args=parser.parse_args()
    if args.data_dir:
        os.environ["HGP_DATA_DIR"]=str(Path(args.data_dir).resolve())
    # Do not allow local test/source environment overrides to leak into a portable bundle.
    if getattr(sys,"frozen",False):
        os.environ.pop("HYDROGEN_GRID_CPP_ENGINE",None)
        os.environ.pop("HGP_LSTM_CACHE",None)
    data=runtime_data_dir()
    data.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(filename=str(data/"desktop.log"),encoding="utf-8",level=logging.INFO)
    if sys.stdout is None:sys.stdout=open(data/"desktop.log","a",encoding="utf-8",buffering=1)
    if sys.stderr is None:sys.stderr=sys.stdout
    if args.self_test_report:
        return self_test(args.self_test_report)
    service=DesktopService(browser=not args.no_browser,port=args.port)
    if args.quit_after is not None:
        timer=threading.Timer(args.quit_after,service.stop);timer.daemon=True;timer.start()
    if args.headless:
        service.start()
        try:
            while not service.stopped.wait(.2):
                pass
        except KeyboardInterrupt:
            service.stop();service.stopped.wait(5)
    else:
        window=build_window(service,no_browser=args.no_browser)
        service.start()
        try:
            window.mainloop()
        finally:
            service.stop();service.stopped.wait(5)
    return 1 if service.error else 0

if __name__=="__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
