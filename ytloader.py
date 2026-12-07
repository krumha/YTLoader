"""YT Загрузчик — скачивание видео с YouTube (оболочка над yt-dlp).

Рядом с exe лежит папка bin с yt-dlp.exe, ffmpeg.exe и deno.exe.
"""
import json
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP_NAME = "YT Загрузчик"
APP_VERSION = "1.0"

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
BIN_DIR = os.path.join(APP_DIR, "bin")
YTDLP = os.path.join(BIN_DIR, "yt-dlp.exe")
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "YTLoader")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
URL_RE = re.compile(r"https?://[^\s\"'<>]+")

QUALITIES = {
    "Лучшее качество (до 4K)": ["-f", "bv*+ba/b", "-S", "res,vcodec:vp9,ext:mp4:m4a", "--merge-output-format", "mp4"],
    "1080p": ["-f", "bv*+ba/b", "-S", "res:1080,vcodec:h264,ext:mp4:m4a", "--merge-output-format", "mp4"],
    "720p": ["-f", "bv*+ba/b", "-S", "res:720,vcodec:h264,ext:mp4:m4a", "--merge-output-format", "mp4"],
    "480p": ["-f", "bv*+ba/b", "-S", "res:480,vcodec:h264,ext:mp4:m4a", "--merge-output-format", "mp4"],
    "Только звук (MP3)": ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"],
}
DEFAULT_QUALITY = "1080p"

PROGRESS_TEMPLATE = (
    "download:[P]%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
    "%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s|%(info.format_id)s"
)

# Состояния задания
WAITING, ACTIVE, DONE, ERROR, CANCELLED = "waiting", "active", "done", "error", "cancelled"


def tool_env():
    env = os.environ.copy()
    env["PATH"] = BIN_DIR + os.pathsep + env.get("PATH", "")
    env["PYTHONUTF8"] = "1"
    return env


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def fmt_size(b):
    if b is None:
        return "?"
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if b < 1024 or unit == "ГБ":
            return f"{b:.0f} {unit}" if unit == "Б" else f"{b:.1f} {unit}"
        b /= 1024


def fmt_eta(s):
    if s is None:
        return "—"
    s = int(s)
    h, m, sec = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def load_config():
    cfg = {
        "folder": os.path.join(os.path.expanduser("~"), "Downloads", "YouTube"),
        "quality": DEFAULT_QUALITY,
        "parallel": 2,
        "proxy": "",
    }
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def kill_tree(proc):
    if proc and proc.poll() is None:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       creationflags=NO_WINDOW, capture_output=True)


class Item:
    _next = 0

    def __init__(self, url, title=None):
        Item._next += 1
        self.id = Item._next
        self.url = url
        self.title = title or url
        self.state = WAITING
        self.proc = None
        self.cancel_requested = False
        self.filepath = None
        self.widgets = None


