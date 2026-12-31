"""
send_stars.py  —  e-mails the "Star of the Day" card (every run) and the "Stars of the Week" card (Saturdays).

It does NOT duplicate the ranking logic: it borrows the needed functions straight from dashboard.py
(same folder) so the cards always follow the dashboard's rules.

Environment variables (GitHub Secrets):
  GSPREAD_CREDENTIALS  the Google service-account JSON (same text as gspread.credentials in Streamlit secrets)
  SMTP_EMAIL           Gmail address used to send
  SMTP_PASSWORD        Gmail App Password
  MAIL_TO              where to send the cards (comma separated for several addresses)
Optional:
  JOB_MODE   auto (default: day every run + week on Saturdays) | day | week | both
  DRY_RUN    1 = do not send, write the PNGs and the e-mail text to ./out instead
  WAIT_FOR_DATA_MIN  if yesterday's data is not in the sheet yet, wait (re-checking every 5 min) up to this many minutes (default 0)
  JOB_TODAY  YYYY-MM-DD, pretend today is this date (testing only)
  SHOW_NUMBERS  1 = print score / achievement on the cards (default: names only)
"""
import ast, base64, datetime as _dt, hashlib, html, io, json, os, random, re, smtplib, sys, time, traceback
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
DASHBOARD = Path(os.environ.get("DASHBOARD_FILE", ROOT / "dashboard.py"))

BORROW_FUNCS = [
    "format_sheet_date_val", "parse_drive_link", "normalize_expert_name", "time_to_minutes", "fmt_m",
    "load_data_master", "_load_store_cached", "_load_store", "parse_col_date_header", "parse_sheet_dates",
    "get_roster_stats", "_calc_weighted_rank_metrics", "get_period_adjustments", "resolve_effective_target",
    "apply_new_rank", "_compute_top_performers_snapshot", "_att_today",
]
BORROW_ASSIGNS = ["OFFICIAL_EXPERTS", "EXPERT_ID_MAP", "AGENT_ALIASES", "EXCLUSION_LIST",
                  "run_overrides", "global_settings", "global_target", "global_sla_afr", "global_resp_target", "global_ach_gate"]


# ═════════════════════════ borrow code from the dashboard ═════════════════════════
class _StStub:
    """Just enough of streamlit for the borrowed functions."""
    def __init__(self, secrets):
        self.secrets = secrets
        self.errors = []
    def cache_data(self, *a, **k):
        return a[0] if (len(a) == 1 and callable(a[0]) and not k) else (lambda f: f)
    def error(self, *a, **k):
        self.errors.append(" ".join(str(x) for x in a)); print("DASHBOARD ERROR:", *a, file=sys.stderr)


def load_dashboard(secrets):
    import gspread
    from google.oauth2.service_account import Credentials
    src = DASHBOARD.read_text(encoding="utf-8")
    tree = ast.parse(src)
    funcs, assigns, picked = set(BORROW_FUNCS), set(BORROW_ASSIGNS), []
    found = set()
    for node in tree.body:                       # keep the file's own order
        if isinstance(node, ast.FunctionDef) and node.name in funcs:
            picked.append(node); found.add(node.name)
        elif isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if names & assigns:
                picked.append(node); found |= names & assigns
    missing = (funcs | assigns) - found
    if missing:
        raise RuntimeError("dashboard.py no longer has: " + ", ".join(sorted(missing)))
    st = _StStub(secrets)
    ns = {"pd": pd, "np": np, "re": re, "json": json, "hashlib": hashlib, "html": html, "timedelta": timedelta,
          "_dt": _dt, "st": st, "gspread": gspread, "Credentials": Credentials}
    exec(compile(ast.Module(body=picked, type_ignores=[]), str(DASHBOARD), "exec"), ns)
    return ns, st


