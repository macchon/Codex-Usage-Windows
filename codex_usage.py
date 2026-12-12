import datetime as dt
import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time

from usage_display import draw_reset_clock, remaining_color

WINDOWS = {300: "5時間枠", 10080: "週間枠"}
MODES = ("標準", "小", "最小")
DEFAULT_INTERVAL = 300
MAX_INTERVAL = 86400
TRAY_CHECK_INTERVAL = 5
TRAY_RECOVERY_TIMEOUT = 15
SETTINGS = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Codex-Usage-Windows" / "settings.json"


def load_settings():
    """保存済みの表示モード、更新間隔、最前面表示設定を読み込む。"""
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
        mode = data["mode"]
        interval = data.get("interval_seconds")
        if "interval_seconds" not in data:
            legacy_minutes = data.get("interval")
            if type(legacy_minutes) is int:
                interval = legacy_minutes * 60
        if mode in MODES and type(interval) is int and 1 <= interval <= MAX_INTERVAL:
            return mode, interval, data.get("always_on_top") is True
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "標準", DEFAULT_INTERVAL, False

def codex_path():
    if os.name == "nt":
        # Prefer an executable; the official npm shim is also supported.
        result = next((str(candidate)
                       for folder in os.get_exec_path() if os.path.isabs(folder)
                       for basename in ("codex.exe", "codex.cmd")
                       if (candidate := Path(folder) / basename).is_file()), None)
    else:
        result = shutil.which("codex")
    if not result:
        raise RuntimeError("Codex CLIが見つかりません。READMEの導入手順を確認してください。")
    return os.path.abspath(result)

def usage(codex=None):
    app = Path(codex or codex_path())
    args = [str(app), "app-server", "--listen", "stdio://"]
    if os.name == "nt" and app.suffix.lower() == ".cmd":
        # Invoke only the resolved Codex shim, with constant arguments.
        args = [str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"),
                "/d", "/c", "codex.cmd", *args[1:]]
        cwd = str(app.parent)
    else:
        cwd = str(Path.home())
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                         errors="replace", cwd=cwd,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lines = queue.Queue()
    def pump():
        try:
            for line in p.stdout:
                lines.put(line)
        finally:
            lines.put(None)
    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + 20
        def send(method, ident=None, params=None):
            msg = {"method": method}
            if ident is not None:
                msg["id"] = ident
            if params is not None:
                msg["params"] = params
            p.stdin.write(json.dumps(msg) + "\n")
            p.stdin.flush()
        def reply(ident):
            while time.monotonic() < deadline:
                try:
                    line = lines.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if line is None:
                    raise RuntimeError("Codex CLIが応答前に終了しました。CLIの更新とログインを確認してください。")
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict) or msg.get("id") != ident:
                    continue
                if "error" in msg:
                    err = msg["error"]
                    code = err.get("code") if isinstance(err, dict) else None
                    suffix = f" (RPC {code})" if type(code) is int else ""
                    raise RuntimeError("使用量を取得できません。Codex CLIでChatGPTにログインしているか確認してください。" + suffix)
                if not isinstance(msg.get("result"), dict):
                    raise RuntimeError("Codex CLIから不明な応答が返りました。")
                return msg["result"]
            raise RuntimeError("20秒以内に応答がありませんでした。接続を確認して再更新してください。")
        send("initialize", 1, {"clientInfo": {"name": "codex_usage_meter",
             "title": "Codex Usage Meter", "version": "1.0.0"}})
        reply(1)
        send("initialized")
        send("account/rateLimits/read", 2)
        return parse_windows(reply(2))
    except BrokenPipeError:
        raise RuntimeError("Codex CLIに接続できません。CLIの更新とログインを確認してください。") from None
    finally:
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=0.4)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=2)
        reader.join(timeout=1)
        p.stdout.close()

