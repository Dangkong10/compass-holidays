"""Only publish complete, corroborated annual holiday lists. No remote code."""
import datetime as dt
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
FIXED = dict(zip("0101 0301 0501 0505 0606 0717 0815 1003 1009 1225".split(),
                 "새해 삼일절 노동절 어린이날 현충일 제헌절 광복절 개천절 한글날 성탄절".split()))
ALIAS = {"신정":"새해", "1월1일":"새해", "기독탄신일":"성탄절", "크리스마스":"성탄절",
         "3·1절":"삼일절", "3.1절":"삼일절", "석가탄신일":"부처님오신날",
         "근로자의날":"노동절", "설날연휴":"설날", "설연휴":"설날", "추석연휴":"추석"}
SUB = "대체공휴일"
MARK = "최근 정상 대조(KST) · "
DATE = dt.date.fromisoformat
DAY = dt.timedelta(days=1)


def require(ok):
    if not ok:
        raise ValueError("invalid calendar")


def fetch(key, year, month, session=None):
    for attempt in range(3):
        time.sleep((0.6, 3, 9)[attempt])
        try:
            return fetch_once(key, year, month, session)
        except (TimeoutError, ConnectionError, http.client.IncompleteRead):
            if attempt == 2:
                raise


def fetch_once(key, year, month, session=None):
    conn = session if session is not None else http.client.HTTPSConnection("apis.data.go.kr", timeout=10)
    reuse = False
    try:
        args = urlencode(dict(ServiceKey=key, solYear=year, solMonth=f"{month:02}",
                              pageNo=1, numOfRows=100))
        conn.request("GET", "/B090041/openapi/service/SpcdeInfoService/getRestDeInfo?" + args)
        r = conn.getresponse()
        require(r.status == 200)
        body = r.read(65537)
        reuse = session is not None and r.isclosed() and not r.will_close
        return body
    finally:
        if not reuse:
            conn.close()


def month_rows(raw, year, month):
    require(0 < len(raw) <= 65536 and b"<!" not in raw and b"\0" not in raw)
    x = ET.fromstring(raw.decode("utf-8-sig"))
    require(x.tag == "response" and len(x.findall("body")) == 1 and
            x.findtext("header/resultCode") == "00")
    b = x.find("body")
    rows = b.findall("items/item")
    require(b.findtext("pageNo") == "1" and int(b.findtext("numOfRows")) >= len(rows)
            and int(b.findtext("totalCount")) == len(rows) <= 12)
    for row in rows:
        require(all(len(row.findall(k)) == 1 for k in ("isHoliday", "locdate", "dateName")))
        n = row.findtext("dateName").replace(" ", "")
        t = row.findtext("locdate")
        require(row.findtext("isHoliday") == "Y" and re.fullmatch(f"{year}{month:02}[0-9]{{2}}", t))
        day = dt.datetime.strptime(t, "%Y%m%d").date()
        if re.fullmatch(r"대체공휴일(?:\([가-힣0-9·.]+\))?", n):
            n = SUB
        if re.fullmatch(r"(제[0-9]+회)?전국동시지방선거(일)?", n):
            n = "전국동시지방선거"
        if re.fullmatch(r"제[0-9]+대(대통령|국회의원)선거(일)?", n):
            n = "대통령선거" if "대통령" in n else "국회의원선거"
        n = ALIAS.get(n, n)
        require(n in set(FIXED.values()) | {"설날","추석","부처님오신날",SUB,
                "전국동시지방선거","대통령선거","국회의원선거","임시공휴일"})
        yield day, n