# ═════════════════════════ ranking glue (mirrors the dashboard's "Stars of the Week" block) ═════════════════════════
def weekly_stars(ns, frames, today):
    df_raw, df_quality, df_bonus, df_roster, df_out = frames
    cur_sat = today - timedelta(days=(today.weekday() - 5) % 7)       # Saturday of the current week
    wk_from, wk_to = cur_sat - timedelta(days=7), cur_sat - timedelta(days=1)   # last completed Sat -> Fri
    target = ns["resolve_effective_target"](wk_from, wk_to, ns["run_overrides"], ns["global_target"])[0]
    _, allp = ns["_compute_top_performers_snapshot"](df_raw, df_quality, df_bonus, df_roster, df_out,
                                                     ns["run_overrides"], wk_from, wk_to, target, return_all=True)
    top3 = []
    if allp:
        df_w = df_raw[(df_raw["Date Only"] >= wk_from) & (df_raw["Date Only"] <= wk_to) &
                      (df_raw["Assigned By"].isin(ns["OFFICIAL_EXPERTS"]))].copy()
        em = df_w.groupby("Assigned By")["Is Email"].sum().to_dict() if not df_w.empty else {}
        sc = pd.DataFrame({
            "Expert": [s["expert"] for s in allp],
            "Tickets Count": [s["tickets"] for s in allp],
            "Emails Count": [int(em.get(s["expert"], 0)) for s in allp],
            "% Achievement from Target": [f"{s['ach']:.1f}%" for s in allp],
            "Service Quality": [f"{s['qual']:.1f}%" for s in allp],
        })
        sc, _ = ns["apply_new_rank"](sc, df_w)
        if "Rank" in sc.columns:
            cpd = {s["expert"]: s["cpd"] for s in allp}
            for _, r in sc.head(3).iterrows():
                top3.append({"name": r["Expert"], "score": str(r["Rank Score"]),
                             "ach": float(str(r["% Achievement from Target"]).rstrip("%")),
                             "qual": float(str(r["Service Quality"]).rstrip("%")), "cpd": cpd.get(r["Expert"], 0)})
    return wk_from, wk_to, top3


# ═════════════════════════ photos ═════════════════════════
def load_photo(src):
    try:
        src = str(src or "").strip()
        if not src: return None
        if src.startswith("data:image"):
            return Image.open(io.BytesIO(base64.b64decode(src.split(",", 1)[1]))).convert("RGB")
        r = requests.get(src, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
            return Image.open(io.BytesIO(r.content)).convert("RGB")
    except Exception as e:
        print("photo skipped:", type(e).__name__, file=sys.stderr)
    return None


def expert_photo(ns, name, users):
    norm = ns["normalize_expert_name"](name).lower()
    for u in users.values():
        a = ns["normalize_expert_name"](u.get("agent_name") or "").lower()
        d = ns["normalize_expert_name"](u.get("display_name") or "").lower()
        if norm in (a, d) and u.get("photo"):
            return load_photo(u["photo"])
    return None


# ═════════════════════════ card renderer (PIL, same design as the dashboard's share card) ═════════════════════════
W = H = 1080
S = 2                      # supersampling, the final image is scaled back to 1080
GOLD, SILVER, BRONZE = (245, 158, 11), (203, 213, 225), (217, 119, 6)


def _font_path():
    for p in [os.environ.get("FONT_PATH", ""), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
              "/Library/Fonts/Arial Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"]:
        if p and Path(p).exists(): return p
    return None


_FP = _font_path()


def _font(px):
    size = max(8, int(round(px * S)))
    try:
        return ImageFont.truetype(_FP, size) if _FP else ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default(size)


def _fit(d, text, max_w, start, minpx):
    px = start
    while px > minpx and d.textlength(text, font=_font(px)) > max_w * S: px -= 2
    return _font(px), px


def _wrap(d, text, font, max_w, max_lines):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if d.textlength(t, font=font) <= max_w * S or not cur: cur = t
        else: lines.append(cur); cur = w
    if cur: lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]; lines[-1] += "…"
    return lines


