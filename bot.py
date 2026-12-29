import io, json, os, re, time, hashlib, logging
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
GROUP = os.environ.get("GROUP", "")
CITY = os.environ["CITY"]
STREET = os.environ["STREET"]
HOUSE = os.environ["HOUSE"]
INTERVAL = 20 * 60
URL = "https://www.dtek-oem.com.ua/ua/shutdowns"
STATE_FILE = "state.json"
FETCH_ATTEMPTS = 6

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")


def resolve_group(page):
    text = page.evaluate("""async ([city, street]) => {
        const token = document.querySelector('meta[name="csrf-token"]')?.content || '';
        const body = new URLSearchParams();
        body.append('method', 'getHomeNum');
        body.append('data[0][name]', 'city');   body.append('data[0][value]', city);
        body.append('data[1][name]', 'street'); body.append('data[1][value]', street);
        const r = await fetch('/ua/ajax', {method: 'POST', body,
            headers: {'X-Requested-With': 'XMLHttpRequest', 'X-CSRF-Token': token}});
        return await r.text();
    }""", [CITY, STREET])
    try:
        res = json.loads(text)
    except ValueError:
        raise RuntimeError("сайт вернул не JSON при определении группы")
    house = (res.get("data") or {}).get(HOUSE)
    if not house or not house.get("sub_type_reason"):
        raise RuntimeError("Не удалось определить группу по адресу из секретов CITY/STREET/HOUSE. "
                           f"Ответ сайта: {str(res)[:300]}")
    return house["sub_type_reason"][0]


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def fetch_once(known_group):
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True,
                                    args=["--disable-blink-features=AutomationControlled"])
        try:
            context = browser.new_context(locale="uk-UA", user_agent=UA, viewport={"width": 1366, "height": 900})
            page = context.new_page()
            page.goto(URL, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_function("typeof DisconSchedule !== 'undefined' && !!DisconSchedule.fact", timeout=45000)
            except Exception:
                pass
            html = page.content()
            title = page.title()
            obj = page.evaluate("typeof DisconSchedule !== 'undefined' ? DisconSchedule.fact : null")
            if not obj:
                head = re.sub(r"\s+", " ", html[:300])
                raise RuntimeError(f"DisconSchedule.fact не найден (размер страницы {len(html)}, "
                                   f"заголовок {title!r}, начало: {head})")
            group = known_group or resolve_group(page)
        finally:
            browser.close()
    return obj, group


def fetch_fact(known_group):
    last = None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            return fetch_once(known_group)
        except Exception as e:
            last = e
            logging.warning("попытка %d из %d не удалась: %s", attempt + 1, FETCH_ATTEMPTS, e)
            if attempt < FETCH_ATTEMPTS - 1:
                time.sleep(15 * (attempt + 1))
    raise last


FONT_BOLD = ["/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arial.ttf"]
FONT_REG = ["/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf"]


def font(size, bold=False):
    for path in (FONT_BOLD if bold else FONT_REG):
        try:
            return ImageFont.truetype(path, int(size))
        except OSError:
            pass
    return ImageFont.load_default()


NAVY, GRAY, BORDER = "#1b2540", "#d3d3d3", "#c6c6c6"
BOLT = [(7, 2), (7, 13), (10, 13), (10, 22), (17, 10), (13, 10), (17, 2)]


def draw_bolt(d, cx, cy, size, fill, crossed):
    k = size / 24
    pts = [(cx + (x - 12) * k, cy + (y - 12) * k) for x, y in BOLT]
    d.polygon(pts, fill=fill)
    if crossed:
        p1, p2 = (cx - 9 * k, cy - 10 * k), (cx + 9 * k, cy + 10 * k)
        d.line([p1, p2], fill="white", width=int(4.6 * k))
        d.line([p1, p2], fill=fill, width=int(2.1 * k))


HALVES = {"yes": ("on", "on"), "no": ("off", "off"), "first": ("off", "on"), "second": ("on", "off"),
          "maybe": ("maybe", "maybe"), "mfirst": ("maybe", "on"), "msecond": ("on", "maybe")}
FILLS = {"off": GRAY, "maybe": "#f4e7a9", "add": "#8ec1f5", "rem": "#f2a0a0"}


def slot_halves(day_slots, hour):
    return HALVES.get(day_slots.get(str(hour + 1), "yes"), ("on", "on"))


def diff_halves(new, old):
    out = []
    for n, o in zip(new, old):
        n_out, o_out = n in ("off", "maybe"), o in ("off", "maybe")
        out.append("add" if n_out and not o_out else "rem" if o_out and not n_out else n)
    return tuple(out)


def make_cell(top, bottom, w, h, S):

    def layer(kind, partial):
        im = Image.new("RGB", (w, h), FILLS.get(kind, "white"))
        d = ImageDraw.Draw(im)
        if kind == "on":
            if partial:
                draw_bolt(d, w / 2, h / 2, 72 * S, "#f7d340", False)
        else:
            draw_bolt(d, w / 2, h / 2, 72 * S, NAVY, True)
        return im

    partial = top != bottom
    out = layer(top, partial)
    if partial:
        out.paste(layer(bottom, True).crop((0, h // 2, w, h)), (0, h // 2))
    return out


def render(day_slots, upd, prev=None):

    S, W, H = 2, 1331, 1530
    img = Image.new("RGB", (W * S, H * S), "white")
    d = ImageDraw.Draw(img)


    d.ellipse([52 * S, 35 * S, 98 * S, 81 * S], outline="#5d6773", width=4 * S)
    d.text((75 * S, 59 * S), "!", font=font(34 * S, True), fill="#5d6773", anchor="mm")
    line1 = "Дата та час останнього оновлення інформації на графіку:"
    size = 36
    while font(size * S).getlength(line1) > 1190 * S - 130 * S and size > 20:
        size -= 1
    d.text((130 * S, 46 * S), line1, font=font(size * S), fill="#5d6773", anchor="lm")
    d.text((130 * S, 96 * S), upd, font=font(size * S, True), fill="#4b5563", anchor="lm")

    TW, TH, C1, HEAD, ROW, R = 350, 1301, 227, 132, 97.4, 36
    for col, x0 in enumerate((316, 733)):
        y0 = 170
        tl = Image.new("RGB", (TW * S, TH * S), "white")
        td = ImageDraw.Draw(tl)
        for r in range(12):
            h = col * 12 + r
            top, bot = int((HEAD + r * ROW) * S), int((HEAD + (r + 1) * ROW) * S)
            halves = slot_halves(day_slots, h)
            if prev is not None:
                halves = diff_halves(halves, slot_halves(prev, h))
            if halves != ("on", "on"):
                tl.paste(make_cell(halves[0], halves[1], (TW - C1) * S, bot - top, S), (C1 * S, top))
        for r in range(13):
            y = int((HEAD + (r - 1) * ROW) * S) if r else int(HEAD * S)
            td.line([0, y, TW * S, y], fill=BORDER, width=3 * S)
        td.line([C1 * S, 0, C1 * S, TH * S], fill=BORDER, width=3 * S)
        td.text((C1 / 2 * S, HEAD / 2 * S), "Час", font=font(38 * S, True), fill=NAVY, anchor="mm")
        for r in range(12):
            h = col * 12 + r
            cy = (HEAD + (r + 0.5) * ROW) * S
            td.text((C1 / 2 * S, cy), f"{h:02d}-{h + 1:02d}", font=font(40 * S, True), fill=NAVY, anchor="mm")
        mask = Image.new("L", (TW * S, TH * S), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, TW * S - 1, TH * S - 1], R * S, fill=255)
        img.paste(tl, (x0 * S, y0 * S), mask)
        d.rounded_rectangle([x0 * S, y0 * S, (x0 + TW) * S, (y0 + TH) * S], R * S, outline=BORDER, width=3 * S)

    img = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def send_photo(buf, caption):
    global CHAT_ID
    for attempt in range(2):
        buf.seek(0)
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                          data={"chat_id": CHAT_ID, "caption": caption},
                          files={"photo": ("schedule.png", buf)}, timeout=30)
        if r.ok:
            return

        mig = (r.json().get("parameters") or {}).get("migrate_to_chat_id") if r.status_code == 400 else None
        if mig and attempt == 0:
            CHAT_ID = str(mig)
            continue
        raise RuntimeError(f"Telegram {r.status_code}: {r.text[:300]}")


def send_text(text):
    requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                  data={"chat_id": CHAT_ID, "text": text}, timeout=30)


def digest(v):
    return hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()


def unchanged(old_value, new_value):
    if isinstance(old_value, dict):
        return old_value == new_value
    return old_value == digest(new_value)


def check():
    state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    fact, group = fetch_fact(GROUP or state.get("group"))
    days = {ts: groups[group] for ts, groups in fact["data"].items() if group in groups}
    if not days:
        raise RuntimeError(f"Группа {group} не найдена. Есть: {list(next(iter(fact['data'].values())).keys())}")

    num = group.replace("GPV", "")
    upd = fact.get("updateFact") or fact.get("update") or "?"
    old = state.get("days", {})
    new_state = {ts: v for ts, v in old.items() if ts in days}

    def save():
        json.dump({"days": new_state, "group": group}, open(STATE_FILE, "w"))

    for ts in sorted(days, key=int):
        if ts in old and unchanged(old[ts], days[ts]):
            new_state[ts] = days[ts]
            continue
        date = datetime.fromtimestamp(int(ts), ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y")
        prev = old.get(ts) if isinstance(old.get(ts), dict) else None
        if ts in old:
            head = f"Графік на {date} змінився"
            if prev is not None:
                head += "\n🟦 додано відключення\n🟥 прибрано відключення"
        else:
            head = f"З'явився графік на {date}"
        send_photo(render(days[ts], upd, prev), f"{head}\nГрупа {num}, {STREET}, {HOUSE}")
        new_state[ts] = days[ts]
        save()
        logging.info("отправлен %s", date)

    save()
    logging.info("готово (update=%s)", upd)


if __name__ == "__main__":
    if os.environ.get("ONCE"):
        try:
            check()
            if os.path.exists("last_error.txt"):
                os.remove("last_error.txt")
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            for k in ("BOT_TOKEN", "CHAT_ID", "CITY", "STREET", "HOUSE"):
                if len(os.environ.get(k, "")) >= 4:
                    msg = msg.replace(os.environ[k], "***")
            open("last_error.txt", "w").write(msg[:1500])
            print(msg)
            raise SystemExit(1)
        raise SystemExit
    while True:
        try:
            check()
        except Exception as e:
            logging.exception("ошибка")
        time.sleep(INTERVAL)