def annual(year, reader):
    data = {}
    combined = set()
    for m in range(1, 13):
        for day, name in month_rows(reader(year, m), year, m):
            if day in data:
                require(day not in combined and {data[day], name} == {"개천절","추석"}
                        and day.strftime("%m%d") == "1003" and day.weekday() < 5)
                combined.add(day)
                name = "추석"
            data[day] = name
    require(17 <= len(data) <= 32)
    for md, name in FIXED.items():
        d = DATE(f"{year}-{md[:2]}-{md[2:]}")
        if d in combined:
            require(name == "개천절" and name not in data.values())
        else:
            require(data.get(d) == name and list(data.values()).count(name) == 1)
    for name, lo, hi in [("설날","01-21","02-20"),("추석","09-07","10-08"),("부처님오신날","04-28","05-28")]:
        days = sorted(d for d in data if data[d] == name)
        if name == "부처님오신날":
            require(len(days) == 1)
        else:
            require(len(days) == 3 and days[-1]-days[0] == 2*DAY)
            data[days[0]] = data[days[-1]] = "설 연휴" if name == "설날" else "추석 연휴"
        require(lo <= days[len(days)//2].strftime("%m-%d") <= hi)
    for d in sorted(data):
        name = data[d]
        lunar = name in {"설 연휴","설날","추석 연휴","추석"}
        if name in {"새해","현충일",SUB} or name.startswith(SUB) or name.endswith("선거") or name == "임시공휴일":
            continue
        if d in combined or d.weekday() >= (6 if lunar else 5):
            target = d + DAY
            while target.weekday() == 6 or (target in data and data[target] != SUB):
                target += DAY
            require(data.get(target) == SUB)
            cause = {"설 연휴":"설날","추석 연휴":"추석"}.get(name, name)
            data[target] = SUB + " · " + cause
    for d in combined:
        data[d] = "개천절 · " + data[d]
    require(SUB not in data.values())
    if year == 2028:
        require(list(data.values()).count("국회의원선거") == 1)
    return [[d.isoformat(), data[d]] for d in sorted(data)]


def pack(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def existing(path, limit):
    require(not path.is_symlink() and 0 < path.stat().st_size <= limit)
    raw = path.read_bytes()
    obj = json.loads(raw)
    require(raw == pack(obj))
    return obj


def refresh(root, today, reader):
    manifest = root / "manifest.json"
    src = root / "SOURCES.md"
    require(not src.is_symlink() and not (root/"KR").is_symlink())
    index = existing(manifest, 8192)
    require(index == dict(schema=1, country="KR", years=index["years"]))
    files = {}
    for year, version, digest in index["years"]:
        require(type(year) is int and 2026 <= year <= 2099 and year > max(files, default=0))
        require(type(version) is int and 0 < version <= 999999)
        path = root / "KR" / f"{year}.json"
        obj = existing(path, 16384)
        require(hashlib.sha256(pack(obj)).hexdigest() == digest and
                obj == dict(schema=1,country="KR",year=year,version=version,days=obj["days"]))
        files[year] = obj
    require({p.name for p in (root/"KR").iterdir()} == {f"{y}.json" for y in files})
    require({2026,2027} <= files.keys() and 2026 <= today.year < 2099)
    pending = {}
    for year in (today.year, today.year+1):
        days = annual(year, reader)
        old = files.get(year, {"version":0, "days":[]})
        prior = dict(old["days"])
        require(len(prior) == len(old["days"]) and prior.items() <= dict(days).items())
        added = [(d,n) for d,n in days if d not in prior]
        if not added:
            continue
        if prior:
            require(len(added) <= 2 and all(DATE(d) >= today and n in
                    {"임시공휴일","대통령선거","국회의원선거","전국동시지방선거"} for d,n in added))
        # Recheck additions before publishing. Never synthesize missing dates.
        require(annual(year, reader) == days)
        require(old["version"] < 999999)
        item = dict(schema=1,country="KR",year=year,version=old["version"]+1,days=days)
        files[year] = item
        pending[root/"KR"/f"{year}.json"] = pack(item)
    index["years"] = [[y,obj["version"],hashlib.sha256(pack(obj)).hexdigest()]
                      for y,obj in sorted(files.items())]
    require(len(files) <= 32 and len(pack(index)) <= 8192)
    note = src.read_text(encoding="utf-8")
    require(note.count(MARK)==1 and note.splitlines()[-1].startswith(MARK))
    pending[src] = (note.split(MARK)[0] + MARK + f"{today} · {today.year}년과 {today.year+1}년\n").encode()
    pending[manifest] = pack(index)
    for path, raw in pending.items():
        if not path.exists() or path.read_bytes() != raw:
            path.write_bytes(raw)


def main():
    key = os.environ.pop("DATA_GO_KR_SERVICE_KEY", "")
    if not key or not key.isascii() or not key.isprintable() or "%" in key or " " in key:
        sys.exit("Missing or invalid decoded service credential.")
    try:
        session = http.client.HTTPSConnection("apis.data.go.kr", timeout=10)
        try:
            refresh(ROOT, dt.datetime.now(ZoneInfo("Asia/Seoul")).date(),
                    lambda y,m: fetch(key,y,m,session))
        finally:
            session.close()
    except Exception as exc:
        # Only code locations and loop counters. Never expose transport or response text.
        trace = exc.__traceback__
        points = []
        while trace:
            frame = trace.tb_frame
            if frame.f_globals is globals() and frame.f_code.co_name in {
                    "fetch", "fetch_once", "annual", "month_rows", "refresh", "existing"}:
                points.append(str(trace.tb_lineno))
                for k in ("year", "month", "m"):
                    counter = frame.f_locals.get(k)
                    if type(counter) is int and (1 <= counter <= 12 or 2026 <= counter <= 2099):
                        points.append(str(counter))
            trace = trace.tb_next
        category = ("timeout" if isinstance(exc, TimeoutError) else
                    "transport" if isinstance(exc, OSError) else
                    "validation")
        print("Calendar check " + "-".join(points) + " " + category)
        sys.exit("Collection or validation failed. No publication. Review official holiday data.")
    print("Both years verified.")


if __name__ == "__main__":
    main()