def _background():
    n = W * S
    y, x = np.mgrid[0:n, 0:n].astype(np.float32)
    t = (x + y) / (2 * n)
    stops = [(0.0, (11, 29, 77)), (0.55, (23, 64, 184)), (1.0, (14, 165, 233))]
    img = np.zeros((n, n, 3), np.float32)
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        m = (t >= t0) & (t <= t1); k = ((t - t0) / (t1 - t0))[m][:, None]
        img[m] = np.array(c0) * (1 - k) + np.array(c1) * k
    d = np.hypot(x - n / 2, y - n * 0.43)
    a = 0.32 * (1 - np.clip((d - 40 * S) / (n * 0.72 - 40 * S), 0, 1))[..., None]
    img = img * (1 - a) + np.array(GOLD, np.float32) * a
    return Image.fromarray(img.astype(np.uint8)).convert("RGBA")


def _circle_photo(img, r):
    side = min(img.size); sx = (img.width - side) / 2; sy = max(0, (img.height - side) * 0.2)
    return img.crop((int(sx), int(sy), int(sx + side), int(sy + side))).resize((2 * r, 2 * r), Image.LANCZOS)


def _draw_photo(base, photo, cx, cy, r, color, name):
    cx, cy, r = cx * S, cy * S, r * S
    glow = Image.new("RGBA", base.size, (0, 0, 0, 0)); g = ImageDraw.Draw(glow)
    g.ellipse([cx - r - 12 * S, cy - r - 12 * S, cx + r + 12 * S, cy + r + 12 * S], fill=color + (255,))
    halo = glow.filter(ImageFilter.GaussianBlur(14 * S)); base.alpha_composite(halo)
    base.alpha_composite(glow)
    if photo is not None:
        tile = _circle_photo(photo, r).convert("RGBA")
    else:
        tile = Image.new("RGBA", (2 * r, 2 * r)); td = ImageDraw.Draw(tile)
        for i in range(2 * r):                                           # dark diagonal gradient
            c = int(51 - 36 * i / (2 * r)); td.line([(0, i), (2 * r, i)], fill=(c, c + 8, c + 22, 255))
        ini = "".join(w[0].upper() for w in name.split()[:2]); f = _font(r * 0.8 / S)
        td.text((r, r + r * 0.04), ini, font=f, fill=(255, 255, 255, 255), anchor="mm")
    mask = Image.new("L", (2 * r, 2 * r), 0); ImageDraw.Draw(mask).ellipse([0, 0, 2 * r - 1, 2 * r - 1], fill=255)
    base.paste(tile, (int(cx - r), int(cy - r)), mask)
    ImageDraw.Draw(base).ellipse([cx - r - 8 * S, cy - r - 8 * S, cx + r + 8 * S, cy + r + 8 * S], outline=(255, 255, 255, 255), width=8 * S)


def _draw_badge(base, label, cx, cy, r, color):
    cx, cy, r = cx * S, cy * S, r * S
    sh = Image.new("RGBA", base.size, (0, 0, 0, 0)); ImageDraw.Draw(sh).ellipse([cx - r, cy - r + 6 * S, cx + r, cy + r + 6 * S], fill=(0, 0, 0, 100))
    base.alpha_composite(sh.filter(ImageFilter.GaussianBlur(6 * S)))
    d = ImageDraw.Draw(base)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color + (255,), outline=(255, 255, 255, 255), width=5 * S)
    d.text((cx, cy + r * 0.06), str(label), font=_font(r * 1.15 / S), fill=(255, 255, 255, 255), anchor="mm")


def _name_block(base, name, stats, cx, y, max_w, name_px):
    d = ImageDraw.Draw(base)
    font, px = _fit(d, name, max_w, name_px, 26)
    lines = [name] if d.textlength(name, font=font) <= max_w * S else _wrap(d, name, font, max_w, 2)
    lh = px * 1.2
    for i, l in enumerate(lines):
        d.text((cx * S, (y + i * lh) * S), l, font=font, fill=(255, 255, 255, 255), anchor="ms")
    yy = y + (len(lines) - 1) * lh
    if stats:
        f2 = _font(26)
        for i, l in enumerate(_wrap(d, stats, f2, max_w, 2)):
            d.text((cx * S, (yy + 46 + i * 34) * S), l, font=f2, fill=(255, 255, 255, 224), anchor="ms")


