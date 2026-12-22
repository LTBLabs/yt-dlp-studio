"""Folder and file picker that matches the app.

Windows and macOS have good native dialogs and keep using them. On Linux, Tk only offers a very
basic one that can't be themed, so this replaces it. Folders are read on a background thread, so a
slow network share never freezes the window.
"""
import base64
import fnmatch
import io
import os
import queue
import re
import shutil
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, ttk
from tkinter import font as tkfont

from . import osutil
from .app import C, F, Image, ImageDraw, human_bytes, label

MAX_ROWS = 5000
NATIVE = osutil.IS_WIN or osutil.IS_MAC


def ask_directory(parent, initial, recent=()):
    """Return the chosen folder, or "" if cancelled."""
    if NATIVE:
        return filedialog.askdirectory(parent=parent, initialdir=initial)
    return FileBrowser(parent, initial, recent=recent).show()


def ask_open_file(parent, title, filetypes, initial=None):
    """Return the chosen file, or "" if cancelled."""
    if NATIVE:
        return filedialog.askopenfilename(parent=parent, title=title, filetypes=filetypes)
    return FileBrowser(parent, initial or str(Path.home()), title=title, filetypes=filetypes).show()


# ------------------------------------------------------------------ places ---
def user_folders():
    """[(name, path)] for Home and the desktop's standard folders."""
    home = Path.home()
    out = [("Home", str(home))]
    try:
        conf = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
        text = conf.read_text(errors="replace")
    except OSError:
        text = ""
    dirs = dict(re.findall(r'^XDG_(\w+)_DIR="(.*)"', text, re.M))
    for key, fallback in (("DOWNLOAD", "Downloads"), ("VIDEOS", "Videos"), ("MUSIC", "Music"),
                          ("DOCUMENTS", "Documents"), ("DESKTOP", "Desktop")):
        p = Path(dirs.get(key, f"$HOME/{fallback}").replace("$HOME", str(home)))
        if p != home and p.is_dir():
            out.append((p.name, str(p)))
    return out


def drives():
    """[(name, path)] for the system disk plus mounted drives and network shares."""
    out = [("Computer", "/")]
    try:
        lines = Path("/proc/self/mounts").read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split(" ")
        if len(parts) < 3:
            continue
        # spaces and other special characters are written as octal escapes
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[1])
        if parts[2] != "autofs" and re.match(r"/(mnt|media|run/media)/.", path) and path not in [p for _n, p in out]:
            out.append((os.path.basename(path), path))
    return out


