#!/usr/bin/env python3
"""Pictures for the emails: a morning snow chart and one small card per alert.

Called by alerts.py. All sizes below are in email pixels (600 wide); drawn at 4x and saved at 2x so they stay
sharp on phones. Needs Pillow. Uses the Inter font when installed (apt package fonts-inter), else DejaVu.
"""
import glob
from datetime import date
from PIL import Image, ImageDraw, ImageFont

SS, OUT = 4, 2
BG, INK, MUTED, RULE = "#ffffff", "#15261f", "#5a6b64", "#dfe6e2"
BAND, BAND_SUB = "#173a2e", "#bcd3c8"
NIGHT, DAY = "#1f5fa8", "#2f9e8a"      # checked for color blindness and contrast on white
STORM = "#b4530a"


def _font_path(bold):
    names = ["Inter-Bold.otf", "Inter-Bold.ttf"] if bold else ["Inter-Regular.otf", "Inter-Regular.ttf"]
    names.append("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
    for n in names:
        hit = glob.glob(f"/usr/share/fonts/**/{n}", recursive=True)
        if hit:
            return hit[0]
    return None


PATHS = {b: _font_path(b) for b in (True, False)}


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.im = Image.new("RGB", (w * SS, round(h * SS)), BG)
        self.d = ImageDraw.Draw(self.im)

    def font(self, size, bold):
        return ImageFont.truetype(PATHS[bold], round(size * SS)) if PATHS[bold] else ImageFont.load_default(size * SS)

    def text(self, x, y, s, size=13, bold=False, fill=INK, anchor="lm", maxw=None):
        while maxw and self.font(size, bold).getlength(s) > maxw * SS and size > 8:
            size -= 0.5
        self.d.text((x * SS, y * SS), s, font=self.font(size, bold), fill=fill, anchor=anchor)

    def rect(self, x0, y0, x1, y1, fill, r=0, corners=(True,) * 4):
        if x1 - x0 < 0.25 or y1 - y0 < 0.25:
            return
        r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
        self.d.rounded_rectangle([round(v * SS) for v in (x0, y0, x1, y1)], r * SS, fill=fill, corners=corners)

    def save(self, path):
        self.im.resize((self.w * OUT, round(self.h * OUT)), Image.LANCZOS).save(path, optimize=True)


def _in(x):
    x = x or 0
    return '<1"' if 0.05 <= x < 1 else f'{round(x)}"'


def _day(s):
    return date.fromisoformat(s).strftime("%a")


def _columns(c, x, base, w, height, days, top, color, barw=16):
    """One small column chart: snow per day, value on the cap, day under the baseline."""
    step = w / len(days)
    c.d.line([x * SS, base * SS, (x + w) * SS, base * SS], fill=RULE, width=SS)
    for i, d in enumerate(days):
        cx, v = x + step * (i + 0.5), d.get("snow") or 0
        h = height * v / top
        c.rect(cx - barw / 2, base - h, cx + barw / 2, base, color, 4, (True, True, False, False))
        c.text(cx, base - h - 8, _in(v), 11, v >= 1, INK if v >= 0.05 else MUTED, "mm")
        c.text(cx, base + 11, _day(d["date"]), 10, fill=MUTED, anchor="mm")


def daily_png(path, title_date, best, groups, favorites, last_run=None):
    """groups: [(title, [(resort, day), ...])]; favorites: resorts for the 5-day panels."""
    rows = sum(len(g[1]) for g in groups)
    fav = favorites[:3]
    bar = 30 if last_run else 0
    c = Canvas(600, 76 + bar + 34 + len(groups) * 32 + rows * 26 + (166 if fav else 0) + 14)
    c.rect(0, 0, 600, 76, BAND)
    c.text(24, 28, "Where to ski today", 21, True, "#ffffff")
    c.text(24, 53, title_date, 13, fill=BAND_SUB)
    c.text(576, 26, "Top pick", 12, fill=BAND_SUB, anchor="rm")
    c.text(576, 49, best, 18, True, "#ffffff", "rm", 250)
    if last_run:
        c.rect(0, 76, 600, 76 + bar, "#e3efe9")
        c.text(24, 76 + bar / 2, f"Forecast last run: {last_run}", 13, True)
    y = 96 + bar
    c.rect(24, y - 5, 34, y + 5, NIGHT, 2)
    c.text(40, y, "Overnight snow", 11, fill=MUTED)
    c.rect(140, y - 5, 150, y + 5, DAY, 2)
    c.text(156, y, "Today's snow", 11, fill=MUTED)
    c.text(462, y, "Rain risk", 11, fill=MUTED, anchor="rm")
    c.text(526, y, "Gusts", 11, fill=MUTED, anchor="rm")
    c.text(576, y, "High", 11, fill=MUTED, anchor="rm")
    y = 110 + bar
    x0, xmax = 182, 366
    top = max([(d.get("overnight") or 0) + (d.get("day") or 0) for g in groups for _, d in g[1]] + [6])
    for title, part in groups:
        c.text(24, y + 17, title, 12, True)
        c.d.line([24 * SS, (y + 29) * SS, 576 * SS, (y + 29) * SS], fill=RULE, width=SS)
        y += 32
        for r, d in part:
            m = y + 13
            on, dy = max(d.get("overnight") or 0, 0), max(d.get("day") or 0, 0)
            k = (xmax - x0) / top
            c.text(24, m, r["name"], 13, maxw=150)
            a, b = x0 + on * k, x0 + (on + dy) * k
            has_day = (b - a) > 3
            c.rect(x0, m - 7, a, m + 7, NIGHT, 0 if has_day else 4, (False, True, True, False))
            if has_day:
                c.rect(a + (2 if on * k > 0.5 else 0), m - 7, b, m + 7, DAY, 4, (False, True, True, False))
            c.text(max(b, x0) + 7, m, _in(on + dy), 12, on + dy >= 1, INK if on + dy >= 1 else MUTED)
            if d.get("rain_pop") is not None:
                c.text(462, m, f'{round(d["rain_pop"])}%', 12, d["rain_pop"] >= 30, anchor="rm")
            if d.get("lift_gust") is not None:
                c.text(526, m, f'{round(d["lift_gust"])} mph', 12, fill=INK, anchor="rm")
            if d.get("hi") is not None:
                c.text(576, m, f'{round(d["hi"])}°F', 12, fill=INK, anchor="rm")
            y += 26
    if fav:
        y += 12
        c.text(24, y + 14, "Next 5 days at your favorites, snow per day", 12, True)
        panels = []
        for r in fav:
            ahead = [d for d in r["days"] if d["date"] > r["today"]][:5]
            panels.append((r, ahead))
        t5 = max([d.get("snow") or 0 for _, a in panels for d in a] + [6])
        w = 176
        for i, (r, ahead) in enumerate(panels):
            x = 24 + i * (w + 12)
            c.text(x, y + 38, r["name"], 12, maxw=w)
            if ahead:
                _columns(c, x, y + 128, w, 60, ahead, t5, NIGHT)
    c.save(path)


def alert_png(path, kind, label, resort, detail, last_run=None):
    """One alert: what it is, where, and snow per day for the next three days."""
    c = Canvas(600, 124)
    color = STORM if kind == "storm" else NIGHT
    c.rect(0, 0, 600, 124, "#f5f8f6", 8)
    c.rect(0, 0, 8, 124, color, 4, (True, False, False, True))
    if kind == "storm":
        c.d.polygon([v * SS for v in (24, 38, 33, 22, 42, 38)], fill=color)
        c.text(33, 33, "!", 10, True, "#ffffff", "mm")
    else:
        cx, cy = 33, 30
        for dx, dy in ((0, 9), (7.8, 4.5), (7.8, -4.5)):
            c.d.line([(cx - dx) * SS, (cy - dy) * SS, (cx + dx) * SS, (cy + dy) * SS], fill=color, width=round(2.2 * SS))
    c.text(52, 31, label, 13, True, maxw=300)
    c.text(24, 62, resort["name"], 22, True, maxw=330)
    c.text(24, 86, detail, 13, fill=MUTED, maxw=335)
    if last_run:
        c.text(24, 107, f"Forecast last run: {last_run}", 11, True, maxw=335)
    ahead = [d for d in resort["days"] if d["date"] >= resort["today"]][:3]
    if ahead:
        top = max([d.get("snow") or 0 for d in ahead] + [8])
        c.text(386, 17, "Snow per day", 11, fill=MUTED)
        _columns(c, 380, 98, 200, 54, ahead, top, color, 22)
    c.save(path)
