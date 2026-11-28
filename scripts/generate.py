#!/usr/bin/env python3
"""
Pixel Studio — animated pixel-art GitHub profile README generator.

Draws these SVGs from live GitHub data and the current weather:
  assets/room.svg            pixel room: window = live weather, monitor = latest commits,
                             shelf = one book per language, clock = local time, sleeping cat
  assets/about.svg           about card with pixelated avatar
  assets/stats.svg           commits / pull requests / stars / best streak
  assets/header-*.svg        "> SECTION" headers
  assets/projects/*.svg      project cards with generated pixel sprites
  assets/activity.svg        contribution grid for the last year
and then writes README.md from README.template.md.

Usage:
  GITHUB_TOKEN=xxx python scripts/generate.py           # live data
  python scripts/generate.py --demo                     # sample data, no network needed
  python scripts/generate.py --demo --weather rain --night

Only the Python standard library is used (Python 3.9+).
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import html
import json
import math
import os
import re
import sys
import textwrap
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
FONT_DIR = ROOT / "fonts"
CONFIG_PATH = ROOT / "profile.config.json"
TEMPLATE_PATH = ROOT / "README.template.md"
README_PATH = ROOT / "README.md"

FONT_SOURCES = [
    ("Silkscreen-Regular.ttf",
     "https://raw.githubusercontent.com/google/fonts/main/ofl/silkscreen/Silkscreen-Regular.ttf"),
    ("PressStart2P-Regular.ttf",
     "https://raw.githubusercontent.com/google/fonts/main/ofl/pressstart2p/PressStart2P-Regular.ttf"),
]
UA = {"User-Agent": "pixel-studio-readme"}

# GitHub-dark palette
CARD, BORDER = "#161b22", "#30363d"
TEXT, SOFT, MUTED, GREEN = "#f0f6fc", "#9da7b3", "#8b949e", "#3fb950"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
MONO = "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,'Liberation Mono',monospace"
PX = "'Px','Press Start 2P','Courier New',monospace"

STAR = ["..#..", ".###.", "#####", ".###.", ".#.#."]


# --------------------------------------------------------------------------- helpers
def esc(s) -> str:
    return html.escape(str(s), quote=True)


def http(url, data=None, headers=None, timeout=25):
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(), resp.headers.get("Content-Type", "")


def r(x, y, w, h, c, extra=""):
    return f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="{c}"{extra}/>'


def t(x, y, s, size, fill, family=MONO, extra=""):
    return (f'<text x="{x:g}" y="{y:g}" font-size="{size:g}" fill="{fill}" '
            f'font-family="{family}"{extra}>{esc(s)}</text>')


def sprite(pattern, x, y, cell, color, extra=""):
    out = []
    for j, row in enumerate(pattern):
        for i, ch in enumerate(row):
            if ch == "#":
                out.append(r(x + i * cell, y + j * cell, cell, cell, color, extra))
    return "".join(out)


def mix(c1: str, c2: str, k: float) -> str:
    """k of c1 over (1-k) of c2."""
    a = [int(c1.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    b = [int(c2.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(x * k + y * (1 - k)):02x}" for x, y in zip(a, b))


def clip(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "repo"


_FONT_CSS = None


def font_css() -> str:
    """Embed a pixel font as base64 (SVGs shown as <img> cannot load web fonts)."""
    global _FONT_CSS
    if _FONT_CSS is not None:
        return _FONT_CSS
    _FONT_CSS = ""
    FONT_DIR.mkdir(exist_ok=True)
    for fname, url in FONT_SOURCES:
        path = FONT_DIR / fname
        if not path.exists():
            try:
                data, _ = http(url)
                path.write_bytes(data)
            except Exception as exc:  # noqa: BLE001
                print(f"[font] could not download {fname}: {exc}", file=sys.stderr)
                continue
        b64 = base64.b64encode(path.read_bytes()).decode()
        _FONT_CSS = ("@font-face{font-family:'Px';"
                     f"src:url(data:font/ttf;base64,{b64}) format('truetype');}}")
        break
    return _FONT_CSS


def svg(w, h, body, css="", title="", viewbox=None, defs="", crisp=False):
    vb = viewbox or f"0 0 {w} {h}"
    sr = ' shape-rendering="crispEdges"' if crisp else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="{vb}"'
            f'{sr} role="img" aria-label="{esc(title)}"><title>{esc(title)}</title>'
            f'<defs><style>{font_css()}{css}</style>{defs}</defs>{body}</svg>')


def save(rel: str, content: str):
    path = ASSETS / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# --------------------------------------------------------------------------- GitHub data
Q_MAIN = """
query($login:String!, $cursor:String){
  user(login:$login){
    id name login bio avatarUrl(size:24)
    followers{totalCount}
    pullRequests{totalCount}
    contributionsCollection{contributionYears}
    pinnedItems(first:6, types:REPOSITORY){nodes{... on Repository{name}}}
    repositories(ownerAffiliations:OWNER, privacy:PUBLIC, first:100, after:$cursor,
                 orderBy:{field:PUSHED_AT, direction:DESC}){
      totalCount
      pageInfo{hasNextPage endCursor}
      nodes{
        name description url stargazerCount isFork isArchived pushedAt
        primaryLanguage{name color}
        languages(first:10, orderBy:{field:SIZE, direction:DESC}){edges{size node{name color}}}
      }
    }
  }
}"""

Q_COMMITS = """
query($login:String!, $id:ID!){
  user(login:$login){
    repositories(ownerAffiliations:OWNER, privacy:PUBLIC, first:8,
                 orderBy:{field:PUSHED_AT, direction:DESC}){
      nodes{
        name
        defaultBranchRef{target{... on Commit{
          history(first:6, author:{id:$id}){nodes{messageHeadline committedDate}}
        }}}
      }
    }
  }
}"""


def q_years(years, now_utc):
    parts = []
    for y in years:
        end = f"{y}-12-31T23:59:59Z" if y < now_utc.year else now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        parts.append(
            f'y{y}: contributionsCollection(from:"{y}-01-01T00:00:00Z", to:"{end}")'
            "{totalCommitContributions contributionCalendar{weeks{contributionDays{date contributionCount}}}}"
        )
    parts.append("last: contributionsCollection{contributionCalendar{totalContributions "
                 "weeks{contributionDays{date contributionCount}}}}")
    return "query($login:String!){user(login:$login){%s}}" % " ".join(parts)


def best_streak(days: dict) -> int:
    best = run = 0
    prev = None
    for day in sorted(days):
        d = dt.date.fromisoformat(day)
        if days[day] > 0:
            run = run + 1 if prev and (d - prev).days == 1 and run > 0 else 1
        else:
            run = 0
        best = max(best, run)
        prev = d
    return best


def fetch_live(cfg, token):
    login = cfg["login"]

    def gql(query, variables):
        body = json.dumps({"query": query, "variables": variables}).encode()
        raw, _ = http("https://api.github.com/graphql", data=body,
                      headers={"Authorization": f"bearer {token}", "Content-Type": "application/json"},
                      timeout=40)
        res = json.loads(raw)
        if res.get("errors"):
            raise RuntimeError(res["errors"])
        return res["data"]["user"]

    repos, cursor, user = [], None, None
    while True:
        user = gql(Q_MAIN, {"login": login, "cursor": cursor})
        page = user["repositories"]
        repos += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    own = [x for x in repos if not x["isFork"]]
    profile_repo = login.lower()

    # languages, weighted by bytes across your own repos
    langs: dict[str, list] = {}
    for repo in own:
        for e in repo["languages"]["edges"]:
            n = e["node"]["name"]
            langs.setdefault(n, [e["node"]["color"] or "#8b949e", 0])[1] += e["size"]
    languages = sorted(((n, c, s) for n, (c, s) in langs.items()), key=lambda x: -x[2])

    # latest commits for the monitor
    cu = gql(Q_COMMITS, {"login": login, "id": user["id"]})
    commits = []
    for repo in cu["repositories"]["nodes"]:
        target = (repo.get("defaultBranchRef") or {}).get("target") or {}
        for c in (target.get("history") or {}).get("nodes", []):
            commits.append((c["committedDate"], repo["name"], c["messageHeadline"]))
    commits.sort(reverse=True)

    # all-time commits, best streak, last-year calendar
    now_utc = dt.datetime.now(dt.timezone.utc)
    years = sorted(user["contributionsCollection"]["contributionYears"])
    yu = gql(q_years(years, now_utc), {"login": login})
    total_commits, days = 0, {}
    for y in years:
        col = yu[f"y{y}"]
        total_commits += col["totalCommitContributions"]
        for w in col["contributionCalendar"]["weeks"]:
            for d in w["contributionDays"]:
                days[d["date"]] = d["contributionCount"]
    last = yu["last"]["contributionCalendar"]
    calendar = [(d["date"], d["contributionCount"]) for w in last["weeks"] for d in w["contributionDays"]]

    avatar = None
    try:
        raw, ctype = http(user["avatarUrl"])
        avatar = f"data:{(ctype or 'image/png').split(';')[0]};base64,{base64.b64encode(raw).decode()}"
    except Exception as exc:  # noqa: BLE001
        print(f"[avatar] {exc}", file=sys.stderr)

    by_name = {x["name"].lower(): x for x in repos}
    wanted = cfg.get("projects") or [n["name"] for n in user["pinnedItems"]["nodes"] if n]
    chosen = [by_name[w.lower()] for w in wanted if w.lower() in by_name]
    if not chosen:
        chosen = sorted((x for x in own if x["name"].lower() != profile_repo),
                        key=lambda x: (x["stargazerCount"], x["pushedAt"]), reverse=True)
    chosen = chosen[: int(cfg.get("max_projects", 4))]

    current = next((x["name"] for x in own
                    if x["name"].lower() != profile_repo and not x["isArchived"]), None)

    return {
        "login": user["login"],
        "name": user["name"] or user["login"],
        "bio": user["bio"] or "",
        "avatar": avatar,
        "followers": user["followers"]["totalCount"],
        "repo_count": user["repositories"]["totalCount"],
        "stars": sum(x["stargazerCount"] for x in own),
        "prs": user["pullRequests"]["totalCount"],
        "commits": total_commits,
        "best_streak": best_streak(days),
        "languages": languages,
        "recent_commits": [(n, m) for _, n, m in commits[:14]],
        "calendar": calendar,
        "calendar_total": last["totalContributions"],
        "current_repo": current,
        "projects": [{
            "name": x["name"], "desc": x["description"] or "", "stars": x["stargazerCount"],
            "url": x["url"], "lang": (x["primaryLanguage"] or {}).get("name"),
            "color": (x["primaryLanguage"] or {}).get("color") or "#8b949e",
        } for x in chosen],
    }


def demo_data(cfg):
    login = cfg["login"]
    start = dt.date.today() - dt.timedelta(days=364)
    start -= dt.timedelta(days=(start.weekday() + 1) % 7)  # back to Sunday
    calendar = []
    for i in range((dt.date.today() - start).days + 1):
        d = start + dt.timedelta(days=i)
        h = int(hashlib.md5(d.isoformat().encode()).hexdigest(), 16)
        calendar.append((d.isoformat(), 0 if h % 3 == 0 else h % 9))
    return {
        "login": login, "name": cfg.get("display_name", login), "bio": "", "avatar": None,
        "followers": 7, "repo_count": 43, "stars": 24, "prs": 70, "commits": 242, "best_streak": 34,
        "languages": [("Java", "#b07219", 9), ("Python", "#3572A5", 8), ("TypeScript", "#3178c6", 6),
                      ("Jupyter Notebook", "#DA5B0B", 5), ("JavaScript", "#f1e05a", 4),
                      ("HTML", "#e34c26", 3), ("CSS", "#563d7c", 2), ("Dockerfile", "#384d54", 1)],
        "recent_commits": [("Beyond-Discounts", "changed readme file"),
                           ("Beyond-Discounts", "changed readme file"),
                           ("Beyond-Discounts", "first commit"),
                           ("MicroServices-FST_Events", "update Services"),
                           ("MicroServices-FST_Events", "added documentation for gateway"),
                           ("IGL5-G2-EventsProjetcs", "add Argo CD application"),
                           ("Harissa-_chatbot_Q-A", "improve retrieval prompts")],
        "calendar": calendar,
        "calendar_total": sum(c for _, c in calendar),
        "current_repo": "Beyond-Discounts",
        "projects": [
            {"name": "Beyond-Discounts", "stars": 0, "lang": None, "color": "#8b949e",
             "url": f"https://github.com/{login}/Beyond-Discounts",
             "desc": "A Power BI analysis of how household spending changes over time and which campaigns reach shoppers."},
            {"name": "Harissa-_chatbot_Q-A", "stars": 0, "lang": "Python", "color": "#3572A5",
             "url": f"https://github.com/{login}/Harissa-_chatbot_Q-A",
             "desc": "A production-grade, secure, source-grounded Q&A chatbot specialized exclusively in harissa."},
            {"name": "IGL5-G2-EventsProjetcs", "stars": 0, "lang": "Java", "color": "#b07219",
             "url": f"https://github.com/{login}/IGL5-G2-EventsProjetcs",
             "desc": "Pipeline CI/CD, DevSecOps et GitOps du projet Events"},
            {"name": "MicroServices-FST_Events", "stars": 0, "lang": "Java", "color": "#b07219",
             "url": f"https://github.com/{login}/MicroServices-FST_Events",
             "desc": "A local event-management application built with Spring Cloud and Angular for the FST."},
        ],
    }


# --------------------------------------------------------------------------- weather
def weather_kind(code: int) -> str:
    if code in (0, 1):
        return "clear"
    if code in (45, 48):
        return "fog"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if code >= 95:
        return "storm"
    return "cloudy"


def fetch_weather(loc):
    url = ("https://api.open-meteo.com/v1/forecast?latitude={}&longitude={}"
           "&current=temperature_2m,weather_code,is_day&timezone={}").format(
        loc["latitude"], loc["longitude"], urllib.parse.quote(loc.get("timezone", "UTC")))
    raw, _ = http(url)
    cur = json.loads(raw)["current"]
    return {"kind": weather_kind(int(cur["weather_code"])),
            "temp": round(cur["temperature_2m"]), "night": not cur["is_day"]}


# --------------------------------------------------------------------------- room
ROOM_CSS = """
text{white-space:pre}
.tw{animation:tw 2.6s steps(2) infinite}
@keyframes tw{0%,100%{opacity:1}50%{opacity:.15}}
.drift{animation:drift linear infinite}
@keyframes drift{from{transform:translateX(-14px)}to{transform:translateX(62px)}}
.drop{animation:fall .7s linear infinite}
@keyframes fall{from{transform:translate(0,10px)}to{transform:translate(-3px,58px)}}
.flake{animation:snow 5s linear infinite}
@keyframes snow{0%{transform:translate(0,10px)}50%{transform:translate(2px,34px)}100%{transform:translate(0,58px)}}
.flash{animation:flash 7s infinite;opacity:0}
@keyframes flash{0%,90%,100%{opacity:0}92%{opacity:.75}94%{opacity:0}96%{opacity:.5}}
.scroll{animation:scroll linear infinite}
.blink{animation:blink 1s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
.steam{animation:steam 2.4s ease-out infinite;opacity:0}
@keyframes steam{0%{transform:translateY(0);opacity:0}25%{opacity:.8}100%{transform:translateY(-8px);opacity:0}}
.z{animation:z 3.2s ease-out infinite;opacity:0}
@keyframes z{0%{transform:translate(0,0);opacity:0}25%{opacity:1}100%{transform:translate(5px,-10px);opacity:0}}
.glow{animation:glow 4s ease-in-out infinite}
@keyframes glow{0%,100%{opacity:var(--lo)}50%{opacity:var(--hi)}}
.sun{animation:sun 2s steps(2) infinite}
@keyframes sun{50%{opacity:.75}}
"""


def cloud(y, color):
    return r(3, y, 5, 2, color) + r(1, y + 2, 9, 2, color) + r(0, y + 3, 12, 2, color)


def weather_layer(kind, night, sky):
    g = []
    if night and kind in ("clear", "cloudy"):
        for i, (x, y) in enumerate([(13, 18), (20, 24), (27, 17), (38, 27), (47, 31),
                                    (15, 29), (52, 42), (24, 41), (44, 46), (36, 19)]):
            g.append(r(x, y, 1, 1, "#e6edf3", f' class="tw" style="animation-delay:{i * .37:.2f}s"'))
    if kind in ("clear", "cloudy"):
        if night:  # crescent moon
            g.append(r(45, 18, 4, 6, "#eef2f7") + r(44, 19, 6, 4, "#eef2f7") + r(47, 18, 3, 4, sky))
        else:
            g.append(f'<g class="sun">{r(44, 18, 6, 8, "#ffd166")}{r(43, 19, 8, 6, "#ffd166")}</g>')

    counts = {"clear": 2, "cloudy": 4, "rain": 4, "storm": 5, "snow": 3, "fog": 0}
    if night:
        ccol = "#3b4663"
    else:
        ccol = {"rain": "#d5dde7", "storm": "#77808f", "snow": "#eef2f7"}.get(kind, "#ffffff")
    for i in range(counts[kind]):
        y = 17 + (i * 7) % 24
        dur = 26 + i * 7
        g.append(f'<g class="drift" style="animation-duration:{dur}s;animation-delay:-{i * 9 + 3}s">'
                 f'{cloud(y, ccol)}</g>')

    if kind in ("rain", "storm"):
        for i in range(16):
            x = 11 + (i * 7) % 46
            g.append(r(x, 0, 0.6, 2.5, "#dbe8ff", f' class="drop" style="animation-delay:-{(i * .13) % .7:.2f}s"'))
    if kind == "snow":
        for i in range(14):
            x = 11 + (i * 5) % 45
            g.append(r(x, 0, 1, 1, "#ffffff", f' class="flake" style="animation-delay:-{i * .37:.2f}s"'))
    if kind == "storm":
        g.append(r(10, 15, 46, 39, "#ffffff", ' class="flash"'))
    if kind == "fog":
        for i in range(4):
            g.append(f'<g class="drift" style="animation-duration:{18 + i * 5}s;animation-delay:-{i * 6}s">'
                     f'{r(-20, 20 + i * 9, 40, 3, "#e6edf3", " opacity=\".45\"")}</g>')
    return "".join(g)


def build_room(d, wx, now, cfg):
    W, H = 220, 110
    kind, night = wx["kind"], wx["night"]
    sky = {"clear": "#8ec5ff", "cloudy": "#a7b6c8", "fog": "#b9c2cc", "rain": "#7d8ea3",
           "snow": "#c3cfdb", "storm": "#4f5b6e"}[kind]
    if night:
        sky = "#141b2b" if kind == "storm" else "#1b2742"
    WOOD, WOOD_D, INK, CREAM = "#6b4630", "#4a3123", "#0b0d14", "#f3ead7"
    b = []

    # wall + floor
    b.append(r(0, 0, W, 82, "#1d2233"))
    for x in range(0, W, 8):
        b.append(r(x, 0, 3, 82, "#1a1f2f"))
    b.append(r(0, 81, W, 2, "#5b3b2a"))
    b.append(r(0, 83, W, 27, WOOD_D))
    for i, (y0, y1) in enumerate([(83, 89), (90, 96), (97, 103), (104, 110)]):
        if i:
            b.append(r(0, y0 - 1, W, 1, "#3a261b"))
        for x in range((i * 17) % 40, W, 40):
            b.append(r(x, y0, 1, y1 - y0, "#3a261b"))

    # window with live weather
    b.append(r(8, 13, 50, 43, INK))
    b.append(f'<g clip-path="url(#win)">{r(10, 15, 46, 39, sky)}{weather_layer(kind, night, sky)}</g>')
    b.append(r(32, 15, 2, 39, INK) + r(10, 33, 46, 2, INK))
    b.append(r(6, 56, 54, 3, WOOD) + r(6, 59, 54, 1, WOOD_D))
    label = {"clear": "clear", "cloudy": "cloudy", "fog": "foggy", "rain": "rainy",
             "snow": "snowy", "storm": "stormy"}[kind]
    if night and kind == "clear":
        label = "clear night"
    wtxt = cfg["location"]["name"] + (f" · {wx['temp']}°C" if wx.get("temp") is not None else "") + f" · {label}"
    b.append(t(8, 64.5, wtxt, 2.6, "#7d86a0"))

    # name sign
    name = (cfg.get("display_name") or d["name"] or d["login"]).upper()
    sw = max(50, min(98, len(name) * 6.2 + 10))
    cx = 122
    sx = cx - sw / 2
    b.append(r(sx - 1, 8, sw + 2, 16, INK) + r(sx, 9, sw, 14, CREAM))
    b.append(f'<text x="{cx}" y="19.6" font-size="9" fill="#1b1b1b" font-family="{PX}" text-anchor="middle" '
             f'textLength="{sw - 10:g}" lengthAdjust="spacingAndGlyphs">{esc(name)}</text>')

    # clock — set to local time, then keeps turning
    hour_a = (now.hour % 12 + now.minute / 60) * 30
    min_a = (now.minute + now.second / 60) * 6
    b.append('<circle cx="200" cy="22" r="8.5" fill="#0b0d14"/><circle cx="200" cy="22" r="7" fill="#f3ead7"/>')
    b.append(r(199.5, 15.6, 1, 1.4, INK) + r(199.5, 27, 1, 1.4, INK) + r(193.6, 21.5, 1.4, 1, INK) + r(205, 21.5, 1.4, 1, INK))
    for length, width, ang, dur in ((3.6, 1.3, hour_a, 43200), (5.4, 0.9, min_a, 3600)):
        b.append(f'<line x1="200" y1="22" x2="200" y2="{22 - length:g}" stroke="{INK}" stroke-width="{width}">'
                 f'<animateTransform attributeName="transform" type="rotate" from="{ang:.1f} 200 22" '
                 f'to="{ang + 360:.1f} 200 22" dur="{dur}s" repeatCount="indefinite"/></line>')

    # shelves: one book per language, a trophy with your stars
    for y in (44, 62):
        b.append(r(182, y, 34, 2, WOOD) + r(182, y + 2, 34, 1, WOOD_D))
        b.append(r(185, y + 3, 1.5, 2, WOOD_D) + r(211, y + 3, 1.5, 2, WOOD_D))
    langs = d["languages"][:8]
    top = max((s for _, _, s in langs), default=1) or 1
    x = 184.0
    for lname, color, size in langs:
        h = 7 + round(4 * math.sqrt(size / top))
        b.append(f'<g><title>{esc(lname)}</title>{r(x, 44 - h, 3, h, color)}'
                 f'{r(x, 44 - h + 1.5, 3, .7, "#000", " opacity=\".28\"")}'
                 f'{r(x, 41.6, 3, .7, "#000", " opacity=\".28\"")}</g>')
        x += 3.6
    b.append(r(186, 54, 6, 4, "#f2c94c") + r(185, 54.6, 1, 2, "#f2c94c") + r(192, 54.6, 1, 2, "#f2c94c")
             + r(188, 58, 2, 2, "#c9a227") + r(186.5, 60, 5, 2, "#c9a227"))
    b.append(f'<g><title>{d["stars"]} stars</title>{sprite(STAR, 196, 55.5, 1, "#f2c94c")}'
             f'{t(202.5, 60.4, d["stars"], 4.6, "#f2c94c", PX)}</g>')

    # desk
    b.append(r(84, 63, 96, 3, WOOD) + r(84, 66, 96, 1, WOOD_D))
    b.append(r(88, 67, 3, 15, WOOD_D) + r(173, 67, 3, 15, WOOD_D))

    # lamp
    lo, hi = (".16", ".24") if night else (".07", ".12")
    b.append(f'<polygon points="71,33 84,33 95,63 60,63" fill="#f6d365" class="glow" style="--lo:{lo};--hi:{hi}"/>')
    b.append(r(73, 61, 10, 2, "#2b2f3a") + r(77, 33, 1.5, 28, "#2b2f3a")
             + r(71, 28, 13, 5, "#f6d365") + r(72, 27, 11, 1, "#e0b84c"))

    # monitor: scrolling latest commits
    b.append(r(98, 27, 64, 32, "#3a4152") + r(100, 29, 60, 28, "#0d1b2a"))
    b.append(t(102, 32.8, "$ git log --oneline", 2.6, "#e6edf3"))
    b.append(r(102 + 19 * 1.56 + .6, 30.6, 1.3, 2.5, "#e6edf3", ' class="blink"'))
    lines = [(clip(repo, 16), msg) for repo, msg in d["recent_commits"]] or [("~", "no public commits yet")]
    step, n = 3.4, len(lines)
    rows = []
    for i in range(n * 2):
        repo, msg = lines[i % n]
        rest = clip(msg, max(4, 34 - len(repo) - 2))
        rows.append(f'<text x="102" y="{37.6 + i * step:.2f}" font-size="2.6" font-family="{MONO}">'
                    f'<tspan fill="#7ee787">{esc(repo)}:</tspan><tspan fill="#c9f7d0"> {esc(rest)}</tspan></text>')
    b.append(f'<g clip-path="url(#scr)"><g class="scroll" style="animation-duration:{n * 2.2:.1f}s">'
             f'{"".join(rows)}</g></g>')
    b.append(r(127, 59, 6, 3, "#2b2f3a") + r(121, 62, 18, 1, "#2b2f3a"))

    # mug + steam
    b.append(r(150, 58, 5, 5, CREAM) + r(155, 59, 1.5, 1, CREAM) + r(156, 59, 1, 3.2, CREAM) + r(155, 61.4, 1.5, 1, CREAM))
    for i, sxp in enumerate((151, 153)):
        b.append(r(sxp, 54.5, .8, 2.2, "#c9d1d9", f' class="steam" style="animation-delay:{i * 1.2}s"'))

    # chair
    C = "#2b303b"
    b.append(r(142, 55, 5, 15, C) + r(130, 69, 20, 3, C) + r(139, 72, 2, 7, C) + r(131, 79, 18, 1.5, C)
             + r(131, 80.5, 2, 1.5, "#1b1f27") + r(147, 80.5, 2, 1.5, "#1b1f27"))

    # plant (sways)
    G, G2 = "#2e8b3e", "#3fb950"
    leaves = (r(49.5, 57, 1, 15, G) + r(43, 61, 6, 2, G2) + r(51, 59, 6, 2, G2) + r(44, 66, 5, 2, G)
              + r(51, 64, 7, 2, G) + r(48, 55, 4, 2, G2))
    b.append(f'<g>{leaves}<animateTransform attributeName="transform" type="rotate" '
             f'values="0 50 72;1.5 50 72;0 50 72;-1.5 50 72;0 50 72" dur="7s" repeatCount="indefinite"/></g>')
    b.append(r(44, 72, 12, 2, "#8b4513") + r(45, 74, 10, 8, "#a0522d"))

    # sleeping cat
    O, D, L = "#f4a259", "#d9823b", "#f7c59f"
    b.append(r(173, 80, 10, 2, O) + r(173, 80, 2, 2, D))
    b.append(f'<rect x="182" y="77" width="18" height="5" fill="{O}">'
             '<animate attributeName="y" values="77;76.3;77" dur="3s" repeatCount="indefinite"/>'
             '<animate attributeName="height" values="5;5.7;5" dur="3s" repeatCount="indefinite"/></rect>')
    b.append(r(186, 78.2, 1, 2.5, D) + r(190, 78.2, 1, 2.5, D) + r(194, 78.2, 1, 2.5, D))
    b.append(r(198, 75, 8, 7, O) + r(198, 73, 2, 2, O) + r(204, 73, 2, 2, O)
             + r(198.6, 73.8, .8, 1.2, L) + r(204.6, 73.8, .8, 1.2, L))
    b.append(r(199.4, 78, 2, .6, "#5a3a1a") + r(202.6, 78, 2, .6, "#5a3a1a")
             + r(201.6, 79.6, .8, .6, "#e07a5f") + r(199, 81, 3, 1, L))
    b.append(t(208, 74, "z", 4, "#8b949e", PX, ' class="z"'))
    b.append(t(208, 74, "Z", 3, "#8b949e", PX, ' class="z" style="animation-delay:1.6s"'))

    b.append(t(216, 108, f"updated {now:%d %b %H:%M}", 2.2, "#8a6a55", MONO, ' text-anchor="end"'))

    css = ROOM_CSS + "@keyframes scroll{from{transform:translateY(0)}to{transform:translateY(-%.2fpx)}}" % (n * step)
    defs = ('<clipPath id="win"><rect x="10" y="15" width="46" height="39"/></clipPath>'
            '<clipPath id="scr"><rect x="100" y="34.6" width="60" height="22"/></clipPath>'
            '<clipPath id="room"><rect width="220" height="110" rx="3"/></clipPath>')
    body = f'<g clip-path="url(#room)">{"".join(b)}</g>'
    return svg(880, 440, body, css, title=f"Pixel room of {d['login']}", viewbox="0 0 220 110",
               defs=defs, crisp=True)


# --------------------------------------------------------------------------- cards
CARD_CSS = """
.blink{animation:blink 1s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
.pop{animation:pop .6s ease-out both}
@keyframes pop{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.dash{animation:dash 1.6s linear infinite}
@keyframes dash{to{stroke-dashoffset:-24}}
"""


def identicon(seed: str):
    h = hashlib.md5(seed.encode()).digest()
    grid = []
    for row in range(7):
        half = [(h[(row * 4 + c) % 16] >> (c % 3)) & 1 for c in range(4)]
        if row in (0, 6):
            half[0] = 0
        grid.append(half[:3] + [half[3]] + half[:3][::-1])
    if sum(map(sum, grid)) < 8:
        grid[3] = [0, 1, 1, 1, 1, 1, 0]
    return grid, h


def pixel_sprite(seed, x, y, cell, color):
    grid, h = identicon(seed)
    light = mix(color, "#ffffff", .55)
    out = []
    for j, row in enumerate(grid):
        for i, v in enumerate(row):
            if v:
                c = light if (h[(j + min(i, 6 - i)) % 16] % 4 == 0) else color
                out.append(r(x + i * cell, y + j * cell, cell, cell, c))
    return "".join(out)


def build_about(d, cfg):
    W = 860
    name = cfg.get("display_name") or d["name"] or d["login"]
    bio = (cfg.get("tagline") or d.get("bio") or "").strip()
    if cfg.get("show_current_repo", True) and d.get("current_repo"):
        bio = f"{bio} Working on {d['current_repo']} right now.".strip()
    lines = textwrap.wrap(bio, 56, break_on_hyphens=False)[:3]
    meta = " · ".join(str(x) for x in [
        cfg["location"]["name"], cfg.get("school"), f"{d['followers']} followers",
        f"{d['repo_count']} repositories", f"★ {d['stars']} stars"] if x)
    meta_y = 132 + len(lines) * 26 + 8
    H = max(220, meta_y + 40)

    b = [r(1, 1, W - 2, H - 2, CARD, f' rx="12" stroke="{BORDER}" stroke-width="1.5"')]
    b.append(f'<text x="36" y="56" font-size="20" fill="{GREEN}" font-family="{PX}" textLength="112" '
             f'lengthAdjust="spacingAndGlyphs">&gt; ABOUT</text>')
    b.append(r(156, 40, 10, 18, GREEN, ' class="blink"'))
    b.append(f'<g class="pop">{t(36, 104, name, 31, TEXT, SANS, " font-weight=\"800\"")}</g>')
    for i, line in enumerate(lines):
        b.append(f'<g class="pop" style="animation-delay:{.15 + i * .1:.2f}s">'
                 f'{t(36, 138 + i * 26, line, 19, "#c9d1d9", SANS)}</g>')
    b.append(f'<g class="pop" style="animation-delay:.5s">{t(36, meta_y + 8, meta, 14, MUTED)}</g>')

    ax, ay, size = W - 40 - 132, (H - 132) / 2, 132
    b.append(r(ax, ay, size, size, "#0d1117", ' stroke="#f0f6fc" stroke-width="5"'))
    if d.get("avatar"):
        b.append(f'<image x="{ax + 6}" y="{ay + 6}" width="{size - 12}" height="{size - 12}" '
                 f'preserveAspectRatio="xMidYMid slice" style="image-rendering:pixelated" href="{d["avatar"]}"/>')
    else:
        b.append(pixel_sprite(d["login"], ax + 13.5, ay + 13.5, 15, GREEN))
    return svg(W, H, "".join(b), CARD_CSS, title=f"About {name}")


def build_stats(d):
    W, H = 860, 116
    items = [(d["commits"], "COMMITS"), (d["prs"], "PULL REQS"),
             (d["stars"], "STARS"), (f'{d["best_streak"]}D', "BEST STREAK")]
    b = [r(1, 1, W - 2, H - 2, CARD, f' rx="12" stroke="{BORDER}" stroke-width="1.5"')]
    col = (W - 72) / 4
    for i, (v, label) in enumerate(items):
        x = 36 + i * col
        v = f"{v:,}" if isinstance(v, int) else v
        b.append(f'<g class="pop" style="animation-delay:{i * .12:.2f}s">'
                 f'{t(x, 64, v, 40, TEXT, PX)}{t(x, 94, label, 16, MUTED, PX)}</g>')
    return svg(W, H, "".join(b), CARD_CSS, title="GitHub stats")


def build_header(title):
    W, H = 860, 60
    tl = (len(title) + 2) * 20
    b = [f'<text x="20" y="40" font-size="28" fill="{GREEN}" font-family="{PX}" textLength="{tl}" '
         f'lengthAdjust="spacingAndGlyphs">&gt; {esc(title)}</text>',
         f'<line x1="{20 + tl + 20}" y1="30" x2="{W - 10}" y2="30" stroke="{BORDER}" stroke-width="3" '
         f'stroke-dasharray="6 6" class="dash"/>']
    return svg(W, H, "".join(b), CARD_CSS, title=title)


def build_card(p, idx):
    W, H = 420, 164
    color = p["color"] or "#8b949e"
    b = [r(1, 1, W - 2, H - 2, CARD, f' rx="10" stroke="{BORDER}" stroke-width="1.5"')]
    b.append(r(18, 32, 100, 100, mix(color, CARD, .28), ' rx="8"'))
    b.append(f'<g>{pixel_sprite(p["name"], 29.5, 43.5, 11, color)}'
             f'<animateTransform attributeName="transform" type="translate" values="0 0;0 -3;0 0" '
             f'dur="2.4s" begin="{idx * .45:.2f}s" repeatCount="indefinite"/></g>')
    b.append(t(136, 50, clip(p["name"], 28), 15, TEXT, MONO, ' font-weight="700"'))
    desc = textwrap.wrap(p["desc"] or "No description yet.", 38, break_on_hyphens=False)
    if len(desc) > 3:
        desc = desc[:3]
        desc[2] = clip(desc[2] + " …", 38) if len(desc[2]) < 37 else desc[2][:36].rstrip() + "…"
    for i, line in enumerate(desc):
        b.append(t(136, 77 + i * 19, line, 13.5, SOFT, SANS))
    b.append(sprite(STAR, 136, 129, 2.2, GREEN, ' shape-rendering="crispEdges"'))
    b.append(t(152, 140, p["stars"], 15, GREEN, MONO, ' font-weight="700"'))
    if p.get("lang"):
        b.append(t(W - 18, 140, p["lang"], 12.5, MUTED, MONO, ' text-anchor="end"'))
        b.append(f'<circle cx="{W - 18 - len(p["lang"]) * 7.6 - 10:.1f}" cy="135.5" r="5" fill="{color}"/>')
    return svg(W, H, "".join(b), CARD_CSS, title=p["name"])


def build_activity(cal, total):
    W = 860
    cell, gap = 11, 3
    step = cell + gap
    weeks = math.ceil(len(cal) / 7) if cal else 53
    ox = (W - weeks * step + gap) / 2
    H = 46 + 7 * step + 40
    nonzero = sorted(c for _, c in cal if c > 0)

    def level(c):
        if c == 0 or not nonzero:
            return 0
        qs = [nonzero[int(len(nonzero) * q)] for q in (.25, .5, .75)]
        return 1 + sum(c > q for q in qs)

    colors = ["#21262d", "#0e4429", "#006d32", "#26a641", "#39d353"]
    b = [r(1, 1, W - 2, H - 2, CARD, f' rx="12" stroke="{BORDER}" stroke-width="1.5"')]
    b.append(t(ox, 30, f"{total:,} contributions in the last year", 13, MUTED))
    # place each day by its real weekday, starting a new column on Sundays
    col, out = 0, {}
    for i, (day, c) in enumerate(cal):
        wd = (dt.date.fromisoformat(day).weekday() + 1) % 7
        if i and wd == 0:
            col += 1
        out.setdefault(col, []).append(r(ox + col * step, 44 + wd * step, cell, cell, colors[level(c)]))
    for c_i, rects in out.items():
        b.append(f'<g class="pop" style="animation-delay:{c_i * .02:.2f}s">{"".join(rects)}</g>')
    ly = 44 + 7 * step + 16
    lx = W - ox - 5 * step - 44
    b.append(t(lx - 8, ly + 9, "less", 11, MUTED, MONO, ' text-anchor="end"'))
    for i, c in enumerate(colors):
        b.append(r(lx + i * step, ly, cell, cell, c))
    b.append(t(lx + 5 * step + 4, ly + 9, "more", 11, MUTED))
    return svg(W, H, "".join(b), CARD_CSS, title="Contribution activity", crisp=True)


# --------------------------------------------------------------------------- README
def render_readme(d, cfg):
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    cards = []
    for p in d["projects"]:
        cards.append(f'  <a href="{esc(p["url"])}"><img src="./assets/projects/{slug(p["name"])}.svg" '
                     f'width="49%" alt="{esc(p["name"])}" /></a>')
    projects = '<p align="center">\n' + "\n".join(cards) + "\n</p>" if cards else ""
    links = cfg.get("links", {})
    parts = []
    for key, label in (("github", "GitHub"), ("linkedin", "LinkedIn"), ("portfolio", "Portfolio"), ("email", "Email")):
        val = (links.get(key) or "").strip()
        if val:
            href = f"mailto:{val}" if key == "email" and not val.startswith("mailto:") else val
            parts.append(f"[{label}]({href})")
    activity = ('<img src="./assets/header-activity.svg" width="100%" alt="Activity" />\n\n'
                '<img src="./assets/activity.svg" width="100%" alt="Contribution grid" />'
                if cfg.get("show_activity", True) else "")
    out = (tpl.replace("{{LOGIN}}", cfg["login"])
              .replace("{{LOCATION}}", cfg["location"]["name"])
              .replace("{{LINKS}}", " · ".join(parts))
              .replace("{{PROJECTS}}", projects)
              .replace("{{ACTIVITY}}", activity))
    # Cache-busting: GitHub caches README images, so point them at raw URLs with a
    # version stamp that changes on every run. The profile then shows fresh images.
    base = f"https://raw.githubusercontent.com/{cfg['login']}/{cfg['login']}/{cfg.get('branch', 'main')}/assets/"
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M")
    out = re.sub(r'src="\./assets/([^"?]+\.svg)"', lambda m: f'src="{base}{m.group(1)}?v={stamp}"', out)
    README_PATH.write_text(out, encoding="utf-8")


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", help="use sample data, no GitHub token needed")
    ap.add_argument("--weather", choices=["clear", "cloudy", "fog", "rain", "snow", "storm"])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--night", action="store_true")
    g.add_argument("--day", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    tz = ZoneInfo(cfg["location"].get("timezone", "UTC"))
    now = dt.datetime.now(tz)

    if args.demo:
        d = demo_data(cfg)
    else:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not token:
            sys.exit("GITHUB_TOKEN is required (or run with --demo).")
        d = fetch_live(cfg, token)

    wx = {"kind": "clear", "temp": None, "night": not (7 <= now.hour < 19)}
    if not args.demo:
        try:
            wx = fetch_weather(cfg["location"])
        except Exception as exc:  # noqa: BLE001
            print(f"[weather] {exc} — using a clear sky", file=sys.stderr)
    if args.weather:
        wx["kind"] = args.weather
    if args.night or args.day:
        wx["night"] = args.night

    save("room.svg", build_room(d, wx, now, cfg))
    save("about.svg", build_about(d, cfg))
    save("stats.svg", build_stats(d))
    save("header-projects.svg", build_header("PROJECTS"))
    save("header-activity.svg", build_header("ACTIVITY"))
    save("activity.svg", build_activity(d["calendar"], d.get("calendar_total", 0)))
    proj_dir = ASSETS / "projects"
    if proj_dir.exists():
        for old in proj_dir.glob("*.svg"):
            old.unlink()
    for i, p in enumerate(d["projects"]):
        save(f"projects/{slug(p['name'])}.svg", build_card(p, i))
    render_readme(d, cfg)

    print(f"OK — {len(d['projects'])} projects, {len(d['languages'])} languages, "
          f"{len(d['recent_commits'])} commits on the monitor, weather: {wx}")


if __name__ == "__main__":
    main()