def read_folder(path):
    """[(name, is_dir, size, mtime)]. Raises OSError if the folder can't be read."""
    rows = []
    with os.scandir(path) as it:
        for e in it:
            try:
                is_dir = e.is_dir()
                st = e.stat()
                rows.append((e.name, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
            except OSError:  # broken link, or no permission to look
                rows.append((e.name, False, None, None))
    return rows


def natural_key(name):
    """Sort 'Part 2' before 'Part 10'."""
    return [(0, int(t), "") if t.isdecimal() else (1, 0, t) for t in re.split(r"(\d+)", name.casefold()) if t]


def split_path(path):
    """[(label, path)] for the breadcrumb bar, with Home shortened."""
    path, home = os.path.normpath(path), str(Path.home())
    if path == home or path.startswith(home + os.sep):
        crumbs, base, rest = [("Home", home)], home, path[len(home):]
    else:
        crumbs, base, rest = [("Computer", "/")], "/", path
    for part in [p for p in rest.split(os.sep) if p]:
        base = os.path.join(base, part)
        crumbs.append((part, base))
    return crumbs


# ------------------------------------------------------------------- icons ---
def make_icons(master):
    """Small anti-aliased icons, or an empty dict without Pillow."""
    if not Image:
        return {}
    size, k = 20, 4
    S = size * k

    def draw(fn, pad=8):
        im = Image.new("RGBA", (S + pad * k, S), (0, 0, 0, 0))
        fn(ImageDraw.Draw(im))
        im = im.resize((size + pad, size), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return tk.PhotoImage(master=master, data=base64.b64encode(buf.getvalue()).decode())

    def folder(back, front):
        def fn(d):
            d.rounded_rectangle((6, 14, 38, 40), 6, fill=back)
            d.rounded_rectangle((6, 20, 74, 66), 6, fill=back)
            d.rounded_rectangle((6, 29, 74, 66), 6, fill=front)
        return fn

    def page(d):
        d.rounded_rectangle((16, 8, 64, 72), 6, outline=C["dim"], width=5)
        for y in (28, 40, 52):
            d.line((27, y, 53, y), fill=C["dim"], width=4)

    def drive(d):
        d.rounded_rectangle((8, 22, 72, 58), 8, outline=C["muted"], width=5)
        d.ellipse((54, 43, 62, 51), fill=C["green"])
        d.line((18, 47, 42, 47), fill=C["muted"], width=5)

    def home(d):
        d.polygon([(40, 8), (74, 40), (6, 40)], fill=C["accent_h"])
        d.rounded_rectangle((17, 36, 63, 70), 4, fill=C["accent_h"])
        d.rectangle((33, 48, 47, 70), fill=C["surface"])

    return {"folder": draw(folder(C["accent"], C["accent_h"])), "file": draw(page),
            "drive": draw(drive), "home": draw(home)}


# ------------------------------------------------------------------ window ---
class FileBrowser(tk.Toplevel):
    def __init__(self, parent, initial, title="Choose a download folder", filetypes=None, recent=()):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.configure(bg=C["bg"])
        self.filetypes = filetypes  # None means we're picking a folder
        self.result = ""
        self.path = ""
        self.entries, self.free = [], None
        self.back_stack, self.fwd_stack = [], []
        self.sort_col, self.sort_desc = "name", False
        self.show_hidden = tk.BooleanVar(self, False)
        self.filter_var = tk.StringVar(self)
        self.path_var = tk.StringVar(self)
        self.type_var = tk.StringVar(self, filetypes[0][0] if filetypes else "")
        self.load_id = 0
        self.loaded = queue.Queue()
        self.icons = make_icons(self)
        self.setup_style()
        self.build(title, recent)
        self.bind_keys()

        w, h = 940, 620
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        x = max(0, px + (parent.winfo_width() - w) // 2)
        y = max(0, py + (parent.winfo_height() - h) // 2)
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(700, 440)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        start = os.path.abspath(os.path.expanduser(initial or "~"))
        while not os.path.isdir(start) and start != os.path.dirname(start):
            start = os.path.dirname(start)
        self.go(start)
        self.poll()

    def show(self):
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.tree.focus_set()
        self.wait_window()
        return self.result

    # ------------------------------------------------------------- build ----
    def setup_style(self):
        s = ttk.Style(self)
        s.layout("Side.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.configure("Side.Treeview", background=C["surface"], fieldbackground=C["surface"], foreground=C["text"],
                    rowheight=32, indent=0, borderwidth=0, font=F["body"])
        s.map("Side.Treeview", background=[("selected", C["accent_d"])], foreground=[("selected", C["text"])])
        s.configure("Files.Treeview", rowheight=32, indent=0)
        s.configure("Browser.TCheckbutton", background=C["bg"], foreground=C["muted"])
        s.map("Browser.TCheckbutton", background=[("active", C["bg"])], foreground=[("active", C["text"])])

    def build(self, title, recent):
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        # places
        side = tk.Frame(self, bg=C["surface"], width=210)
        side.grid(row=0, column=0, rowspan=2, sticky="ns")
        side.pack_propagate(False)
        self.places = ttk.Treeview(side, show="tree", style="Side.Treeview", selectmode="browse")
        self.places.column("#0", width=190)
        self.places.pack(fill="both", expand=True, padx=8, pady=12)
        self.places.tag_configure("head", foreground=C["dim"], font=F["small_b"])
        self.place_paths = {}
        known = user_folders()
        seen = {p for _n, p in known}
        recents = [(os.path.basename(p) or p, p) for p in recent if p not in seen][:5]
        for head, items in (("PLACES", known), ("RECENT", recents), ("DRIVES", drives())):
            if not items:
                continue
            self.places.insert("", "end", text=head, tags=("head",))
            for name, p in items:
                icon = "home" if name == "Home" else "drive" if head == "DRIVES" else "folder"
                iid = self.places.insert("", "end", text=" " + name, **self.icon(icon))
                self.place_paths[iid] = p
        self.places.bind("<<TreeviewSelect>>", self.on_place)

        # navigation
        main = tk.Frame(self, bg=C["bg"])
        main.grid(row=0, column=1, sticky="nsew", padx=14, pady=(12, 0))
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)
        nav = tk.Frame(main, bg=C["bg"])
        nav.grid(row=0, column=0, sticky="ew")
        self.back_btn = ttk.Button(nav, text="←", width=3, style="Small.TButton", command=self.back)
        self.fwd_btn = ttk.Button(nav, text="→", width=3, style="Small.TButton", command=self.forward)
        self.up_btn = ttk.Button(nav, text="↑", width=3, style="Small.TButton", command=self.up)
        for b in (self.back_btn, self.fwd_btn, self.up_btn):
            b.pack(side="left", padx=(0, 4))
        ttk.Button(nav, text="+ New folder", style="Small.TButton", command=self.start_new_folder).pack(side="right")
        self.pathbar = tk.Frame(nav, bg=C["card2"], height=32, cursor="xterm", highlightthickness=1,
                                highlightbackground=C["border"])
        self.pathbar.pack(side="left", fill="x", expand=True, padx=(4, 10))
        self.pathbar.pack_propagate(False)
        self.pathbar.bind("<Button-1>", lambda _e: self.edit_path())
        self.pathbar.bind("<Configure>", lambda _e: self.draw_crumbs())
        self.path_entry = ttk.Entry(self.pathbar, textvariable=self.path_var)
        self.path_entry.bind("<Return>", self.on_path_enter)
        self.path_entry.bind("<Escape>", self.on_path_escape)
        self.path_entry.bind("<FocusOut>", lambda _e: self.draw_crumbs())

        # filter
        tools = tk.Frame(main, bg=C["bg"])
        tools.grid(row=1, column=0, sticky="ew", pady=(10, 8))
        label(tools, "Filter", fg="muted", font="small").pack(side="left", padx=(0, 8))
        self.filter_entry = ttk.Entry(tools, textvariable=self.filter_var, width=26)
        self.filter_entry.pack(side="left")
        self.filter_var.trace_add("write", lambda *_: self.fill())
        ttk.Checkbutton(tools, text="Show hidden", variable=self.show_hidden, command=self.fill,
                        style="Browser.TCheckbutton").pack(side="right")

        # new folder, shown only while naming one
        self.new_bar = tk.Frame(main, bg=C["card2"], padx=12, pady=8)
        label(self.new_bar, "Folder name").pack(side="left")
        self.new_entry = ttk.Entry(self.new_bar)
        self.new_entry.pack(side="left", fill="x", expand=True, padx=10)
        ttk.Button(self.new_bar, text="Create", style="Small.TButton", command=self.create_folder).pack(side="left")
        ttk.Button(self.new_bar, text="Cancel", style="Small.TButton",
                   command=self.end_new_folder).pack(side="left", padx=(6, 0))
        self.new_entry.bind("<Return>", self.create_folder)
        self.new_entry.bind("<Escape>", self.end_new_folder)

        # contents
        box = tk.Frame(main, bg=C["card"], highlightthickness=1, highlightbackground=C["border"])
        box.grid(row=3, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=("size", "date"), style="Files.Treeview", selectmode="browse")
        for col, text, width, anchor in (("#0", "Name", 380, "w"), ("size", "Size", 90, "e"),
                                         ("date", "Modified", 170, "e")):
            self.tree.column(col, width=width, minwidth=70, anchor=anchor, stretch=col == "#0")
            self.tree.heading(col, text=text, anchor=anchor,
                              command=lambda c=col: self.sort_by("name" if c == "#0" else c))
        self.tree.tag_configure("off", foreground=C["dim"])
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.message = label(box, "", fg="muted", bg=C["card"], justify="center", wraplength=420)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.update_footer())
        self.tree.bind("<Double-1>", self.on_double)
        self.tree.bind("<Button-3>", self.on_menu)

        # footer
        foot = tk.Frame(self, bg=C["bg"])
        foot.grid(row=1, column=1, sticky="ew", padx=14, pady=12)
        foot.columnconfigure(0, weight=1)
        self.target = label(foot, "", font="body_b", anchor="w")
        self.target.grid(row=0, column=0, sticky="ew")
        self.detail = label(foot, "", fg="muted", font="small", anchor="w")
        self.detail.grid(row=1, column=0, sticky="ew")
        if self.filetypes:
            types = ttk.Combobox(foot, textvariable=self.type_var, values=[t[0] for t in self.filetypes],
                                 state="readonly", width=14)
            types.grid(row=0, column=1, rowspan=2, padx=(10, 0))
            types.bind("<<ComboboxSelected>>", lambda _e: self.fill())
        ttk.Button(foot, text="Cancel", command=self.cancel).grid(row=0, column=2, rowspan=2, padx=10)
        self.ok_btn = ttk.Button(foot, text="Open" if self.filetypes else "Choose folder", style="Accent.TButton",
                                 command=self.accept)
        self.ok_btn.grid(row=0, column=3, rowspan=2)

    def bind_keys(self):
        self.bind("<Escape>", lambda _e: self.cancel())
        self.bind("<Alt-Left>", lambda _e: self.back())
        self.bind("<Alt-Right>", lambda _e: self.forward())
        self.bind("<Alt-Up>", lambda _e: self.up())
        self.bind("<F5>", lambda _e: self.go(self.path, record=False))
        self.bind("<Control-h>", lambda _e: (self.show_hidden.set(not self.show_hidden.get()), self.fill()))
        self.bind("<Control-n>", lambda _e: self.start_new_folder())
        # "break" keeps the main window's own Ctrl+L from also running
        self.bind("<Control-l>", lambda _e: self.edit_path() or "break")
        self.tree.bind("<Return>", lambda _e: self.open_selected())
        self.tree.bind("<BackSpace>", lambda _e: self.up())
        self.tree.bind("<Key>", self.on_type)
        self.filter_entry.bind("<Return>", lambda _e: self.focus_list())
        self.filter_entry.bind("<Down>", lambda _e: self.focus_list())

    def icon(self, name):
        return {"image": self.icons[name]} if name in self.icons else {}

    # -------------------------------------------------------- navigation ----
    def go(self, path, record=True, select=None):
        path = os.path.normpath(path)
        if record and self.path and path != self.path:
            self.back_stack.append(self.path)
            self.fwd_stack.clear()
        changed = path != self.path
        self.path, self.entries, self.free = path, [], None
        if changed and self.filter_var.get():
            self.filter_var.set("")
        self.end_new_folder()
        self.draw_crumbs()
        self.tree.delete(*self.tree.get_children())
        self.say("Loading…")
        self.back_btn.configure(state="normal" if self.back_stack else "disabled")
        self.fwd_btn.configure(state="normal" if self.fwd_stack else "disabled")
        self.up_btn.configure(state="normal" if path != os.path.dirname(path) else "disabled")
        here = next((i for i, p in self.place_paths.items() if p == path), None)
        self.places.selection_set([here] if here else [])
        self.load_id += 1
        self.loading = True
        self.update_footer()
        threading.Thread(target=self.load, args=(self.load_id, path, select), daemon=True).start()

    def load(self, load_id, path, select):
        rows, error, free, writable = [], "", None, False
        try:
            rows = read_folder(path)
            writable = os.access(path, os.W_OK | os.X_OK)
            free = shutil.disk_usage(path).free
        except PermissionError:
            error = "You don't have permission to open this folder."
        except OSError as e:
            error = f"This folder can't be opened.\n{e.strerror or e}"
        self.loaded.put((load_id, rows, error, free, writable, select))

    def poll(self):
        try:
            while True:
                load_id, rows, error, free, writable, select = self.loaded.get_nowait()
                if load_id == self.load_id:  # ignore folders we've already left
                    self.loading = False
                    self.entries, self.error, self.free, self.writable = rows, error, free, writable
                    self.fill(select)
        except queue.Empty:
            pass
        self.poll_job = self.after(40, self.poll)

    def destroy(self):
        self.after_cancel(self.poll_job)
        super().destroy()

    def back(self):
        if self.back_stack:
            self.fwd_stack.append(self.path)
            self.go(self.back_stack.pop(), record=False)

    def forward(self):
        if self.fwd_stack:
            self.back_stack.append(self.path)
            self.go(self.fwd_stack.pop(), record=False)

    def up(self):
        parent = os.path.dirname(self.path)
        if parent != self.path:
            self.go(parent, select=os.path.basename(self.path))

    def on_place(self, _e=None):
        sel = self.places.selection()
        if not sel:
            return
        path = self.place_paths.get(sel[0])
        if path is None:  # a heading
            self.places.selection_set([])
        elif path != self.path:
            self.go(path)

    # ---------------------------------------------------------- path bar ----
    def draw_crumbs(self):
        for w in self.pathbar.winfo_children():
            if w is self.path_entry:
                w.pack_forget()
            else:
                w.destroy()
        crumbs = split_path(self.path)
        room, shown = max(self.pathbar.winfo_width(), 200) - 60, []
        for text, path in reversed(crumbs):  # the end of the path matters most
            room -= tkfont.Font(font=F["small_b"]).measure(text) + 34
            if shown and room < 0:
                shown.append(("…", path))
                break
            shown.append((text, path))
        shown.reverse()
        for i, (text, path) in enumerate(shown):
            if i:
                label(self.pathbar, "›", fg="dim", font="small_b").pack(side="left")
            last = i == len(shown) - 1
            w = label(self.pathbar, text, fg="text" if last else "muted", font="small_b", padx=8, pady=5,
                      cursor="hand2")
            w.pack(side="left")
            w.bind("<Button-1>", lambda _e, p=path: self.go(p))
            w.bind("<Enter>", lambda _e, w=w: w.configure(bg=C["hover"]))
            w.bind("<Leave>", lambda _e, w=w: w.configure(bg=C["card2"]))

    def edit_path(self):
        for w in self.pathbar.winfo_children():
            if w is not self.path_entry:
                w.destroy()
        self.path_var.set(self.path)
        self.path_entry.pack(fill="both", expand=True)
        self.path_entry.focus_set()
        self.path_entry.select_range(0, "end")
        self.path_entry.icursor("end")

    def on_path_enter(self, _e=None):
        typed = os.path.join(self.path, os.path.expanduser(self.path_var.get().strip()))
        self.tree.focus_set()
        if os.path.isdir(typed):
            self.go(typed)
        elif os.path.isfile(typed):
            self.go(os.path.dirname(typed), select=os.path.basename(typed))
        else:
            self.flash(f"There's no folder at {typed}")
        return "break"

    def on_path_escape(self, _e=None):
        self.tree.focus_set()
        return "break"

    # ---------------------------------------------------------- contents ----
    def pickable(self, name, is_dir):
        if is_dir:
            return True
        if not self.filetypes:
            return False
        pats = dict(self.filetypes).get(self.type_var.get(), "*")
        pats = pats.split() if isinstance(pats, str) else pats
        return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in pats)

    def fill(self, select=None):
        if self.loading:
            return
        keep = select or self.selected_name()
        self.tree.delete(*self.tree.get_children())
        if self.error:
            self.say(self.error)
            self.update_footer()
            return
        want = self.filter_var.get().strip().casefold()
        rows = [r for r in self.entries if (self.show_hidden.get() or not r[0].startswith("."))
                and want in r[0].casefold() and (r[1] or not self.filetypes or self.pickable(r[0], False))]
        key = {"name": lambda r: natural_key(r[0]), "size": lambda r: r[2] or 0,
               "date": lambda r: r[3] or 0}[self.sort_col]
        rows.sort(key=key, reverse=self.sort_desc)
        rows.sort(key=lambda r: not r[1])  # folders first, either way
        for col, name in (("#0", "name"), ("size", "size"), ("date", "date")):
            text = {"name": "Name", "size": "Size", "date": "Modified"}[name]
            arrow = ("  ▾" if self.sort_desc else "  ▴") if name == self.sort_col else ""
            self.tree.heading(col, text=text + arrow)
        self.names = {}
        for name, is_dir, size, mtime in rows[:MAX_ROWS]:
            try:
                when = datetime.fromtimestamp(mtime).strftime("%d %b %Y  %H:%M") if mtime else ""
            except (OSError, OverflowError, ValueError):
                when = ""
            # Tk can't show names that aren't valid text, so the real one is kept separately
            shown = name.encode("utf-8", "replace").decode("utf-8")
            iid = self.tree.insert("", "end", text=" " + shown, tags=() if self.pickable(name, is_dir) else ("off",),
                                   values=("" if is_dir or size is None else human_bytes(size), when),
                                   **self.icon("folder" if is_dir else "file"))
            self.names[iid] = (name, is_dir)
            if name == keep:
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self.tree.see(iid)
        if rows:
            self.message.place_forget()
        elif want:
            self.say("Nothing here matches the filter.")
        elif self.entries and not self.filetypes:
            self.say("Only hidden items here.")
        else:
            self.say("This folder is empty." if not self.entries else "No matching files here.")
        self.update_footer(len(rows) - MAX_ROWS)

    def say(self, text):
        self.message.configure(text=text)
        self.message.place(relx=0.5, rely=0.45, anchor="center")

    def sort_by(self, col):
        self.sort_desc = not self.sort_desc if col == self.sort_col else col != "name"
        self.sort_col = col
        self.fill()

    def selection(self):
        sel = self.tree.selection()
        return self.names.get(sel[0]) if sel else None

    def selected_name(self):
        sel = self.selection()
        return sel[0] if sel else None

    def focus_list(self):
        rows = self.tree.get_children()
        self.tree.focus_set()
        if rows and not self.tree.selection():
            self.tree.selection_set(rows[0])
            self.tree.focus(rows[0])
        return "break"

    def on_type(self, e):
        """Typing in the list starts filtering it."""
        if e.char and e.char.isprintable() and not e.state & 0xC:  # not with Ctrl or Alt
            self.filter_entry.focus_set()
            self.filter_entry.insert("end", e.char)
            return "break"

    def on_double(self, e):
        if self.tree.identify_row(e.y):
            self.open_selected()

    def open_selected(self):
        sel = self.selection()
        if not sel:
            return
        if sel[1]:
            self.go(os.path.join(self.path, sel[0]))
        elif self.filetypes:
            self.accept()

    def on_menu(self, e):
        iid = self.tree.identify_row(e.y)
        self.tree.selection_set([iid] if iid else [])
        m = tk.Menu(self, tearoff=0, bg=C["card2"], fg=C["text"], activebackground=C["accent"],
                    activeforeground="white", bd=0, relief="flat", font=F["body"])
        sel = self.selection()
        target = os.path.join(self.path, sel[0]) if sel else self.path
        if sel and sel[1]:
            m.add_command(label="Open", command=self.open_selected)
        m.add_command(label="New folder", command=self.start_new_folder)
        m.add_command(label="Copy path", command=lambda: (self.clipboard_clear(), self.clipboard_append(target)))
        m.add_command(label="Show in file manager", command=lambda: osutil.reveal_path(target))
        m.add_separator()
        m.add_checkbutton(label="Show hidden", variable=self.show_hidden, command=self.fill)
        m.tk_popup(e.x_root, e.y_root)

    # -------------------------------------------------------- new folder ----
    def start_new_folder(self):
        self.new_bar.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        self.new_entry.delete(0, "end")
        self.new_entry.focus_set()

    def end_new_folder(self, _e=None):
        if self.new_bar.winfo_manager():
            self.new_bar.grid_forget()
            self.tree.focus_set()
        return "break"

    def create_folder(self, _e=None):
        name = self.new_entry.get().strip()
        if not name or name in (".", "..") or "/" in name:
            self.flash("Type a name without slashes.")
            return "break"
        try:
            os.mkdir(os.path.join(self.path, name))
        except FileExistsError:
            self.flash(f"“{name}” already exists here.")
            return "break"
        except OSError as e:
            self.flash(f"Couldn't create the folder: {e.strerror or e}")
            return "break"
        if name.startswith("."):
            self.show_hidden.set(True)
        self.filter_var.set("")
        self.go(self.path, record=False, select=name)
        return "break"

    # ------------------------------------------------------------ result ----
    def chosen(self):
        """What the main button would return right now, or ""."""
        sel = self.selection() if not self.loading else None
        if self.filetypes:
            return os.path.join(self.path, sel[0]) if sel and not sel[1] else ""
        return os.path.join(self.path, sel[0]) if sel and sel[1] else self.path

    names = {}
    error, loading, writable = "", True, False

    def update_footer(self, hidden_rows=0):
        path = self.chosen()
        home = str(Path.home())
        if self.filetypes:
            shown = os.path.basename(path)
        else:
            shown = "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path
        shown = shown.encode("utf-8", "replace").decode("utf-8")
        if len(shown) > 64:
            shown = shown[:20] + " … " + shown[-40:]
        ok = bool(path) and not self.loading and not self.error
        detail, color = "", "muted"
        if ok and not self.filetypes:
            writable = self.writable if path == self.path else os.access(path, os.W_OK | os.X_OK)
            if writable:
                detail = f"{human_bytes(self.free)} free" if self.free is not None else ""
            else:
                ok, detail, color = False, "You don't have permission to save here", "amber"
        if hidden_rows > 0:
            detail += f"  ·  {hidden_rows} more items not shown, use the filter to find them"
        self.target.configure(text=shown or "Select a file", fg=C["text"])
        self.detail.configure(text=detail, fg=C[color])
        self.ok_btn.configure(state="normal" if ok else "disabled")

    def flash(self, text):
        self.detail.configure(text=text, fg=C["amber"])

    def accept(self):
        if str(self.ok_btn["state"]) == "disabled":
            return
        self.result = self.chosen()
        self.destroy()

    def cancel(self):
        self.result = ""
        self.destroy()