def render_card(kind, title, sub, people):
    """people: [{name, photo(PIL|None), stats}]  ->  PNG bytes (1080x1080)"""
    base = _background(); d = ImageDraw.Draw(base)
    rnd = random.Random(7)
    sp = Image.new("RGBA", base.size, (0, 0, 0, 0)); sd = ImageDraw.Draw(sp)
    for _ in range(46):
        x, y, rr = rnd.random() * W * S, rnd.random() * H * S, (2 + rnd.random() * 5) * S
        sd.ellipse([x - rr, y - rr, x + rr, y + rr], fill=(255, 255, 255, int(255 * (0.08 + rnd.random() * 0.2))))
    base.alpha_composite(sp); d = ImageDraw.Draw(base)
    d.text((W / 2 * S, 78 * S), "AL-DAWAA  |  APPROVALS TEAM", font=_font(26), fill=(255, 255, 255, 178), anchor="ms")
    f, _ = _fit(d, title, W - 140, 88, 48)
    d.text((W / 2 * S, 184 * S), title, font=f, fill=(251, 191, 36, 255), anchor="ms")
    fs = _font(34); sw = d.textlength(sub, font=fs) / S + 64
    pill = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(pill).rounded_rectangle([(W / 2 - sw / 2) * S, 214 * S, (W / 2 + sw / 2) * S, 268 * S], radius=27 * S, fill=(255, 255, 255, 36))
    base.alpha_composite(pill); d = ImageDraw.Draw(base)
    d.text((W / 2 * S, 252 * S), sub, font=fs, fill=(255, 255, 255, 255), anchor="ms")
    colors = [GOLD, SILVER, BRONZE]
    if kind == "day" and people:
        p = people[0]; cx, cy, r = W / 2, 520, 190
        _draw_photo(base, p["photo"], cx, cy, r, GOLD, p["name"]); _draw_badge(base, "\u2605", cx + r * 0.72, cy + r * 0.72, 44, GOLD)
        _name_block(base, p["name"], p.get("stats", ""), cx, 790, W - 160, 72)
    else:
        pos = [(W / 2, 500, 150, 46), (W * 0.17, 560, 112, 34), (W * 0.83, 560, 112, 34)]
        for i, p in enumerate(people[:3]):
            x, y, r, npx = pos[i]
            _draw_photo(base, p["photo"], x, y, r, colors[i], p["name"])
            _draw_badge(base, i + 1, x + r * 0.72, y + r * 0.72, 38 if i == 0 else 30, colors[i])
            _name_block(base, p["name"], p.get("stats", ""), x, y + r + 62, 330 if i == 0 else 280, npx)
    out = base.convert("RGB").resize((W, H), Image.LANCZOS)
    buf = io.BytesIO(); out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ═════════════════════════ e-mail ═════════════════════════
def _page(title, intro, wa_text, table_html, warning=""):
    wa = html.escape(wa_text).replace("\n", "<br>")
    return (
        '<div dir="rtl" style="font-family:Tahoma,Arial,sans-serif;font-size:15px;line-height:1.8;color:#1e293b;max-width:620px;text-align:right">'
        f'<h2 style="margin:0 0 6px">{html.escape(title)}</h2>'
        f'{warning}<p style="margin:0 0 12px">{intro}</p>'
        '<div style="background:#f1f5f9;border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;margin:10px 0">'
        '<b>📋 نص جاهز للواتساب (انسخه مع الصورة):</b><br>'
        f'<div style="margin-top:6px">{wa}</div></div>{table_html}'
        '<p style="color:#64748b;font-size:13px;margin-top:14px">الصورة مرفقة، افتح الإيميل من الموبايل واضغط عليها ثم Share ← جروب الواتساب.</p></div>')


