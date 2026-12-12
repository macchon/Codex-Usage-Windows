"""使用量メーターの表示色とリセット時計。"""


import math


def remaining_color(remaining, *, tray=False):
    """画面の文字色、または通知領域の明るい背景色を返す。"""
    if remaining is None:
        return "#c5cdd8" if tray else "#565d67"
    if remaining < 20:
        return "#ff7d83" if tray else "#ad2528"
    if remaining < 50:
        return "#ffdb58" if tray else "#875600"
    return "#61e99e" if tray else "#187046"


def draw_reset_clock(canvas, duration, reset, now):
    """12時から時計回りに経過し、青い扇形がリセットまでの残り時間を示す。"""
    size = int(canvas.cget("width"))
    degrees = None
    if reset is not None:
        fraction = (reset - now) / (duration * 60)
        degrees = round(360 * min(1, max(0, fraction)), 1)
    state = (size, degrees)
    if getattr(canvas, "_dial_state", None) == state:
        return
    canvas._dial_state = state
    canvas.delete("all")
    center = size / 2
    radius = center - 2
    bounds = (2, 2, size - 2, size - 2)
    ink = "#204970" if degrees else "#788593"
    canvas.create_oval(*bounds, fill="#f8fafc", outline="")
    if degrees == 360:
        # Tk treats a full 360° arc as empty.
        canvas.create_oval(*bounds, fill="#74baff", outline="", tags="time_left")
    elif degrees:
        canvas.create_arc(*bounds, start=90, extent=degrees, style="pieslice",
                          fill="#74baff", outline="", tags="time_left")
    canvas.create_oval(*bounds, outline=ink, width=2 if size >= 48 else 1)
    if degrees is None:
        canvas.create_line(center - radius*.38, center, center + radius*.38, center,
                           fill=ink, width=2)
        return

    def point(angle, scale):
        return (center + radius * scale * math.sin(angle),
                center - radius * scale * math.cos(angle))

    for index in range(0, 12, 1 if size >= 30 else 3):
        angle = index * math.pi / 6
        major = index % 3 == 0
        canvas.create_line(*point(angle, .79 if major else .88), *point(angle, .97),
                           fill=ink, width=2 if major and size >= 48 else 1)
    hand = -math.radians(degrees)
    canvas.create_line(center, center, *point(hand, .85), fill=ink,
                       width=2 if size >= 30 else 1, tags="hand")
    dot = max(1.5, size * .045)
    canvas.create_oval(center-dot, center-dot, center+dot, center+dot, fill=ink, outline="")
