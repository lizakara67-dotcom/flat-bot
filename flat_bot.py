#!/usr/bin/env python3
"""Telegram-бот: новые объявления об аренде квартир в Варшаве (Otodom + OLX).

Фильтры: только частные (prywatne), цена с оплатами (аренда + czynsz) <= 3600 zł, площадь >= 30 м²,
районы: Żoliborz, Bielany, Praga-Północ (вкл. Stara Praga), Śródmieście (вкл. Solec), Stary Mokotów.

Запуск:  python3 flat_bot.py          (бесконечный цикл)
         python3 flat_bot.py --dry    (один проход, печать в консоль, без Telegram)
Настройки в .env: BOT_TOKEN, CHAT_ID, INTERVAL_MIN
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEEN_FILE = HERE / "seen.json"

MAX_PRICE = 3600
MIN_AREA = 30
MAX_PAGES = 6
# Совпадение по названиям локаций из Otodom (в нижнем регистре)
DISTRICTS = {"żoliborz", "bielany", "stare bielany", "praga-północ", "praga północ",
             "stara praga", "śródmieście", "stary mokotów", "solec"}
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
BASE = "https://www.otodom.pl/pl/wyniki/wynajem/mieszkanie/mazowieckie/warszawa"


def load_env():
    env = dict(os.environ)
    p = HERE / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip('"'))
    return env


def http(url, data=None):
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": UA, "Accept-Language": "pl-PL,pl;q=0.9"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


OTO_PATHS = ["zoliborz", "bielany", "praga--polnoc", "srodmiescie", "mokotow/stary-mokotow"]
OTO_PAGES = 2  # свежие объявления всегда в начале выдачи (сортировка по дате)


def fetch_otodom():
    items = []
    prefix = "mazowieckie/warszawa/warszawa/warszawa/"
    for path in OTO_PATHS:
        for page in range(1, OTO_PAGES + 1):
            q = urllib.parse.urlencode({
                "limit": 36, "page": page, "priceMax": MAX_PRICE, "areaMin": MIN_AREA,
                "by": "LATEST", "direction": "DESC"})
            try:
                html = http(f"https://www.otodom.pl/pl/wyniki/wynajem/mieszkanie/{prefix}{path}?{q}")
            except Exception as e:
                print("Otodom недоступен:", path, e, flush=True)
                break
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
            if not m:
                print("Otodom: нет данных на странице", path, flush=True)
                break
            data = json.loads(m.group(1))["props"]["pageProps"]["data"]["searchAds"]
            items += data["items"]
            if page >= data["pagination"]["totalPages"]:
                break
            time.sleep(1.5)
        time.sleep(1.5)
    return items


OLX_BASE = "https://www.olx.pl/nieruchomosci/mieszkania/wynajem/warszawa/"
# id районов на OLX; отдельного Stary Mokotów там нет, поэтому берётся весь Mokotów
OLX_DISTRICTS = {363: "Żoliborz", 369: "Bielany", 379: "Praga-Północ", 351: "Śródmieście", 353: "Mokotów"}


def fetch_olx():
    out = []
    for did in OLX_DISTRICTS:
        q = urllib.parse.urlencode({
            "search[district_id]": did, "search[order]": "created_at:desc",
            "search[filter_float_price:to]": MAX_PRICE, "search[filter_float_m:from]": MIN_AREA})
        try:
            html = http(f"{OLX_BASE}?{q}")
        except Exception as e:  # если OLX блокирует — просто пропускаем, без обхода
            print("OLX недоступен:", e, flush=True)
            return out
        m = re.search(r'__PRERENDERED_STATE__\s*=\s*(".*?");\s*window', html, re.S)
        if m:
            out += json.loads(json.loads(m.group(1)))["listing"]["listing"]["ads"]
        time.sleep(2)
    return out


def parse_olx(a):
    if a.get("isBusiness"):  # только частные лица
        return None
    P = {p["key"]: p for p in a.get("params", [])}

    def num(key):
        v = (P.get(key) or {}).get("normalizedValue")
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    base = ((a.get("price") or {}).get("regularPrice") or {}).get("value")
    fee, area = num("rent") or 0, num("m")
    if base is None or area is None:
        return None
    loc = a.get("location", {})
    dist = loc.get("districtName") or ""
    rooms = (P.get("rooms") or {}).get("normalizedValue")
    return {
        "id": f"olx-{a['id']}", "title": a["title"], "url": a["url"],
        "base": int(base), "fee": int(fee), "total": int(base + fee), "area": area,
        "rooms": {"one": 1, "two": 2, "three": 3, "four": "4+"}.get(rooms, "?"),
        "locs": ["", "Warszawa", dist], "street": "",
        "img": ((a.get("photos") or [None])[0]), "dt": a.get("createdTime", ""),
        "olx": True,
    }


def parse(it):
    locs = [l["name"] for l in it["location"]["reverseGeocoding"]["locations"]]
    base = (it.get("totalPrice") or {}).get("value")
    fee = (it.get("rentPrice") or {}).get("value") or 0
    if base is None:
        return None
    if not it.get("isPrivateOwner"):  # только объявления от частных лиц
        return None
    area = it.get("areaInSquareMeters") or 0
    street = ((it["location"].get("address") or {}).get("street") or {}).get("name") or ""
    return {
        "id": f"oto-{it['id']}",
        "title": it["title"],
        "url": f"https://www.otodom.pl/pl/oferta/{it['slug']}",
        "base": base, "fee": fee, "total": base + fee, "area": area,
        "rooms": it.get("roomsNumber"),
        "locs": locs, "street": street,
        "img": (it.get("images") or [{}])[0].get("url"),
        "dt": it.get("dateCreated", ""),
    }


def matches(f):
    if f["total"] > MAX_PRICE or f["area"] < MIN_AREA:
        return False
    return f.get("olx") or any(l.lower() in DISTRICTS for l in f["locs"])


ROOMS = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5}


def fmt(f):
    area_name = " / ".join(l for l in f["locs"][2:] if l) or "Warszawa"
    rooms = ROOMS.get(f["rooms"], f["rooms"] or "?")
    fee = f" (аренда {f['base']} + czynsz {f['fee']})" if f["fee"] else ""
    return (f"🏠 {f['title']}\n"
            f"💰 {f['total']} zł{fee}\n"
            f"📐 {f['area']} м² · 🚪 {rooms} комн.\n"
            f"📍 {area_name}{', ' + f['street'] if f['street'] else ''}\n"
            f"{f['url']}")


def send(env, text):
    url = f"https://api.telegram.org/bot{env['BOT_TOKEN']}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": env["CHAT_ID"], "text": text}).encode()
    http(url, data)


def load_seen():
    return set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else None


def run_once(env, dry=False):
    seen = load_seen()
    seen = seen or set()
    # первый запуск (или первый запуск с OLX): шлём только 5 свежих, остальное помечаем просмотренным
    first_run = not any(i.startswith("olx-") for i in seen)
    oto = {f["id"]: f for f in (parse(i) for i in fetch_otodom()) if f and matches(f)}
    olx = {f["id"]: f for f in (parse_olx(a) for a in fetch_olx()) if f and matches(f)}
    print(f"Otodom: {len(oto)}, OLX: {len(olx)}", flush=True)
    found = list(oto.values()) + list(olx.values())
    new = [f for f in found if f["id"] not in seen]
    print(f"{time.strftime('%H:%M:%S')} подходящих: {len(found)}, новых: {len(new)}", flush=True)
    # при первом запуске шлём только 5 свежих, остальное помечаем как просмотренное
    to_send = sorted(new, key=lambda f: f["dt"])[-5:] if first_run else sorted(new, key=lambda f: f["dt"])
    for f in to_send:
        if dry:
            print(fmt(f), "\n")
        else:
            send(env, fmt(f))
            time.sleep(0.5)
    if not dry:
        SEEN_FILE.write_text(json.dumps(sorted(seen | {f["id"] for f in found})))


def main():
    env = load_env()
    dry = "--dry" in sys.argv
    if dry:
        run_once(env, dry=True)
        return
    if "--once" in sys.argv:  # для GitHub Actions: один проход и выход
        run_once(env)
        return
    if not env.get("BOT_TOKEN") or not env.get("CHAT_ID"):
        sys.exit("Заполните BOT_TOKEN и CHAT_ID в файле .env")
    interval = int(env.get("INTERVAL_MIN", "10")) * 60
    while True:
        try:
            run_once(env)
        except Exception as e:  # сеть/временные блокировки не должны ронять бота
            print("ошибка:", e, flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    main()