def parse_windows(result):
    groups = result.get("rateLimitsByLimitId")
    main = groups.get("codex") if isinstance(groups, dict) else None
    if not isinstance(main, dict):
        main = result.get("rateLimits")
        if not isinstance(main, dict) or main.get("limitId") not in (None, "codex"):
            main = {}
    windows = {}
    for key in ("primary", "secondary"):
        item = main.get(key)
        if not isinstance(item, dict):
            continue
        mins, used, reset = (item.get(k) for k in ("windowDurationMins", "usedPercent", "resetsAt"))
        if type(mins) is not int or mins not in WINDOWS or type(used) is not int or used < 0:
            continue
        if type(reset) is not int or not (0 < reset < 253402214400):
            reset = None
        windows[mins] = (max(0, 100 - used), reset)
    if not windows:
        raise RuntimeError("5時間枠・週間枠のデータが返りませんでした。公式の使用量画面も確認してください。")
    return windows

def reset_label(epoch, now):
    if epoch is None:
        return "リセット：時刻情報なし"
    reset = dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).astimezone()
    date = reset.strftime("%m/%d %H:%M")
    seconds = epoch - now
    if seconds <= 0:
        return f"リセット：{date}（予定時刻経過、再更新してください）"
    minutes = math.ceil(seconds / 60)
    days, remainder = divmod(minutes, 1440)
    hours, minutes = divmod(remainder, 60)
    days_text = f"{days}日 " if days else ""
    return f"リセット：{date}（あと {days_text}{hours}時間{minutes:02d}分）"

