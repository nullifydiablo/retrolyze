"""Windows desktop entry point for the offline demo extractor."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
from queue import Empty, Queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, ttk


PAPER = "#f4f6f8"
INK = "#162439"
MUTED = "#465c70"
ACCENT = "#006759"
FONT = ("Segoe UI", 10)
STRONG = ("Segoe UI", 10, "bold")


def _documents() -> Path:
    if os.name == "nt":
        import ctypes
        path = ctypes.create_unicode_buffer(32768)
        # CSIDL_PERSONAL resolves redirected Documents folders, including OneDrive.
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, path) == 0 and path.value:
            return Path(path.value)
    return Path.home() / "Documents"


def _demo_folder():
    try:
        from .windows import find_game
        directory = Path(find_game()).parents[2] / "csgo"
        if directory.is_dir():
            return directory
    except (ImportError, OSError, RuntimeError, ValueError, IndexError):
        pass
    return _documents()


def _fresh_output(parent: Path, demo: Path, *, now=None) -> Path:
    name = re.sub(r"[^\w-]+", "-", demo.stem)[:24].strip("-_") or "match"
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = parent / f"{name}-{stamp}"
    candidate = base
    number = 1
    while candidate.exists():
        number += 1
        candidate = parent / f"{base.name}-{number}"
    return candidate


def _inputs(source, destination, mode):
    path = Path(source.strip().strip('"')).expanduser()
    if path.suffix.casefold() != ".dem" or not path.is_file():
        raise ValueError("Select an unpacked CS2 demo (.dem) to continue.")
    out = Path(destination.strip().strip('"')).expanduser()
    if mode != "plan" and (not destination.strip() or out.exists()):
        raise ValueError("Choose a new output folder. Browse selects its parent directory.")
    return path.resolve(), out.resolve()


def _summary(mode, values):
    fields = [str(values["map"])] if values.get("map") else []
    for key in ("rounds", "players", "views", "frames", "crops"):
        count = values.get(key)
        if isinstance(count, int):
            label = key[:-1] if count == 1 else key
            if key == "frames" and mode == "plan":
                label = "estimated " + label
            fields.append(f"{count:,} {label}")
    return "   ·   ".join(fields)


def _execute(source, out, mode, rays, stop, events):
    """All Tk calls stay on the main thread, including logging and error display."""
    def log(message):
        events.put(("log", str(message)))

    try:
        from .windows import run
        result = run(source, out, mode=mode, log=log, cancelled=stop, rays=rays and mode != "plan")
        events.put(("cancelled", None) if stop.is_set() else ("done", result))
    except BaseException as exc:
        # The native parser can propagate a Rust panic as a BaseException.
        events.put(("cancelled", None) if stop.is_set() else ("error", str(exc) or type(exc).__name__))


class _Window:
    def __init__(self, window: tk.Tk):
        self.window = window
        self.events = Queue()
        self.stop = None
        self.last_result = None
        self.source = tk.StringVar()
        self.destination = tk.StringVar()
        from .windows import portable_maps
        self.rays = tk.BooleanVar(value=portable_maps() is not None)
        self.parent = _documents() / "FrameSift"
        window.title("FrameSift  ·  CS2 demo exporter")
        window.configure(bg=PAPER)
        window.protocol("WM_DELETE_WINDOW", self._close)
        window.rowconfigure(1, weight=1)
        window.columnconfigure(0, weight=1)
        style = ttk.Style(window)
        style.configure("TButton", font=FONT, padding=(12, 6))
        style.configure("TEntry", padding=(7, 6))

        banner = tk.Frame(window, bg=INK, padx=24, pady=15)
        banner.grid(row=0, column=0, sticky="ew")
        tk.Label(banner, text="FrameSift", fg="white", bg=INK,
                 font=("Segoe UI", 18, "bold")).pack(side="left")
        tk.Label(banner, text="CS2 demo exporter", fg="#d5e5ef", bg=INK, font=FONT).pack(side="right")

        panel = tk.Frame(window, bg=PAPER, padx=24, pady=18)
        panel.grid(row=1, column=0, sticky="nsew")
        panel.columnconfigure(1, weight=1)
        panel.rowconfigure(9, weight=1)
        self.controls = []
        self.fields = []
        for row, (title, text, command) in enumerate((
            ("Demo file", self.source, self._choose_demo),
            ("New output", self.destination, self._choose_parent),
        )):
            tk.Label(panel, text=title, font=STRONG, bg=PAPER, fg=INK).grid(row=row, column=0, sticky="w")
            entry = ttk.Entry(panel, width=44, textvariable=text, font=FONT)
            entry.grid(row=row, column=1, sticky="ew", padx=12, pady=5)
            choose = ttk.Button(panel, text="Browse…", command=command)
            choose.grid(row=row, column=2, sticky="ew")
            self.controls.extend((entry, choose))
            self.fields.append(entry)
        self.fields[0].bind("<FocusOut>", self._default_destination)
        tk.Label(panel, text="Browse for a parent folder or enter a new folder name.", bg=PAPER,
                 fg=MUTED, font=("Segoe UI", 9)).grid(row=2, column=1, columnspan=2, padx=12, sticky="w")
        checkbox = tk.Checkbutton(panel, variable=self.rays, bg=PAPER, fg=INK, font=FONT, activebackground=PAPER,
                                  text="Enable additional map rays (downloads verified 45 MB geometry if missing)")
        checkbox.grid(row=3, column=0, columnspan=3, sticky="w", pady=(10, 6))
        self.controls.append(checkbox)

        notes = tk.Label(panel, bg="#e3f2f0", fg="#124f48", font=FONT, justify="left",
                         anchor="w", padx=12, pady=10, wraplength=600, text=(
                             "Each 128 × 128 screenshot keeps the game background and places the visible "
                             "player randomly in frame. You also get a matching transparent cutout.\n"
                             "Quick test records up to 128 ticks. Full export can take hours.\n"
                             "Close CS2 and keep Steam running. HLAE opens CS2 in offline replay mode. "
                             "Never join a server from the recording window."
                         ))
        notes.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        notes.bind("<Configure>", lambda e: notes.configure(wraplength=max(160, e.width - 26)))

        actions = tk.Frame(panel, bg=PAPER)
        actions.grid(row=5, column=0, columnspan=3, sticky="ew")
        for mode, title in (("plan", "Check plan"), ("test", "Quick test"), ("full", "Full export")):
            def start(selected=mode):
                self._start(selected)
            if mode == "full":
                button = tk.Button(actions, text=title, command=start, bg=ACCENT, fg="white",
                                   activebackground="#004d44", activeforeground="white",
                                   padx=15, pady=6, font=STRONG, relief="flat", bd=1)
            else:
                button = ttk.Button(actions, text=title, command=start)
            button.pack(side="left", padx=(0, 9))
            self.controls.append(button)
        self.cancel = ttk.Button(actions, text="Cancel", command=self._cancel, state="disabled")
        self.cancel.pack(side="right")
        self.progress = ttk.Progressbar(panel, mode="indeterminate", maximum=100)
        self.progress.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(14, 10))
        self.status = tk.Label(panel, bg=PAPER, fg=INK, font=STRONG, text="Select a demo to start")
        self.status.grid(row=7, column=0, columnspan=2, sticky="w")
        self.open = ttk.Button(panel, command=self._open, text="Open result", state="disabled")
        self.open.grid(row=7, column=2, sticky="e")
        self.details = tk.Label(panel, bg=PAPER, fg=MUTED, font=FONT, anchor="w", width=1)
        self.details.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(2, 6))
        log = tk.Frame(panel, bg="white", highlightbackground="#ccd6de", highlightthickness=1)
        log.grid(row=9, column=0, columnspan=3, sticky="nsew")
        self.log = tk.Text(log, height=8, width=1, padx=10, pady=8, wrap="word",
                           fg=INK, font=("Consolas", 10), relief="flat", state="disabled")
        scroll = ttk.Scrollbar(log, command=self.log.yview)
        scroll.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(fill="both", expand=True)
        window.update_idletasks()
        window.minsize(window.winfo_reqwidth(), window.winfo_reqheight() - 65)
        width = min(int(window.winfo_screenwidth() * .88), window.winfo_reqwidth() + 130)
        height = min(int(window.winfo_screenheight() * .88), window.winfo_reqheight() + 50)
        window.geometry(f"{width}x{height}")
        self.fields[0].focus_set()
        window.after(90, self._poll)

    def _default_destination(self, event=None):
        if self.source.get() and not self.destination.get():
            self._new_folder()

    def _new_folder(self):
        self.destination.set(str(_fresh_output(self.parent, Path(self.source.get()))))
        self.fields[1].xview_moveto(1)

    def _choose_demo(self):
        previous = Path(self.source.get())
        folder = previous.parent if previous.is_file() else _demo_folder()
        selected = filedialog.askopenfilename(parent=self.window, title="Select a CS2 demo",
                                              initialdir=str(folder), filetypes=[("CS2 demo", "*.dem")])
        if selected:
            self.source.set(selected)
            self.fields[0].xview_moveto(1)
            self._new_folder()

    def _choose_parent(self):
        selected = filedialog.askdirectory(parent=self.window, title="Select parent for new output folder",
                                           initialdir=str(self.parent if self.parent.is_dir() else _documents()))
        if selected:
            self.parent = Path(selected)
            self._new_folder()

    def _append(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        count = int(self.log.index("end-1c").split(".")[0])
        if count > 1500:
            self.log.delete("1.0", f"{count - 1400}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _busy(self, busy):
        for control in self.controls:
            control.configure(state="disabled" if busy else "normal")
        self.cancel.configure(state="normal" if busy else "disabled")
        self.open.configure(state="normal" if self.last_result and not busy else "disabled")
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _start(self, mode):
        if self.stop is not None:
            return
        self._default_destination()
        try:
            source, out = _inputs(self.source.get(), self.destination.get(), mode)
        except (OSError, ValueError) as exc:
            self.status.configure(text="Check the selected paths", fg="#9e3422")
            self._append(str(exc))
            return
        self.mode, self.out = mode, out
        self.stop = threading.Event()
        self._busy(True)
        text = {"plan": "Reading demo", "test": "Running quick test", "full": "Exporting views"}[mode]
        self.status.configure(text=text, fg=INK)
        self.details.configure(text=source.name)
        self._append(f"{text}  ·  {source.name}")
        threading.Thread(target=_execute, daemon=True, args=(
            source, out, mode, self.rays.get(), self.stop, self.events,
        )).start()

    def _poll(self):
        for _ in range(100):
            try:
                kind, data = self.events.get_nowait()
            except Empty:
                break
            if kind == "log":
                self._append(data)
                continue
            self.stop = None
            if kind == "done":
                success = data.get("complete", True)
                text = {"plan": "Plan ready", "test": "Quick test finished", "full": "Export finished"}[self.mode]
                self.status.configure(text=text if success else "Partial results", fg=ACCENT if success else "#9e3422")
                summary = _summary(self.mode, data)
                self.details.configure(text=summary)
                self._append(summary or text)
                if self.mode != "plan" and self.out.is_dir():
                    self.last_result = self.out
                    self._append(f"Saved in {self.out}")
            elif kind == "cancelled":
                self.status.configure(text="Cancelled", fg=MUTED)
                self._append("Cancelled")
            else:
                self.status.configure(text="Could not finish", fg="#9e3422")
                self._append(data)
            if self.mode != "plan" and self.out.exists():
                self.parent = self.out.parent
                self._new_folder()
            self._busy(False)
        self.window.after(90, self._poll)

    def _cancel(self):
        if self.stop is not None:
            self.stop.set()
            self.cancel.configure(state="disabled")
            self.status.configure(text="Cancelling…", fg=MUTED)

    def _close(self):
        if self.stop is not None:
            self.stop.set()
        self.window.destroy()

    def _open(self):
        try:
            if self.last_result and self.last_result.is_dir():
                os.startfile(str(self.last_result))
            else:
                self._append("The last output folder is no longer available.")
        except OSError as exc:
            self._append(str(exc))


def main():
    window = tk.Tk()
    _Window(window)
    window.mainloop()


if __name__ == "__main__":
    main()
