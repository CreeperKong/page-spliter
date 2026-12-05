"""Tkinter entry point for the booklet scan splitter."""

from dataclasses import replace
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP, TkinterDnD

from booklet import (Cancelled, DEFAULT_PDF_RENDER_DPI, INPUT_EXTENSIONS, Job, existing_output_identity,
                     natural_key, output_path, output_suffix, run_job, validate_job)
from formats import FORMATS, SCAN_COLOR_MODES, setting_enabled


SHIFT_OR_CONTROL = 0x0001 | 0x0004  # Tk event.state modifier bits


class App:
    def __init__(self, root):
        self.root = root
        self.files = []
        self.events = Queue()
        self.cancel = Event()
        self.worker = None
        self.closing = False
        self.last_output = None
        self.settings = {}
        self.fields = {}
        self.field_labels = {}
        self.drag_origin = None
        self.dragging = False
        self.format_name = tk.StringVar(value="PDF")
        self.output_dir = tk.StringVar()
        self.name = tk.StringVar(value="拆分页")
        self.render_dpi = tk.StringVar(value=str(DEFAULT_PDF_RENDER_DPI))
        self.color_mode = tk.StringVar(value=SCAN_COLOR_MODES[0])
        self.rotate_backs = tk.BooleanVar()
        self.status = tk.StringVar(value="请添加扫描文件，或将文件拖到左侧列表。")
        self.file_count = tk.StringVar()

        root.title("册子扫描拆分")
        root.geometry("1020x680")
        root.minsize(790, 530)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.build()
        self.refresh_files()
        self.show_settings()
        self.name.trace_add("write", self.update_output_name)
        root.after(100, self.poll)

    def build(self):
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)

        body = ttk.Panedwindow(main, orient="horizontal")
        body.pack(fill="both", expand=True)
        source = ttk.Labelframe(body, text="扫描文件 · 从上到下", padding=10)
        target = ttk.Labelframe(body, text="输出设置", padding=10)
        body.add(source, weight=3)
        body.add(target, weight=2)
        self.build_sources(source)
        self.build_output(target)

        footer = ttk.Frame(main)
        footer.pack(fill="x", pady=(12, 0))
        footer.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(footer, mode="determinate")
        self.progress.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 8))
        ttk.Label(footer, textvariable=self.status, wraplength=535).grid(row=1, column=0, sticky="w")
        self.open_button = ttk.Button(footer, text="打开输出文件夹", command=self.open_output, state="disabled")
        self.open_button.grid(row=1, column=1, padx=(8, 0))
        self.cancel_button = ttk.Button(footer, text="取消", command=self.request_cancel, state="disabled")
        self.cancel_button.grid(row=1, column=2, padx=(8, 0))
        self.start_button = ttk.Button(footer, text="开始拆分", command=self.start)
        self.start_button.grid(row=1, column=3, padx=(8, 0))

    def build_sources(self, parent):
        toolbar = ttk.Frame(parent)
        toolbar.pack(fill="x", pady=(0, 8))
        self.source_buttons = []
        for title, command in (
                ("添加文件", self.add_files), ("移除", self.remove_files),
                ("上移", lambda: self.move_files(-1)), ("下移", lambda: self.move_files(1)),
                ("按文件名排序", self.sort_files)):
            button = ttk.Button(toolbar, text=title, command=command, width=len(title) + 3)
            button.pack(side="left", padx=(0, 4))
            self.source_buttons.append(button)

        listing = ttk.Frame(parent)
        listing.pack(fill="both", expand=True)
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        self.listbox = tk.Listbox(listing, selectmode="extended", exportselection=False, width=42)
        self.listbox.drop_target_register(DND_FILES)
        self.listbox.dnd_bind("<<Drop>>", self.drop_files)
        self.listbox.bind("<ButtonPress-1>", self.start_file_drag)
        self.listbox.bind("<B1-Motion>", self.drag_file)
        self.listbox.bind("<ButtonRelease-1>", self.finish_file_drag)
        self.drag_line = tk.Frame(self.listbox, height=2, background=self.listbox.cget("selectbackground"))
        ybar = ttk.Scrollbar(listing, orient="vertical", command=self.listbox.yview)
        xbar = ttk.Scrollbar(listing, orient="horizontal", command=self.listbox.xview)
        self.listbox.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        self.listbox.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        self.listbox.bind("<Delete>", lambda _: self.remove_files())
        ttk.Label(parent, textvariable=self.file_count).pack(anchor="w", pady=(7, 2))
        ttk.Label(parent, text="PDF 输入渲染 DPI").pack(anchor="w", pady=(6, 2))
        self.dpi_entry = ttk.Spinbox(parent, from_=36, to=1200, increment=50, width=9, textvariable=self.render_dpi)
        self.dpi_entry.pack(anchor="w")
        self.rotate_check = ttk.Checkbutton(parent, text="背面扫描先旋转 180°", variable=self.rotate_backs)
        self.rotate_check.pack(anchor="w", pady=(7, 0))

    def build_output(self, parent):
        common = ttk.Frame(parent)
        common.pack(fill="x")
        common.columnconfigure(1, weight=1)
        ttk.Label(common, text="保存位置").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.path_entry = ttk.Entry(common, textvariable=self.output_dir, width=18)
        self.path_entry.grid(row=0, column=1, sticky="ew", pady=3)
        self.browse_button = ttk.Button(common, text="浏览…", command=self.choose_output, width=7)
        self.browse_button.grid(row=0, column=2, padx=(5, 0), pady=3)
        self.name_label = ttk.Label(common, text="结果文件夹名")
        self.name_label.grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        name_row = ttk.Frame(common)
        name_row.grid(row=1, column=1, columnspan=2, sticky="ew", pady=3)
        name_row.columnconfigure(0, weight=1)
        self.name_entry = ttk.Entry(name_row, textvariable=self.name)
        self.name_entry.grid(row=0, column=0, sticky="ew")
        self.name_suffix = ttk.Label(name_row)
        self.name_suffix.grid(row=0, column=1, padx=(6, 0))
        ttk.Label(common, text="文件格式").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        self.format_box = ttk.Combobox(common, textvariable=self.format_name, values=tuple(FORMATS),
                                       width=12, state="readonly")
        self.format_box.grid(row=2, column=1, sticky="w", pady=3)
        self.format_box.bind("<<ComboboxSelected>>", lambda _: self.show_settings())
        ttk.Label(common, text="扫描色彩").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=3)
        self.color_box = ttk.Combobox(common, textvariable=self.color_mode, values=SCAN_COLOR_MODES,
                                      width=18, state="readonly")
        self.color_box.grid(row=3, column=1, columnspan=2, sticky="w", pady=3)
        self.color_box.bind("<<ComboboxSelected>>", lambda _: self.update_settings())

        ttk.Separator(parent).pack(fill="x", pady=8)
        options = ttk.Frame(parent)
        options.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(options, highlightthickness=0, width=300)
        bar = ttk.Scrollbar(options, orient="vertical", command=self.canvas.yview)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=bar.set, background=ttk.Style().lookup("TFrame", "background"))
        self.option_frame = ttk.Frame(self.canvas, padding=(0, 0, 4, 0))
        self.option_frame.columnconfigure(1, weight=1)
        self.option_window = self.canvas.create_window(0, 0, anchor="nw", window=self.option_frame)
        self.option_frame.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(self.option_window, width=event.width))
        self.bind_scroll(self.canvas)

    def bind_scroll(self, widget):
        widget.bind("<MouseWheel>", self.scroll_options, add="+")
        widget.bind("<Button-4>", self.scroll_options, add="+")
        widget.bind("<Button-5>", self.scroll_options, add="+")

    def scroll_options(self, event):
        steps = -1 if event.num == 4 else 1 if event.num == 5 else (-1 if event.delta > 0 else 1)
        self.canvas.yview_scroll(steps, "units")
        return "break"

    def show_settings(self):
        for widget in self.option_frame.winfo_children():
            widget.destroy()
        self.fields.clear()
        self.field_labels.clear()
        name = self.format_name.get()
        for row, setting in enumerate(FORMATS[name][1]):
            key = (name, setting.key)
            if key not in self.settings:
                variable_type = tk.BooleanVar if isinstance(setting.default, bool) else tk.StringVar
                self.settings[key] = variable_type(value=setting.default)
            variable = self.settings[key]
            if isinstance(setting.default, bool):
                widget = ttk.Checkbutton(self.option_frame, text=setting.label, variable=variable,
                                         command=self.update_settings)
                widget.grid(row=row, column=0, columnspan=2, sticky="w", pady=4)
            else:
                label = ttk.Label(self.option_frame, text=setting.label, wraplength=200)
                label.grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
                self.bind_scroll(label)
                self.field_labels[setting.key] = label
                if setting.choices:
                    widget = ttk.Combobox(self.option_frame, textvariable=variable, values=setting.choices,
                                          width=18, state="readonly")
                    widget.bind("<<ComboboxSelected>>", lambda _: self.update_settings())
                else:
                    widget = ttk.Entry(self.option_frame, textvariable=variable, width=9)
                widget.grid(row=row, column=1, sticky="ew", pady=4)
            self.bind_scroll(widget)
            self.fields[setting.key] = widget
        self.update_settings()
        self.canvas.yview_moveto(0)

    def option_values(self):
        name = self.format_name.get()
        return {setting.key: self.settings[name, setting.key].get() for setting in FORMATS[name][1]}

    def update_settings(self):
        name = self.format_name.get()
        values = self.option_values()
        self.update_output_name()
        gray_only = self.color_mode.get() == SCAN_COLOR_MODES[2]
        for setting in FORMATS[name][1]:
            available = setting_enabled(name, setting, values)
            if gray_only and setting.key in ("rgb", "subsampling", "mct"):
                available = False
            widget = self.fields[setting.key]
            label = self.field_labels.get(setting.key)
            for element in (widget, label):
                if element is not None:
                    if available:
                        element.grid()
                    else:
                        element.grid_remove()
            enabled = available and self.worker is None
            widget.configure(state=("readonly" if setting.choices else "normal") if enabled else "disabled")

    def update_output_name(self, *_):
        format_name = self.format_name.get()
        combined = self.settings.get((format_name, "combined"))
        is_combined = combined is not None and combined.get()
        self.name_label.configure(text="结果文件名" if is_combined else "结果文件夹名")
        suffix = output_suffix(format_name, self.name.get().strip()) if is_combined else ""
        if suffix:
            self.name_suffix.configure(text=suffix)
            self.name_suffix.grid()
        else:
            self.name_suffix.grid_remove()

    def add_files(self):
        selected = filedialog.askopenfilenames(
            parent=self.root, title="选择扫描文件",
            filetypes=[("支持的扫描文件", " ".join("*" + ext for ext in INPUT_EXTENSIONS)), ("所有文件", "*")])
        if selected:
            self.append_files(map(Path, selected))

    def append_files(self, paths):
        candidates = sorted((path.resolve() for path in paths), key=natural_key)
        known = set(self.files)
        first = len(self.files)
        for path in candidates:
            if path not in known:
                self.files.append(path)
                known.add(path)
        if len(self.files) == first:
            return 0
        if not self.output_dir.get():
            self.output_dir.set(str(self.files[first].parent))
        self.refresh_files(range(first, len(self.files)))
        return len(self.files) - first

    def drop_files(self, event):
        if self.worker is not None:
            return REFUSE_DROP
        try:
            paths = [Path(item) for item in self.root.tk.splitlist(event.data)]
            files = [path for path in paths if path.suffix.lower() in INPUT_EXTENSIONS and path.is_file()]
            added = self.append_files(files)
        except (OSError, RuntimeError, tk.TclError, ValueError):
            self.status.set("拖入的文件路径无法读取。")
            return REFUSE_DROP
        if not files:
            self.status.set("请拖入支持的扫描文件。")
            return REFUSE_DROP
        ignored = len(paths) - len(files)
        self.status.set(f"已添加 {added} 个文件。" +
                        (f"跳过 {ignored} 个不支持的项目。" if ignored else ""))
        return COPY

    def start_file_drag(self, event):
        self.drag_origin = None
        if self.worker is not None or not self.files or event.state & SHIFT_OR_CONTROL:
            return
        index = self.listbox.nearest(event.y)
        box = self.listbox.bbox(index)
        if box and box[1] <= event.y < box[1] + box[3]:
            self.drag_origin = (index, event.y_root)

    def drag_file(self, event):
        if self.drag_origin is None:
            return
        if not self.dragging and abs(event.y_root - self.drag_origin[1]) < 5:
            return "break"
        self.dragging = True
        height = self.listbox.winfo_height()
        if event.y < 8 or event.y > height - 8:
            self.listbox.yview_scroll(-1 if event.y < 8 else 1, "units")
        _, line_y = self.file_drop_slot(event.y)
        self.drag_line.place(x=2, y=max(0, min(line_y, height - 2)), relwidth=1, width=-4)
        return "break"

    def file_drop_slot(self, y):
        index = self.listbox.nearest(y)
        _, top, _, height = self.listbox.bbox(index)
        after = y >= top + height / 2
        return index + int(after), top + (height if after else 0)

    def finish_file_drag(self, event):
        origin, self.drag_origin = self.drag_origin, None
        if not self.dragging:
            return
        self.dragging = False
        self.drag_line.place_forget()
        if origin is not None and 0 <= event.x < self.listbox.winfo_width():
            source = origin[0]
            slot, _ = self.file_drop_slot(event.y)
            target = slot - int(source < slot)
            if target != source:
                self.files.insert(target, self.files.pop(source))
                self.refresh_files((target,))
        return "break"

    def choose_output(self):
        directory = filedialog.askdirectory(parent=self.root, initialdir=self.output_dir.get() or None)
        if directory:
            self.output_dir.set(directory)

    def refresh_files(self, selection=()):
        self.listbox.delete(0, "end")
        for index, path in enumerate(self.files, 1):
            self.listbox.insert("end", f"{index}.  {path.name}    ·    {path.parent}")
        for index in selection:
            self.listbox.selection_set(index)
        if selection:
            self.listbox.see(selection[0])
        self.file_count.set(f"{len(self.files)} 个文件 · 可拖入文件或拖动行排序")

    def remove_files(self):
        if self.worker is not None:
            return
        for index in reversed(self.listbox.curselection()):
            del self.files[index]
        self.refresh_files()

    def move_files(self, direction):
        indices = list(self.listbox.curselection())
        if not indices:
            return
        selected = set(indices)
        for index in indices if direction == -1 else reversed(indices):
            target = index + direction
            if 0 <= target < len(self.files) and target not in selected:
                self.files[index], self.files[target] = self.files[target], self.files[index]
                selected.remove(index)
                selected.add(target)
        self.refresh_files(sorted(selected))

    def sort_files(self):
        self.files.sort(key=natural_key)
        self.refresh_files()

    def start(self):
        try:
            raw_dir = self.output_dir.get().strip()
            if not raw_dir:
                raise ValueError("请选择输出文件夹。")
            try:
                dpi = int(self.render_dpi.get())
            except ValueError as exc:
                raise ValueError("PDF 输入 DPI 须为整数。") from exc
            job = Job(tuple(self.files), Path(raw_dir).expanduser(), self.name.get().strip(),
                      self.format_name.get(), self.option_values(), dpi, self.rotate_backs.get(),
                      color_mode=self.color_mode.get())
            options = validate_job(job)
            if options.get("combined"):
                target = output_path(job, options)
                identity = existing_output_identity(job, target)
                if identity is not None:
                    if not messagebox.askyesno("覆盖同名文件", f"文件已存在：\n{target}\n\n要覆盖此文件吗？",
                                               default=messagebox.NO, parent=self.root):
                        return
                    job = replace(job, overwrite_identity=identity)
        except (ValueError, OSError) as exc:
            messagebox.showerror("请检查设置", str(exc), parent=self.root)
            return

        self.cancel.clear()
        self.worker = Thread(target=self.process, args=(job,), daemon=True)
        self.set_busy(True)
        self.progress.configure(value=0, maximum=1)
        self.status.set("正在检查扫描文件…")
        self.worker.start()

    def set_busy(self, busy):
        state = "disabled" if busy else "normal"
        for widget in (*self.source_buttons, self.listbox, self.path_entry, self.name_entry,
                       self.browse_button, self.dpi_entry, self.rotate_check, self.start_button):
            widget.configure(state=state)
        self.format_box.configure(state="disabled" if busy else "readonly")
        self.color_box.configure(state="disabled" if busy else "readonly")
        self.cancel_button.configure(state="normal" if busy else "disabled")
        self.open_button.configure(state="normal" if self.last_output and not busy else "disabled")
        self.update_settings()

    def process(self, job):
        try:
            result = run_job(job, self.cancel,
                             lambda done, total, detail: self.events.put(("progress", (done, total, detail))))
            self.events.put(("done", result))
        except Cancelled:
            self.events.put(("cancelled", None))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def poll(self):
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "progress":
                    done, total, message = payload
                    self.progress.configure(value=done, maximum=total or 1)
                    if not self.cancel.is_set():
                        self.status.set(message)
                    continue
                self.worker = None
                if self.closing:
                    self.root.destroy()
                    return
                if event == "done":
                    self.last_output, count = payload
                    self.status.set(f"已导出 {count} 页 · {self.last_output}")
                elif event == "cancelled":
                    self.progress.configure(value=0)
                    self.status.set("已取消拆分。")
                else:
                    self.progress.configure(value=0)
                    self.status.set("拆分失败。")
                    messagebox.showerror("拆分失败", payload, parent=self.root)
                self.set_busy(False)
        except Empty:
            self.root.after(100, self.poll)

    def request_cancel(self):
        self.cancel.set()
        self.cancel_button.configure(state="disabled")
        self.status.set("等待当前操作结束后取消…")

    def close(self):
        if self.worker is None:
            self.root.destroy()
        else:
            self.closing = True
            self.request_cancel()

    def open_output(self):
        output_dir = self.last_output if self.last_output.is_dir() else self.last_output.parent
        if sys.platform == "win32":
            try:
                os.startfile(output_dir)
            except OSError as exc:
                messagebox.showerror("无法打开文件夹", str(exc), parent=self.root)
        else:
            from subprocess import Popen
            try:
                Popen(["open" if sys.platform == "darwin" else "xdg-open", str(output_dir)])
            except OSError as exc:
                messagebox.showerror("无法打开文件夹", str(exc), parent=self.root)


if __name__ == "__main__":
    root = TkinterDnD.Tk()
    App(root)
    root.mainloop()