def main():
    import tkinter as tk
    from tkinter import messagebox, ttk
    import webbrowser

    mode, interval, always_on_top = load_settings()
    root = tk.Tk()
    root.title("Codex 使用量")
    root.attributes("-topmost", always_on_top)
    outer = ttk.Frame(root, padding=16)
    outer.grid(sticky="nsew")
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)
    outer.columnconfigure(0, weight=1)
    heading = ttk.Label(outer, text="Codex 使用量", font=("Yu Gothic UI", 17, "bold"))
    heading.grid(row=0, sticky="w")
    battery_states = {}

    def draw_battery(canvas, remaining):
        width = int(canvas.cget("width"))
        state = (width, remaining)
        if battery_states.get(canvas) == state:
            return
        battery_states[canvas] = state
        canvas.delete("all")
        outline = remaining_color(remaining)
        fill = remaining_color(remaining, tray=True)
        canvas.create_rectangle(width - 5, 5, width - 1, 11, fill=outline, width=0, tags="terminal")
        canvas.create_rectangle(1, 1, width - 5, 15, outline=outline, fill="#ffffff", width=2, tags="case")
        gap = 2
        capacity = (width - 11 - 4 * gap) / 5
        segments = (remaining or 0) / 20
        for index in range(5):
            start = 4 + index * (capacity + gap)
            canvas.create_rectangle(start, 4, start + capacity, 12, fill="#e7eaee", width=0, tags="empty")
            level = min(1, max(0, segments - index))
            if level:
                canvas.create_rectangle(start, 4, start + capacity * level, 12, fill=fill, width=0, tags="charge")

    surface = ttk.Style(root).lookup("TFrame", "background") or root.cget("background")
    def make_clock(parent, size):
        """残り時間用の文字盤を、周囲と同じ背景色で作る。"""
        return tk.Canvas(parent, width=size, height=size, background=surface, highlightthickness=0)

    widgets = {}
    for row, (duration, name) in enumerate(WINDOWS.items(), 1):
        card = ttk.LabelFrame(outer, text=name, padding=(12, 5))
        card.grid(row=row, column=0, columnspan=2, sticky="ew", pady=4)
        card.columnconfigure(2, weight=1)
        val = ttk.Label(card, text="残り —", font=("Yu Gothic UI", 13, "bold"))
        val.grid(sticky="w")
        battery = tk.Canvas(card, width=104, height=17, background=surface, highlightthickness=0)
        battery.grid(sticky="w", pady=3)
        timer = ttk.Label(card, text="リセット：—")
        timer.grid(sticky="w")
        widgets[duration] = card, val, battery, timer, make_clock(card, 70)
    status = ttk.Label(outer, text="未取得", wraplength=435)
    status.grid(row=3, column=0, columnspan=2, sticky="w", pady=5)
    compact = ttk.Frame(outer)
    compact.grid(row=0, column=0, sticky="w", padx=(0, 8))
    compact_values = {}
    for mins, name in WINDOWS.items():
        label = ttk.Label(compact, text=f"{name} —", font=("Yu Gothic UI", 10, "bold"))
        label.pack(side="left", padx=(0, 3))
        battery = tk.Canvas(compact, width=42, height=17, background=surface, highlightthickness=0)
        battery.pack(side="left", padx=(0, 4))
        clock = make_clock(compact, 22)
        clock.pack(side="left", padx=(0, 8))
        compact_values[mins] = label, battery, clock
    compact_status = ttk.Label(compact)
    compact_status.pack(side="left")
    controls = ttk.Frame(outer)
    out = queue.Queue()
    data = {}
    previous_remaining = {}
    busy = False
    next_refresh = None
    last_success = None
    last_error = None
    tray = None
    in_tray = False
    next_tray_check = 0
    tray_unavailable_since = None
    dialog = None
    recovery_popup = None

    def notify_recovery(changes):
        nonlocal recovery_popup
        title = "Codex 使用量が回復しました"
        text = "\n".join(changes)
        if in_tray and tray.notify_recovery(title, text):
            return
        if recovery_popup is not None and recovery_popup.winfo_exists():
            recovery_popup.destroy()
        popup = recovery_popup = tk.Toplevel(root)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        content = ttk.Frame(popup, padding=12, relief="solid")
        content.pack()
        ttk.Label(content, text=title, font=("Yu Gothic UI", 10, "bold")).pack(anchor="w")
        ttk.Label(content, text=text).pack(anchor="w", pady=(4, 0))
        popup.update_idletasks()
        x = max(0, popup.winfo_screenwidth() - popup.winfo_reqwidth() - 20)
        y = max(0, popup.winfo_screenheight() - popup.winfo_reqheight() - 75)
        popup.geometry(f"+{x}+{y}")
        popup.deiconify()
        popup.bind("<Button-1>", lambda _: popup.destroy())
        popup.after(7000, popup.destroy)

    def schedule():
        nonlocal next_refresh
        if next_refresh is not None:
            root.after_cancel(next_refresh)
        next_refresh = root.after(interval * 1000, auto_refresh)

    def auto_refresh():
        nonlocal next_refresh
        next_refresh = None
        refresh()

    def tray_display():
        five_hours = data[300][0] if 300 in data else None
        week = data[10080][0] if 10080 in data else None
        parts = [f"{label}{value}%" if value is not None else f"{label}—"
                 for label, value in (("5h", five_hours), ("wk", week))]
        update = f"最終取得 {last_success:%m/%d %H:%M}" if last_success else "未取得"
        state = "取得中" if busy else "更新失敗" if last_error else f"{interval}秒間隔"
        text = "  ".join(parts) + f"\n{update}｜{state}"
        return five_hours, week, text

    def render_tray():
        nonlocal next_tray_check, tray_unavailable_since
        if not in_tray:
            return
        now = time.monotonic()
        next_tray_check = now + TRAY_CHECK_INTERVAL
        if tray.show(*tray_display()):
            tray_unavailable_since = None
        elif tray_unavailable_since is None:
            tray_unavailable_since = now
        elif now - tray_unavailable_since >= TRAY_RECOVERY_TIMEOUT:
            restore()
            messagebox.showwarning(
                "タスクトレイ", "通知領域のアイコンを復旧できなかったため、使用量の画面を表示しました。", parent=root
            )

    def render():
        now = time.time()
        for mins, (_, label, battery, timer, clock) in widgets.items():
            item = data.get(mins)
            remaining = item[0] if item else None
            color = remaining_color(remaining)
            value = f"{remaining}%" if item else "—"
            label.configure(text=f"残り {value}", foreground=color)
            draw_battery(battery, remaining)
            compact_label, compact_battery, compact_clock = compact_values[mins]
            dial = compact_clock if mode == "最小" else clock
            draw_reset_clock(dial, mins, item[1] if item else None, now)
            compact_label.configure(text=f"{WINDOWS[mins]} {value}", foreground=color)
            draw_battery(compact_battery, remaining)
            if not item:
                reset = "リセット：—"
            elif mode == "小" and item[1] is not None:
                local = dt.datetime.fromtimestamp(item[1], tz=dt.timezone.utc).astimezone()
                reset = f"リセット {local:%m/%d %H:%M}" + ("（経過）" if item[1] <= now else "")
            else:
                reset = reset_label(item[1], now)
            timer.configure(text=reset)
        compact_status.configure(text="更新中" if busy else "更新失敗" if last_error else "")

    def refresh():
        nonlocal busy, next_refresh
        if busy:
            return
        if next_refresh is not None:
            root.after_cancel(next_refresh)
            next_refresh = None
        busy = True
        button.state(["disabled"])
        status.configure(text="取得中…")
        render_tray()
        def work():
            try:
                out.put((usage(), None))
            except RuntimeError as e:
                out.put((None, str(e)))
            except Exception:
                out.put((None, "Codex CLIを起動または読み取りできませんでした。READMEを確認してください。"))
        threading.Thread(target=work, daemon=True).start()
    def tick():
        nonlocal data, busy, last_success, last_error
        try:
            result, error = out.get_nowait()
        except queue.Empty:
            pass
        else:
            busy = False
            last_error = error
            changes = []
            if result is not None:
                for mins, (remaining, _) in result.items():
                    previous_value = previous_remaining.get(mins)
                    if previous_value is not None and remaining > previous_value:
                        changes.append(f"{WINDOWS[mins]}  {previous_value}% → {remaining}%")
                    previous_remaining[mins] = remaining
                data = result
                last_success = dt.datetime.now()
            button.state(["!disabled"])
            previous = f"最終取得 {last_success:%m/%d %H:%M:%S}" if last_success else "未取得"
            status.configure(text=f"{previous}｜{error}" if error else f"{previous}｜{interval}秒間隔")
            schedule()
            render_tray()
            if changes:
                notify_recovery(changes)
        render()
        root.after(250, tick)
        if tray:
            tray.poll()
        if in_tray and time.monotonic() >= next_tray_check:
            render_tray()

    def layout():
        standard = mode == "標準"
        minimum = mode == "最小"
        outer.configure(padding=16 if standard else 7)
        slots = (heading, status, compact, *(entry[0] for entry in widgets.values()))
        for widget in slots:
            widget.grid_remove()
        if standard:
            heading.grid()
        if minimum:
            compact.grid()
        else:
            status.configure(wraplength=435 if standard else 300)
            status.grid()
            for card, val, battery, timer, clock in widgets.values():
                card.configure(padding=(12, 5) if standard else (6, 1))
                card.grid(pady=4 if standard else 1)
                val.configure(font=("Yu Gothic UI", 13 if standard else 10, "bold"))
                val.grid(row=0, column=0, sticky="w")
                size = 70 if standard else 30
                clock.configure(width=size, height=size)
                clock.grid(row=0, column=3, rowspan=3 if standard else 1,
                           sticky="e", padx=(10 if standard else 6, 0))
                if standard:
                    battery.configure(width=104)
                    battery.grid(row=1, column=0, columnspan=3, sticky="w", padx=0, pady=3)
                    timer.grid(row=2, column=0, columnspan=3, sticky="w", padx=0)
                else:
                    battery.configure(width=57)
                    battery.grid(row=0, column=1, columnspan=1, sticky="w", padx=(5, 0), pady=0)
                    timer.grid(row=0, column=2, columnspan=1, sticky="e", padx=(6, 0))
        controls.grid(row=0 if minimum else 4, column=1 if minimum else 0,
                      sticky="e" if minimum else "ew")
        if standard:
            official.pack(side="right", padx=(5, 0))
        else:
            official.pack_forget()
        root.minsize(1, 1)
        root.geometry("")
        root.update_idletasks()
        root.minsize(max(root.winfo_reqwidth(), 480 if standard else 0), root.winfo_reqheight())
        render()

    def restore():
        nonlocal in_tray, tray_unavailable_since
        in_tray = False
        tray_unavailable_since = None
        root.deiconify()
        root.lift()
        if tray:
            tray.hide()

    def hide_to_tray():
        nonlocal tray, in_tray, next_tray_check, tray_unavailable_since
        try:
            if tray is None:
                from windows_tray import TrayIcon
                tray = TrayIcon(root, restore, refresh, show_settings, quit_app)
            if not tray.show(*tray_display()):
                tray.hide()
                raise OSError("通知領域へアイコンを登録できませんでした。")
        except OSError as exc:
            messagebox.showerror("タスクトレイ", str(exc), parent=root)
            return
        in_tray = True
        tray_unavailable_since = None
        next_tray_check = time.monotonic() + TRAY_CHECK_INTERVAL
        root.withdraw()

    def quit_app():
        if tray:
            tray.close()
        root.destroy()

    def show_settings():
        nonlocal dialog
        restore()
        if dialog is not None and dialog.winfo_exists():
            dialog.lift()
            return
        dialog = tk.Toplevel(root)
        dialog.title("表示・自動更新設定")
        dialog.transient(root)
        dialog.resizable(False, False)
        settings = ttk.Frame(dialog, padding=12)
        settings.pack()
        chosen = tk.StringVar(value=mode)
        frequency = tk.StringVar(value=str(interval))
        topmost_choice = tk.BooleanVar(value=always_on_top)
        ttk.Label(settings, text="表示モード").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(settings, values=MODES, textvariable=chosen, state="readonly", width=10).grid(
            row=0, column=1, sticky="w")
        ttk.Label(settings, text="自動更新間隔 [秒]").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Spinbox(settings, from_=1, to=MAX_INTERVAL, textvariable=frequency, width=8).grid(row=1, column=1, sticky="w")
        ttk.Label(settings, text=f"1～{MAX_INTERVAL:,}秒").grid(row=2, column=1, sticky="w")
        ttk.Checkbutton(settings, text="常に最前面に表示", variable=topmost_choice).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )

        def save():
            nonlocal mode, interval, always_on_top
            try:
                seconds = int(frequency.get())
                if not 1 <= seconds <= MAX_INTERVAL:
                    raise ValueError
            except ValueError:
                messagebox.showerror("自動更新間隔", f"1～{MAX_INTERVAL:,}秒の整数を入力してください。", parent=dialog)
                return
            mode, interval = chosen.get(), seconds
            always_on_top = topmost_choice.get()
            root.attributes("-topmost", always_on_top)
            try:
                SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                prefs = {"mode": mode, "interval_seconds": interval, "always_on_top": always_on_top}
                SETTINGS.write_text(json.dumps(prefs), encoding="utf-8")
            except OSError:
                messagebox.showwarning("設定", "今回の設定を適用しました。次回起動用の設定を保存できませんでした。", parent=dialog)
            dialog.destroy()
            if not busy:
                schedule()
                if last_success and not last_error:
                    status.configure(text=f"最終取得 {last_success:%m/%d %H:%M:%S}｜{interval}秒間隔")
            layout()

        ttk.Button(settings, text="適用", command=save).grid(row=4, column=1, sticky="e", pady=(8, 0))
        dialog.bind("<Return>", lambda _: save())
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    button = ttk.Button(controls, text="更新", command=refresh, width=5)
    button.pack(side="left", padx=(0, 4))
    ttk.Button(controls, text="設定", command=show_settings, width=5).pack(side="left", padx=(0, 4))
    if os.name == "nt":
        ttk.Button(controls, text="トレイへ", command=hide_to_tray, width=7).pack(side="left")
    official = ttk.Button(controls, text="公式の使用量画面", command=lambda: webbrowser.open(
        "https://chatgpt.com/codex/settings/usage"))
    root.protocol("WM_DELETE_WINDOW", quit_app)
    layout()
    if os.name == "nt":
        from windows_tray import TrayIcon
        try:
            tray = TrayIcon(root, restore, refresh, show_settings, quit_app)
        except OSError:
            # A later explicit attempt to move to the tray can retry initialization.
            pass
    root.after(50, refresh)
    tick()
    root.mainloop()

if __name__ == "__main__":
    if os.name == "nt":
        from windows_tray import run_single_instance
        run_single_instance(main)
    else:
        main()
