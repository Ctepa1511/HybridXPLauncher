# -*- coding: utf-8 -*-
"""
HybridXPLauncher - лёгкий лаунчер Minecraft для Windows XP / Vista / 7 / 8 / 10 / 11.
Python 3.4+ (tkinter). Без сторонних зависимостей. Портативный: всё в папке data\.
"""
import os
import sys
import threading
import queue
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import core

THEMES = {
    "Windows XP (Luna)": dict(bg="#ECE9D8", fg="#000000", head="#245EDC", head_fg="#FFFFFF",
                              btn="#F1EFE2", play="#3C9A1E", play_fg="#FFFFFF", entry="#FFFFFF",
                              log_bg="#FFFFFF", log_fg="#000000", bar="#3C9A1E"),
    "Windows 7 (Aero)": dict(bg="#DDE7F3", fg="#1A1A1A", head="#4A7EBB", head_fg="#FFFFFF",
                             btn="#E9EFF8", play="#3A8DDE", play_fg="#FFFFFF", entry="#FFFFFF",
                             log_bg="#F8FBFF", log_fg="#102030", bar="#3A8DDE"),
    "Классика (98)": dict(bg="#D4D0C8", fg="#000000", head="#0A246A", head_fg="#FFFFFF",
                          btn="#D4D0C8", play="#808080", play_fg="#FFFFFF", entry="#FFFFFF",
                          log_bg="#FFFFFF", log_fg="#000000", bar="#0A246A"),
    "Тёмная": dict(bg="#2B2B2B", fg="#E0E0E0", head="#1F1F1F", head_fg="#7CD67C",
                   btn="#3C3C3C", play="#2E7D32", play_fg="#FFFFFF", entry="#3C3F41",
                   log_bg="#1E1E1E", log_fg="#C8C8C8", bar="#2E7D32"),
}
FONT = "Tahoma" if core.IS_WIN else "TkDefaultFont"