def send_mail(subject, html_body, text_body, attachments):
    msg = EmailMessage()
    sender = os.environ["SMTP_EMAIL"]
    msg["Subject"], msg["From"] = subject, f"Approvals Stars <{sender}>"
    msg["To"] = ", ".join(x.strip() for x in os.environ["MAIL_TO"].split(",") if x.strip())
    msg.set_content(text_body); msg.add_alternative(html_body, subtype="html")
    for fname, png in attachments:
        msg.add_attachment(png, maintype="image", subtype="png", filename=fname)
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as s:
        s.starttls(); s.login(sender, os.environ["SMTP_PASSWORD"]); s.send_message(msg)


def deliver(subject, html_body, text_body, attachments):
    if os.environ.get("DRY_RUN") == "1":
        out = ROOT / "out"; out.mkdir(exist_ok=True)
        for fname, png in attachments: (out / fname).write_bytes(png)
        slug = re.sub(r"[^A-Za-z0-9]+", "_", attachments[0][0]) if attachments else "mail"
        (out / f"{slug}.html").write_text(f"<!-- {subject} -->\n{html_body}", encoding="utf-8")
        print("DRY RUN ->", subject, "|", [a[0] for a in attachments]); return
    send_mail(subject, html_body, text_body, attachments); print("sent ->", subject)


