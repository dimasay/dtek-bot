import io, json, os, re, time, hashlib, logging
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]          # id группы, обычно отрицательный: -100...
GROUP = os.environ.get("GROUP", "")  # если пусто, определим по адресу
CITY = os.environ["CITY"]
STREET = os.environ["STREET"]
HOUSE = os.environ["HOUSE"]
INTERVAL = 20 * 60
URL = "https://www.dtek-oem.com.ua/ua/shutdowns"
STATE_FILE = "state.json"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")


def resolve_group(page):
    """Спрашиваем у сайта группу по адресу (тот же ajax, что дергает форма на странице)."""
    res = page.evaluate("""async ([city, street, house]) => {
        const token = document.querySelector('meta[name="csrf-token"]')?.content || '';
        const body = new URLSearchParams();
        body.append('method', 'getHomeNum');
        body.append('data[0][name]', 'city');   body.append('data[0][value]', city);
        body.append('data[1][name]', 'street'); body.append('data[1][value]', street);
        const r = await fetch('/ua/ajax', {method: 'POST', body,
            headers: {'X-Requested-With': 'XMLHttpRequest', 'X-CSRF-Token': token}});
        return await r.json();
    }""", [CITY, STREET, HOUSE])
    house = (res.get("data") or {}).get(HOUSE)
    if not house or not house.get("sub_type_reason"):
        raise RuntimeError("Не удалось определить группу по адресу из секретов CITY/STREET/HOUSE. "
                           f"Ответ сайта: {str(res)[:300]}. Задай GROUP вручную.")
    return house["sub_type_reason"][0]


def fetch_fact():
    """Открываем страницу браузером, достаём DisconSchedule.fact и (если нужно) группу по адресу."""
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(locale="uk-UA")
        page.goto(URL, wait_until="networkidle", timeout=60000)
        html = page.content()
        group = GROUP or resolve_group(page)
        browser.close()
    m = re.search(r"DisconSchedule\.fact\s*=\s*", html)
    if not m:
        raise RuntimeError("DisconSchedule.fact не найден (возможно, блокировка/смена верстки)")
    obj, _ = json.JSONDecoder().raw_decode(html[m.end():])
    return obj, group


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
BOLT = [(7, 2), (7, 13), (10, 13), (10, 22), (17, 10), (13, 10), (17, 2)]  # сетка 24x24


def draw_bolt(d, cx, cy, size, fill, crossed):
    k = size / 24
    pts = [(cx + (x - 12) * k, cy + (y - 12) * k) for x, y in BOLT]
    d.polygon(pts, fill=fill)
    if crossed:
        p1, p2 = (cx - 9 * k, cy - 10 * k), (cx + 9 * k, cy + 10 * k)
        d.line([p1, p2], fill="white", width=int(4.6 * k))
        d.line([p1, p2], fill=fill, width=int(2.1 * k))


def make_cell(status, w, h, S):
    """Ячейка статуса. Половинки часа: иконка рисуется на всю ячейку и обрезается по половине."""
    def layer(kind):
        if kind == "off":
            im, bg = Image.new("RGB", (w, h), GRAY), None
            draw_bolt(ImageDraw.Draw(im), w / 2, h / 2, 72 * S, NAVY, True)
        elif kind == "maybe":
            im = Image.new("RGB", (w, h), "#f4e7a9")
            draw_bolt(ImageDraw.Draw(im), w / 2, h / 2, 72 * S, NAVY, True)
        elif kind == "on":
            im = Image.new("RGB", (w, h), "white")
            draw_bolt(ImageDraw.Draw(im), w / 2, h / 2, 72 * S, "#f7d340", False)
        else:
            im = Image.new("RGB", (w, h), "white")
        return im

    if status == "no":
        return layer("off")
    if status == "maybe":
        return layer("maybe")
    halves = {"first": ("off", "on"), "second": ("on", "off"),
              "mfirst": ("maybe", "on"), "msecond": ("on", "maybe")}
    if status in halves:
        top, bottom = halves[status]
        out = layer(top)
        out.paste(layer(bottom).crop((0, h // 2, w, h)), (0, h // 2))
        return out
    return layer("none")


def render(day_slots, upd):
    """Копия вида таблицы на сайте ДТЭК: 2 колонки по 12 часов."""
    S, W, H = 2, 1331, 1530
    img = Image.new("RGB", (W * S, H * S), "white")
    d = ImageDraw.Draw(img)

    # шапка: иконка ! и две строки текста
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
            st = day_slots.get(str(h + 1), "yes")
            if st != "yes":
                tl.paste(make_cell(st, (TW - C1) * S, bot - top, S), (C1 * S, top))
        for r in range(13):  # горизонтальные линии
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
        # группа стала супергруппой: Telegram отдаёт новый id, пробуем с ним
        mig = (r.json().get("parameters") or {}).get("migrate_to_chat_id") if r.status_code == 400 else None
        if mig and attempt == 0:
            CHAT_ID = str(mig)
            continue
        raise RuntimeError(f"Telegram {r.status_code}: {r.text[:300]}")


def send_text(text):
    requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                  data={"chat_id": CHAT_ID, "text": text}, timeout=30)


def check():
    fact, group = fetch_fact()
    days = {ts: groups[group] for ts, groups in fact["data"].items() if group in groups}
    if not days:
        raise RuntimeError(f"Группа {group} не найдена. Есть: {list(next(iter(fact['data'].values())).keys())}")

    num = group.replace("GPV", "")
    upd = fact.get("updateFact") or fact.get("update") or "?"
    hashes = {ts: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest() for ts, v in days.items()}

    old = json.load(open(STATE_FILE)).get("days", {}) if os.path.exists(STATE_FILE) else {}
    new_state = {ts: h for ts, h in old.items() if ts in hashes}  # забываем даты, которых уже нет на сайте

    for ts in sorted(days, key=int):
        if old.get(ts) == hashes[ts]:
            continue  # график этого дня не менялся
        date = datetime.fromtimestamp(int(ts), ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y")
        head = f"Графік на {date} змінився" if ts in old else f"З'явився графік на {date}"
        send_photo(render(days[ts], upd), f"{head}. Група {num}, {STREET}, {HOUSE}")
        new_state[ts] = hashes[ts]
        json.dump({"days": new_state}, open(STATE_FILE, "w"))  # сохраняем после каждой отправки
        logging.info("отправлен %s", date)

    json.dump({"days": new_state}, open(STATE_FILE, "w"))
    logging.info("готово (update=%s)", upd)


if __name__ == "__main__":
    if os.environ.get("ONCE"):  # режим для GitHub Actions: одна проверка и выход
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