class App(object):
    def __init__(self, root):
        self.root = root
        self.paths = core.Paths()
        self.paths.ensure()
        self.s = core.load_settings(self.paths)
        self.q = queue.Queue()
        self.busy = False
        self.manifest = None
        self.proc = None

        root.title("HybridXPLauncher - Minecraft")
        self._set_icon()
        root.minsize(560, 520)
        self.style = ttk.Style()
        try:
            self.style.theme_use("clam")  # единственная тема, где работают свои цвета
        except tk.TclError:
            pass

        self._build()
        self.apply_theme(self.s["theme"])
        self.refresh_versions()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.poll)
        threading.Thread(target=self._load_manifest, daemon=True).start()

    def _set_icon(self):
        try:
            self.root.iconbitmap(os.path.join(core.base_dir(), "assets", "icon.ico"))
        except Exception:
            pass  # на не-Windows .ico не поддерживается - не страшно

    # ---------------------------------------------------------------- UI
    def _build(self):
        r = self.root
        self.logo = None
        try:
            self.logo = tk.PhotoImage(file=os.path.join(core.base_dir(), "assets", "logo32.png"))
        except Exception:
            pass
        self.banner = tk.Label(r, text=" HybridXPLauncher", anchor="w", image=self.logo,
                               compound="left", font=(FONT, 16, "bold"), pady=6, padx=6)
        self.banner.pack(fill="x")
        self.body = ttk.Frame(r, padding=10)
        self.body.pack(fill="both", expand=True)
        b = self.body
        b.columnconfigure(1, weight=1)

        # аккаунт
        self.mode = tk.StringVar(value=self.s["mode"])
        acc = ttk.LabelFrame(b, text=" Аккаунт ", padding=8)
        acc.grid(row=0, column=0, columnspan=3, sticky="ew")
        acc.columnconfigure(1, weight=1)
        ttk.Radiobutton(acc, text="Без входа", variable=self.mode, value="offline",
                        command=self.on_mode).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(acc, text="Ely.by", variable=self.mode, value="ely",
                        command=self.on_mode).grid(row=0, column=1, sticky="w")
        ttk.Label(acc, text="Ник / логин:").grid(row=1, column=0, sticky="w", pady=3)
        self.user = tk.StringVar(value=self.s["username"])
        ttk.Entry(acc, textvariable=self.user).grid(row=1, column=1, sticky="ew", padx=5)
        self.pw_label = ttk.Label(acc, text="Пароль (или пароль:код2FA):")
        self.pw = tk.StringVar()
        self.pw_entry = ttk.Entry(acc, textvariable=self.pw, show="*")
        self.login_btn = ttk.Button(acc, text="Войти", command=self.do_login)
        self.pw_label.grid(row=2, column=0, sticky="w")
        self.pw_entry.grid(row=2, column=1, sticky="ew", padx=5)
        self.login_btn.grid(row=2, column=2)
        self.acc_status = ttk.Label(acc, text="")
        self.acc_status.grid(row=3, column=0, columnspan=3, sticky="w")

        # версия
        ver = ttk.LabelFrame(b, text=" Версия ", padding=8)
        ver.grid(row=1, column=0, columnspan=3, sticky="ew", pady=6)
        ver.columnconfigure(0, weight=1)
        self.version = tk.StringVar(value=self.s["last_version"])
        self.combo = ttk.Combobox(ver, textvariable=self.version, state="readonly")
        self.combo.grid(row=0, column=0, sticky="ew")
        self.snap = tk.BooleanVar(value=self.s["show_snapshots"])
        ttk.Checkbutton(ver, text="Снапшоты и старые бета-версии", variable=self.snap,
                        command=self.refresh_versions).grid(row=1, column=0, sticky="w", pady=3)

        # настройки
        st = ttk.LabelFrame(b, text=" Настройки ", padding=8)
        st.grid(row=2, column=0, columnspan=3, sticky="ew")
        st.columnconfigure(1, weight=1)
        ttk.Label(st, text="Память (МБ):").grid(row=0, column=0, sticky="w")
        self.ram = tk.IntVar(value=int(self.s["ram"]))
        tk.Spinbox(st, from_=256, to=16384, increment=256, textvariable=self.ram,
                   width=8).grid(row=0, column=1, sticky="w", padx=5)
        ttk.Label(st, text="Java:").grid(row=1, column=0, sticky="w", pady=3)
        self.java = tk.StringVar(value=self.s["java"])
        ttk.Entry(st, textvariable=self.java).grid(row=1, column=1, sticky="ew", padx=5)
        ttk.Button(st, text="Обзор", command=self.pick_java, width=7).grid(row=1, column=2)
        ttk.Label(st, text="(пусто = подобрать автоматически)").grid(row=2, column=1, sticky="w")
        ttk.Label(st, text="Доп. аргументы JVM:").grid(row=3, column=0, sticky="w", pady=3)
        self.jvm = tk.StringVar(value=self.s["jvm_args"])
        ttk.Entry(st, textvariable=self.jvm).grid(row=3, column=1, columnspan=2, sticky="ew", padx=5)
        ttk.Label(st, text="Тема:").grid(row=4, column=0, sticky="w")
        self.theme = tk.StringVar(value=self.s["theme"])
        tc = ttk.Combobox(st, textvariable=self.theme, values=list(THEMES.keys()),
                          state="readonly")
        tc.grid(row=4, column=1, sticky="ew", padx=5)
        tc.bind("<<ComboboxSelected>>", lambda e: self.apply_theme(self.theme.get()))
        ttk.Button(st, text="Java?", command=self.show_javas, width=7).grid(row=4, column=2)

        # запуск
        self.play = ttk.Button(b, text="ИГРАТЬ", style="Play.TButton", command=self.on_play)
        self.play.grid(row=3, column=0, columnspan=3, sticky="ew", pady=8, ipady=6)
        self.status = ttk.Label(b, text="Готово")
        self.status.grid(row=4, column=0, columnspan=3, sticky="w")
        self.bar = ttk.Progressbar(b, mode="determinate", maximum=100)
        self.bar.grid(row=5, column=0, columnspan=3, sticky="ew", pady=3)
        self.log = tk.Text(b, height=8, wrap="word", state="disabled", relief="sunken", bd=2)
        self.log.grid(row=6, column=0, columnspan=3, sticky="nsew")
        b.rowconfigure(6, weight=1)
        self.on_mode()

    def apply_theme(self, name):
        t = THEMES.get(name) or THEMES["Windows XP (Luna)"]
        s = self.style
        self.root.configure(bg=t["bg"])
        self.root.option_add("*TCombobox*Listbox.background", t["entry"])
        self.root.option_add("*TCombobox*Listbox.foreground", t["fg"])
        s.configure(".", background=t["bg"], foreground=t["fg"], font=(FONT, 9))
        for w in ("TFrame", "TLabel", "TCheckbutton", "TRadiobutton", "TLabelframe"):
            s.configure(w, background=t["bg"], foreground=t["fg"])
        s.configure("TLabelframe.Label", background=t["bg"], foreground=t["fg"])
        s.configure("TButton", background=t["btn"], foreground=t["fg"], padding=4)
        s.map("TButton", background=[("active", t["entry"])])
        s.configure("Play.TButton", background=t["play"], foreground=t["play_fg"],
                    font=(FONT, 12, "bold"))
        s.map("Play.TButton", background=[("active", t["bar"]), ("disabled", "#999999")])
        for w in ("TEntry", "TCombobox", "TSpinbox"):
            s.configure(w, fieldbackground=t["entry"], foreground=t["fg"],
                        background=t["btn"])
        s.configure("Horizontal.TProgressbar", background=t["bar"], troughcolor=t["entry"])
        self.banner.configure(bg=t["head"], fg=t["head_fg"])
        self.log.configure(bg=t["log_bg"], fg=t["log_fg"])
        self.theme.set(name)

    # ------------------------------------------------------------ events
    def on_mode(self):
        ely = self.mode.get() == "ely"
        for w in (self.pw_label, self.pw_entry, self.login_btn):
            if ely:
                w.grid()
            else:
                w.grid_remove()
        acc = self.s.get("ely")
        if ely and acc:
            self.user.set(acc["username"])
            self.acc_status.configure(text="Вход выполнен: " + acc["username"])
        elif ely:
            self.acc_status.configure(text="Введите логин и пароль Ely.by и нажмите «Войти»")
        else:
            self.acc_status.configure(text="")

    def pick_java(self):
        p = filedialog.askopenfilename(title="Выберите java.exe",
                                       filetypes=[("java", "java.exe"), ("Все", "*.*")])
        if p:
            self.java.set(p)

    def show_javas(self):
        def work():
            js = core.list_javas(self.paths)
            txt = "\n".join(repr(j) for j in js) or "Java не найдена"
            self.q.put(("msgbox", "Найденные Java", txt))
        threading.Thread(target=work, daemon=True).start()

    def _load_manifest(self):
        try:
            self.manifest = core.fetch_manifest(self.paths)
            self.q.put(("versions",))
        except Exception as e:
            self.q.put(("log", "Список версий недоступен (%s). Показаны только установленные." % e))

    def refresh_versions(self):
        items = []
        if self.manifest:
            for v in self.manifest["versions"]:
                if v["type"] == "release" or self.snap.get():
                    items.append(v["id"])
        for v in core.list_installed(self.paths):
            if v not in items:
                items.append(v)
        self.combo["values"] = items
        if items and self.version.get() not in items:
            self.version.set(items[0])

    def do_login(self):
        user, pw = self.user.get().strip(), self.pw.get()
        if not user or not pw:
            messagebox.showwarning("Ely.by", "Введите логин и пароль")
            return
        self.login_btn.state(["disabled"])
        old = (self.s.get("ely") or {}).get("clientToken")

        def work():
            try:
                acc = core.ely_login(self.paths, user, pw, old)
                self.q.put(("logged", acc))
            except Exception as e:
                self.q.put(("loginfail", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def collect(self):
        self.s.update(mode=self.mode.get(), username=self.user.get().strip() or "Player",
                      ram=int(self.ram.get()), java=self.java.get().strip(),
                      jvm_args=self.jvm.get(), theme=self.theme.get(),
                      show_snapshots=self.snap.get(), last_version=self.version.get())
        if self.mode.get() == "offline":
            self.s["username"] = self.user.get().strip() or "Player"
        core.save_settings(self.paths, self.s)

    def on_play(self):
        if self.busy:
            return
        vid = self.version.get()
        if not vid:
            messagebox.showwarning("Версия", "Выберите версию игры")
            return
        try:
            self.collect()
        except Exception as e:
            messagebox.showerror("Настройки", str(e))
            return
        self.busy = True
        self.play.state(["disabled"])
        self.bar["value"] = 0

        def report(kind, *a):
            self.q.put((kind,) + a)

        def work():
            try:
                st = dict(self.s)
                proc = core.launch(self.paths, st, vid, report)
                self.proc = proc
                self.q.put(("saveely", st.get("ely")))
                self.q.put(("status", "Игра запущена"))
                for line in iter(proc.stdout.readline, b""):
                    self.q.put(("log", line.decode("utf-8", "replace").rstrip()))
                code = proc.wait()
                self.q.put(("log", "Игра закрыта, код выхода: %d" % code))
                self.q.put(("status", "Готово"))
            except Exception as e:
                self.q.put(("log", "ОШИБКА: %s" % e))
                self.q.put(("status", "Ошибка"))
            self.q.put(("idle",))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------- queue poll
    def append_log(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def poll(self):
        try:
            while True:
                m = self.q.get_nowait()
                k = m[0]
                if k == "status":
                    self.status.configure(text=m[1])
                elif k == "progress":
                    self.bar["value"] = 100.0 * m[1] / max(1, m[2])
                elif k == "log":
                    self.append_log(m[1])
                elif k == "versions":
                    self.refresh_versions()
                elif k == "idle":
                    self.busy = False
                    self.play.state(["!disabled"])
                elif k == "logged":
                    self.s["ely"] = m[1]
                    self.pw.set("")
                    self.login_btn.state(["!disabled"])
                    self.on_mode()
                    core.save_settings(self.paths, self.s)
                elif k == "loginfail":
                    self.login_btn.state(["!disabled"])
                    messagebox.showerror("Ely.by", m[1])
                elif k == "msgbox":
                    messagebox.showinfo(m[1], m[2])
                elif k == "saveely":
                    if m[1]:
                        self.s["ely"] = m[1]
                        core.save_settings(self.paths, self.s)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def on_close(self):
        try:
            self.collect()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