# ═════════════════════════ main ═════════════════════════
def main():
    secrets = {"gspread": {"credentials": os.environ["GSPREAD_CREDENTIALS"]}}
    ns, st = load_dashboard(secrets)
    today = _dt.date.fromisoformat(os.environ["JOB_TODAY"]) if os.environ.get("JOB_TODAY") else ns["_att_today"]()
    wait_total, waited = int(os.environ.get("WAIT_FOR_DATA_MIN") or 0), 0
    while True:                                   # the report import may still be running: re-read the sheet until yesterday is there
        (df_raw, df_roster, df_out, df_quality, df_bonus, _ach, users) = ns["load_data_master"]()
        if st.errors or df_raw.empty or "Date Only" not in df_raw.columns:
            raise RuntimeError("could not load the ticket data: " + "; ".join(st.errors or ["empty data"]))
        newest = df_raw["Date Only"].dropna().max()
        if newest >= today - timedelta(days=1) or waited >= wait_total: break
        print(f"newest data day is {newest}; waiting for the report import ({waited}/{wait_total} min)")
        time.sleep(300); waited += 5
    frames = (df_raw, df_quality, df_bonus, df_roster, df_out)
    mode = os.environ.get("JOB_MODE", "auto").strip().lower()
    do_day = mode in ("auto", "day", "both")
    do_week = mode in ("week", "both") or (mode == "auto" and today.weekday() == 5)
    show = os.environ.get("SHOW_NUMBERS") == "1"
    print(f"today={today} mode={mode} day={do_day} week={do_week}")

    if do_day:
        latest, _ = ns["_compute_top_performers_snapshot"](df_raw, df_quality, df_bonus, df_roster, df_out, ns["run_overrides"],
                                                           today - timedelta(days=7), today, 0.0)
        if not latest:
            print("no data in the last 7 days: day card skipped")
        else:
            day = _dt.date.fromisoformat(latest["day"]); age = (today - day).days
            if age > 2:
                warn = f"⚠️ آخر يوم في الداتا <b>{day}</b> (من {age} أيام). التقرير غالباً ماوصلش، فماتبعتش صورة نجم اليوم."
                deliver(f"⚠️ نجم اليوم: الداتا قديمة (آخر يوم {day})", _page("لم تُرسل صورة نجم اليوم", warn, "", ""), "Data is stale: " + str(day), [])
            else:
                name = latest["expert"]
                stats = f"{latest['tickets']} tickets  |  AFR {latest['afr']}" if show else ""
                png = render_card("day", "STAR OF THE DAY", str(day), [{"name": name, "photo": expert_photo(ns, name, users), "stats": stats}])
                badge = "جودة 100% (من غير أخطاء)" if latest["zero_err"] else "أعلى عدد حالات"
                wa = f"⭐ نجم يوم {day}: {name}\nتسلم إيديك يا بطل، ومكمّلين بنفس الروح 💪"
                table = (f'<table dir="rtl" style="border-collapse:collapse;margin-top:10px"><tr><td style="padding:4px 10px;border:1px solid #e2e8f0">التيكتات</td><td style="padding:4px 10px;border:1px solid #e2e8f0">{latest["tickets"]}</td></tr>'
                         f'<tr><td style="padding:4px 10px;border:1px solid #e2e8f0">AFR</td><td style="padding:4px 10px;border:1px solid #e2e8f0" dir="ltr">{latest["afr"]}</td></tr>'
                         f'<tr><td style="padding:4px 10px;border:1px solid #e2e8f0">السبب</td><td style="padding:4px 10px;border:1px solid #e2e8f0">{badge}</td></tr></table>')
                late = (f'<p style="background:#fef3c7;border:1px solid #f59e0b;border-radius:8px;padding:8px 12px">⚠️ داتا أمس لسه مش في الشيت، فدي صورة آخر يوم متاح ({day}). راجع استيراد التقرير.</p>' if age >= 2 else "")
                deliver(f"⭐ نجم اليوم {day}: {name}", _page(f"⭐ نجم اليوم: {name}", f"نجم يوم <b>{day}</b>. الأرقام دي ليك إنت بس ومش مكتوبة على الصورة.", wa, table, late),
                        wa, [(f"star-of-the-day-{day}.png", png)])

    if do_week:
        wk_from, wk_to, top3 = weekly_stars(ns, frames, today)
        newest = df_raw["Date Only"].dropna().max()
        if newest < wk_to:                                   # the week is not complete in the data yet
            warn = f"⚠️ آخر يوم في الداتا <b>{newest}</b> وأسبوع {wk_from} → {wk_to} لسه ماكملش في الداتا، فماتبعتش صورة نجوم الأسبوع. اتأكد إن تقرير الجمعة وصل."
            deliver(f"⚠️ نجوم الأسبوع: الداتا ناقصة (آخر يوم {newest})", _page("لم تُرسل صورة نجوم الأسبوع", warn, "", ""), "Week data incomplete: " + str(newest), [])
        elif not top3:
            print("no weekly stars computed")
        else:
            people = [{"name": s["name"], "photo": expert_photo(ns, s["name"], users),
                       "stats": (f"Score {s['score']}  |  {s['ach']:.0f}%  |  {s['cpd']}/day" if show else "")} for s in top3]
            png = render_card("week", "STARS OF THE WEEK", f"{wk_from}  →  {wk_to}", people)
            medals = ["🥇", "🥈", "🥉"]
            wa = f"🏆 أبطال الأسبوع ({wk_from} → {wk_to})\n\n" + "\n".join(f"{medals[i]} {s['name']}" for i, s in enumerate(top3)) + "\n\nتسلم إيديكم يا أبطال، ومكمّلين بنفس الروح 💪"
            rows = "".join(f'<tr><td style="padding:4px 10px;border:1px solid #e2e8f0">{medals[i]} {html.escape(s["name"])}</td><td style="padding:4px 10px;border:1px solid #e2e8f0" dir="ltr">Score {s["score"]} | Ach {s["ach"]:.0f}% | Quality {s["qual"]:.1f}% | {s["cpd"]}/day</td></tr>' for i, s in enumerate(top3))
            deliver(f"🌟 نجوم الأسبوع ({wk_from} → {wk_to})", _page("🌟 نجوم الأسبوع اللي فات", f"الفترة من <b>{wk_from}</b> إلى <b>{wk_to}</b> (سبت ← جمعة)، بنفس ترتيب الـ Scorecard.", wa,
                    f'<table dir="rtl" style="border-collapse:collapse;margin-top:10px">{rows}</table>'), wa, [(f"stars-of-the-week-{wk_to}.png", png)])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        err = traceback.format_exc()
        print(err, file=sys.stderr)
        try:
            if os.environ.get("DRY_RUN") != "1" and os.environ.get("SMTP_EMAIL"):
                send_mail("⚠️ فشل إرسال نجوم اليوم/الأسبوع", f"<pre dir='ltr'>{html.escape(err[-1800:])}</pre>", err[-1800:], [])
        except Exception:
            pass
        sys.exit(1)