class ScrollFrame(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        self.canvas = tk.Canvas(self, highlightthickness=0, bg="#f4f5f7")
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg="#f4f5f7")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width))
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vbar.pack(side="right", fill="y")
        self.bind_all("<MouseWheel>", self._wheel)

    def _wheel(self, e):
        if self.inner.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-e.delta / 120), "units")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION}")
        k = self.winfo_fpixels("1i") / 96
        self.geometry(f"{int(960 * k)}x{int(660 * k)}")
        self.minsize(int(760 * k), int(460 * k))
        ico = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "app.ico")
        if os.path.exists(ico):
            try:
                self.iconbitmap(ico)
            except tk.TclError:
                pass

        self.cfg = load_config()
        self.items = []
        self.events = queue.Queue()
        self.tools_ready = threading.Event()

        self._build_ui()
        self.bind_all("<Control-v>", lambda e: self.paste_links() if not isinstance(e.widget, (tk.Text, tk.Entry, ttk.Entry)) else None)
        self.bind_all("<Control-V>", lambda e: self.paste_links() if not isinstance(e.widget, (tk.Text, tk.Entry, ttk.Entry)) else None)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll)
        if len(sys.argv) > 1:
            self.add_links(" ".join(sys.argv[1:]))

        if not os.path.exists(YTDLP):
            messagebox.showerror(APP_NAME, f"Не найден {YTDLP}.\nРаспакуйте архив программы целиком.")
            self.tools_ready.set()
        else:
            threading.Thread(target=self.update_ytdlp, args=(False,), daemon=True).start()

    # ---------- интерфейс ----------

    def _build_ui(self):
        style = ttk.Style(self)
        style.configure("Big.TButton", font=("Segoe UI", 11, "bold"), padding=(14, 8))
        style.configure("Title.TLabel", font=("Segoe UI", 10, "bold"), background="white")
        style.configure("Card.TLabel", background="white", foreground="#555")
        style.configure("Card.TFrame", background="white")

        top = ttk.Frame(self, padding=(10, 10, 10, 4))
        top.pack(fill="x")
        ttk.Button(top, text="📋  Вставить ссылку", style="Big.TButton",
                   command=self.paste_links).pack(side="left")
        ttk.Button(top, text="📃  Список ссылок…", style="Big.TButton",
                   command=self.open_list_dialog).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="Обновить yt-dlp", command=lambda: threading.Thread(
            target=self.update_ytdlp, args=(True,), daemon=True).start()).pack(side="right")

        opts = ttk.Frame(self, padding=(10, 4))
        opts.pack(fill="x")
        ttk.Label(opts, text="Папка:").pack(side="left")
        self.folder_var = tk.StringVar(value=self.cfg["folder"])
        ttk.Entry(opts, textvariable=self.folder_var, state="readonly").pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(opts, text="Выбрать…", command=self.choose_folder).pack(side="left")
        ttk.Button(opts, text="Открыть", command=lambda: self.open_path(self.cfg["folder"])).pack(side="left", padx=(4, 0))

        opts2 = ttk.Frame(self, padding=(10, 4))
        opts2.pack(fill="x")
        ttk.Label(opts2, text="Качество:").pack(side="left")
        self.quality_var = tk.StringVar(value=self.cfg["quality"] if self.cfg["quality"] in QUALITIES else DEFAULT_QUALITY)
        q = ttk.Combobox(opts2, textvariable=self.quality_var, values=list(QUALITIES), state="readonly", width=22)
        q.pack(side="left", padx=4)
        q.bind("<<ComboboxSelected>>", lambda e: self._save_opts())

        ttk.Label(opts2, text="Одновременно:").pack(side="left", padx=(12, 0))
        self.parallel_var = tk.IntVar(value=int(self.cfg.get("parallel", 2)))
        ttk.Spinbox(opts2, from_=1, to=5, width=3, textvariable=self.parallel_var, state="readonly",
                    command=self._save_opts).pack(side="left", padx=4)
        ttk.Label(opts2, text="Прокси:").pack(side="left", padx=(12, 0))
        self.proxy_var = tk.StringVar(value=self.cfg.get("proxy", ""))
        e = ttk.Entry(opts2, textvariable=self.proxy_var)
        e.pack(side="left", fill="x", expand=True, padx=4)
        e.bind("<FocusOut>", lambda ev: self._save_opts())
        ttk.Label(opts2, text="(пусто, если не нужен; пример: socks5://127.0.0.1:1080)",
                  foreground="#888").pack(side="left")

        ttk.Label(self, text="Загрузки", font=("Segoe UI", 12, "bold"), padding=(12, 8, 0, 2)).pack(anchor="w")
        self.list = ScrollFrame(self)
        self.list.pack(fill="both", expand=True, padx=10)
        self.empty_label = tk.Label(self.list.inner, bg="#f4f5f7", fg="#888", font=("Segoe UI", 11),
                                    text="Скопируйте ссылку на видео и нажмите «Вставить ссылку» (или Ctrl+V)")
        self.empty_label.pack(pady=40)

        bottom = ttk.Frame(self, padding=10)
        bottom.pack(fill="x")
        self.status_var = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left")
        ttk.Button(bottom, text="Очистить завершённые", command=self.clear_finished).pack(side="right")
        ttk.Button(bottom, text="Отменить все", command=self.cancel_all).pack(side="right", padx=6)

    def _save_opts(self):
        self.cfg["quality"] = self.quality_var.get()
        self.cfg["parallel"] = int(self.parallel_var.get())
        self.cfg["proxy"] = self.proxy_var.get().strip()
        save_config(self.cfg)

    def proxy_args(self):
        p = self.cfg.get("proxy", "").strip()
        return ["--proxy", p] if p else []

    def choose_folder(self):
        d = filedialog.askdirectory(initialdir=self.cfg["folder"], title="Куда сохранять видео")
        if d:
            self.cfg["folder"] = os.path.normpath(d)
            self.folder_var.set(self.cfg["folder"])
            save_config(self.cfg)

    def open_path(self, path, select=False):
        try:
            if select and os.path.exists(path):
                subprocess.Popen(["explorer", "/select,", path])
            else:
                os.makedirs(path, exist_ok=True)
                os.startfile(path)
        except OSError as e:
            messagebox.showerror(APP_NAME, str(e))

    def _make_card(self, item):
        self.empty_label.pack_forget()
        card = ttk.Frame(self.list.inner, style="Card.TFrame", padding=(10, 8))
        card.pack(fill="x", pady=(0, 6))
        card.columnconfigure(0, weight=1)
        title = ttk.Label(card, text=item.title, style="Title.TLabel")
        title.grid(row=0, column=0, sticky="w")
        btns = ttk.Frame(card, style="Card.TFrame")
        btns.grid(row=0, column=1, rowspan=3, sticky="e", padx=(10, 0))
        b_open = ttk.Button(btns, text="📂", width=3, command=lambda: self.open_path(item.filepath or self.cfg["folder"], True))
        b_retry = ttk.Button(btns, text="↻", width=3, command=lambda: self.retry(item))
        b_cancel = ttk.Button(btns, text="✕", width=3, command=lambda: self.cancel_or_remove(item))
        b_cancel.pack(side="right")
        bar = ttk.Progressbar(card, maximum=100)
        bar.grid(row=1, column=0, sticky="ew", pady=4)
        info = ttk.Label(card, text="В очереди", style="Card.TLabel")
        info.grid(row=2, column=0, sticky="w")
        item.widgets = dict(card=card, title=title, bar=bar, info=info, open=b_open, retry=b_retry, cancel=b_cancel)

    def _set_buttons(self, item):
        w = item.widgets
        w["open"].pack_forget()
        w["retry"].pack_forget()
        if item.state == DONE:
            w["open"].pack(side="right", padx=(0, 4), before=w["cancel"])
        elif item.state in (ERROR, CANCELLED):
            w["retry"].pack(side="right", padx=(0, 4), before=w["cancel"])

    def update_status(self):
        c = {s: 0 for s in (WAITING, ACTIVE, DONE, ERROR, CANCELLED)}
        for it in self.items:
            c[it.state] += 1
        self.status_var.set(f"Всего: {len(self.items)}   ·   качается: {c[ACTIVE]}   ·   в очереди: {c[WAITING]}"
                            f"   ·   готово: {c[DONE]}   ·   ошибок: {c[ERROR]}")

    # ---------- добавление ссылок ----------

    def paste_links(self):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            text = ""
        if not self.add_links(text):
            messagebox.showinfo(APP_NAME, "В буфере обмена нет ссылки.\nСкопируйте адрес видео и нажмите кнопку ещё раз.")

    def open_list_dialog(self):
        dlg = tk.Toplevel(self)
        dlg.title("Список ссылок")
        dlg.geometry("640x420")
        dlg.transient(self)
        ttk.Label(dlg, text="Вставьте ссылки — по одной в строке (или как угодно, лишний текст игнорируется):",
                  padding=(10, 10, 10, 4)).pack(anchor="w")
        frame = ttk.Frame(dlg, padding=(10, 0))
        frame.pack(fill="both", expand=True)
        txt = tk.Text(frame, wrap="none", font=("Consolas", 10), undo=True)
        sb = ttk.Scrollbar(frame, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        try:
            clip = self.clipboard_get()
            if URL_RE.search(clip):
                txt.insert("1.0", clip)
        except tk.TclError:
            pass
        txt.focus_set()

        def from_file():
            p = filedialog.askopenfilename(parent=dlg, filetypes=[("Текстовые файлы", "*.txt"), ("Все файлы", "*.*")])
            if p:
                with open(p, encoding="utf-8", errors="replace") as f:
                    txt.insert("end", "\n" + f.read())

        def add():
            n = self.add_links(txt.get("1.0", "end"))
            if n:
                dlg.destroy()
            else:
                messagebox.showinfo(APP_NAME, "Ссылок не найдено.", parent=dlg)

        btns = ttk.Frame(dlg, padding=10)
        btns.pack(fill="x")
        ttk.Button(btns, text="Из файла .txt…", command=from_file).pack(side="left")
        ttk.Button(btns, text="Отмена", command=dlg.destroy).pack(side="right")
        ttk.Button(btns, text="Добавить в загрузки", command=add).pack(side="right", padx=6)

    def add_links(self, text):
        urls = []
        for u in URL_RE.findall(text or ""):
            u = u.rstrip(").,;]")
            if u not in urls:
                urls.append(u)
        busy = {it.url for it in self.items if it.state in (WAITING, ACTIVE)}
        added = 0
        for u in urls:
            if u in busy:
                continue
            if "/playlist?" in u:
                self.expand_playlist(u)
            else:
                self._add_item(Item(u))
            added += 1
        self.list.canvas.yview_moveto(1.0)
        return added

    def _add_item(self, item):
        self.items.append(item)
        self._make_card(item)
        self.update_status()

    def expand_playlist(self, url):
        holder = Item(url, "Плейлист: получаю список видео…")
        holder.state = ACTIVE
        self._add_item(holder)
        holder.widgets["bar"].configure(mode="indeterminate")
        holder.widgets["bar"].start(15)

        def work():
            self.tools_ready.wait()
            cmd = [YTDLP, *self.proxy_args(), "--encoding", "utf-8", "--flat-playlist", "--print", "%(url)s|||%(title)s", url]
            try:
                r = subprocess.run(cmd, capture_output=True, env=tool_env(), creationflags=NO_WINDOW)
                out = r.stdout.decode("utf-8", "replace")
                entries = [ln.split("|||", 1) for ln in out.splitlines() if ln.startswith("http")]
                err = r.stderr.decode("utf-8", "replace").strip().splitlines()
                self.events.put(("playlist", holder, entries, err[-1] if err else "Пустой плейлист"))
            except OSError as e:
                self.events.put(("playlist", holder, [], str(e)))

        threading.Thread(target=work, daemon=True).start()

    # ---------- управление ----------

    def cancel_or_remove(self, item):
        if item.state == ACTIVE:
            item.cancel_requested = True
            kill_tree(item.proc)
        elif item.state == WAITING:
            item.state = CANCELLED
            self.render(item, info="Отменено")
        else:
            item.widgets["card"].destroy()
            self.items.remove(item)
            if not self.items:
                self.empty_label.pack(pady=40)
        self.update_status()

    def retry(self, item):
        item.state = WAITING
        item.cancel_requested = False
        self.render(item, pct=0, info="В очереди")

    def cancel_all(self):
        for it in list(self.items):
            if it.state in (WAITING, ACTIVE):
                self.cancel_or_remove(it)

    def clear_finished(self):
        for it in list(self.items):
            if it.state in (DONE, CANCELLED):
                it.widgets["card"].destroy()
                self.items.remove(it)
        if not self.items:
            self.empty_label.pack(pady=40)
        self.update_status()

    def render(self, item, title=None, pct=None, info=None):
        w = item.widgets
        if w is None:
            return
        if title:
            w["title"].configure(text=title)
        if pct is not None:
            w["bar"].configure(value=pct)
        if info is not None:
            w["info"].configure(text=info)
        self._set_buttons(item)
        self.update_status()

    # ---------- очередь и загрузка ----------

    def poll(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind, item = ev[0], ev[1]
                if kind == "upd":
                    data = ev[2]
                    if "state" in data:
                        item.state = data.pop("state")
                    self.render(item, **data)
                elif kind == "playlist":
                    _, holder, entries, err = ev
                    holder.widgets["bar"].stop()
                    if entries:
                        holder.widgets["card"].destroy()
                        self.items.remove(holder)
                        for u, t in ((e + [""])[:2] for e in entries):
                            self._add_item(Item(u, t or None))
                    else:
                        holder.state = ERROR
                        holder.widgets["bar"].configure(mode="determinate", value=0)
                        self.render(holder, title="Плейлист", info="Ошибка: " + err)
                elif kind == "msg":
                    messagebox.showinfo(APP_NAME, ev[2])
        except queue.Empty:
            pass

        if self.tools_ready.is_set():
            active = sum(1 for it in self.items if it.state == ACTIVE)
            limit = int(self.parallel_var.get())
            for it in self.items:
                if active >= limit:
                    break
                if it.state == WAITING:
                    it.state = ACTIVE
                    it.proc = None
                    active += 1
                    self.render(it, pct=0, info="Подключение…")
                    threading.Thread(target=self.download, args=(it, self.cfg["folder"], self.quality_var.get()),
                                     daemon=True).start()
        self.after(150, self.poll)

    def download(self, item, folder, quality):
        post = lambda **kw: self.events.put(("upd", item, kw))
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            post(state=ERROR, info=f"Ошибка: не удаётся создать папку ({e})")
            return
        cmd = [
            YTDLP, *self.proxy_args(), "--encoding", "utf-8", "--newline", "--no-playlist", "--no-mtime",
            "--ffmpeg-location", BIN_DIR, "-P", folder, "-o", "%(title).150B [%(id)s].%(ext)s",
            "--no-simulate", "--progress",
            "--print", "before_dl:[T]%(format_id)s|||%(title)s",
            "--print", "after_move:[F]%(filepath)s",
            "--progress-template", PROGRESS_TEMPLATE,
            *QUALITIES.get(quality, QUALITIES[DEFAULT_QUALITY]),
            "--", item.url,
        ]
        parts, part, last_fmt, last_err, total_done = 1, 0, None, None, 0
        try:
            item.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         env=tool_env(), creationflags=NO_WINDOW)
        except OSError as e:
            post(state=ERROR, info=f"Ошибка запуска yt-dlp: {e}")
            return
        if item.cancel_requested:
            kill_tree(item.proc)

        for raw in item.proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("[T]"):
                fmt, _, title = line[3:].partition("|||")
                parts = fmt.count("+") + 1
                post(title=title, info="Начинаю загрузку…")
            elif line.startswith("[P]"):
                f = line[3:].split("|")
                if len(f) < 6:
                    continue
                done, total, est, speed, eta = (num(x) for x in f[:5])
                total = total or est
                if f[5] != last_fmt:
                    if last_fmt is not None:
                        part += 1
                    last_fmt = f[5]
                pct = done / total * 100 if done is not None and total else 0
                overall = (part * 100 + pct) / parts
                bits = [f"{pct:.1f}%"]
                if speed:
                    bits.append(f"{fmt_size(speed)}/с")
                bits.append(f"осталось {fmt_eta(eta)}")
                bits.append(f"{fmt_size(done)} из {fmt_size(total)}")
                if parts > 1:
                    bits.append(("видео" if part == 0 else "звук") + f" ({part + 1}/{parts})")
                total_done = total or total_done
                if pct >= 100 and part + 1 >= parts:
                    post(pct=100, info="Обработка файла (склейка/конвертация)…")
                else:
                    post(pct=overall, info="   ·   ".join(bits))
            elif line.startswith("[F]"):
                item.filepath = line[3:]
            elif line.startswith("ERROR:"):
                last_err = line[6:].strip()

        code = item.proc.wait()
        if item.cancel_requested:
            post(state=CANCELLED, info="Отменено")
        elif code == 0:
            size = None
            if item.filepath and os.path.exists(item.filepath):
                size = os.path.getsize(item.filepath)
            post(state=DONE, pct=100, info=f"✔ Готово   ·   {fmt_size(size)}   ·   {item.filepath or folder}")
        else:
            err = last_err or f"yt-dlp завершился с кодом {code}"
            if re.search(r"resolve|Connection|timed out|Unable to download (API|webpage)", err):
                err = "нет связи с YouTube. Включите VPN или укажите прокси и нажмите ↻"
            elif "Sign in to confirm" in err:
                err = "YouTube просит подтвердить, что вы не робот. Попробуйте позже или через другой VPN/прокси"
            post(state=ERROR, info="Ошибка: " + err)
        item.proc = None

    def update_ytdlp(self, manual):
        try:
            r = subprocess.run([YTDLP, *self.proxy_args(), "-U"], capture_output=True, env=tool_env(), creationflags=NO_WINDOW, timeout=180)
            out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            out = str(e)
        finally:
            self.tools_ready.set()
        if manual:
            self.events.put(("msg", None, out or "Готово"))

    def on_close(self):
        active = [it for it in self.items if it.state == ACTIVE]
        if active and not messagebox.askyesno(APP_NAME, "Идут загрузки. Прервать их и выйти?"):
            return
        for it in active:
            it.cancel_requested = True
            kill_tree(it.proc)
        self._save_opts()
        self.destroy()


if __name__ == "__main__":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App().mainloop()
