"""Kestrel blog: a daily market wrap from the site's own end-of-day data, plus hand-written posts.

Run by kestrel-deploy.yml after build_data.py:
    python kestrel/pipeline/blog.py --archive archive/blog --site https://<owner>.github.io/<repo>

What it does
  1. Works out the facts for the latest session (indices, breadth, sectors, movers, new highs,
     results, IPO listings) from kestrel/data/*.json and saves them to archive/blog/<date>.json.
     A post is never overwritten, except a provisional one once final data is in.
  2. Renders every saved wrap and every hand-written post in pipeline/blog_posts/ into
     kestrel/blog/, plus the blog index, an RSS feed and kestrel/sitemap.xml.

Only public end-of-day data goes in: no picks, trade levels or anything from the private page.
Posts state facts and never say buy or sell.
"""
import argparse
import datetime as dt
import hashlib
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # kestrel/
DATA = ROOT / "data"
OUT = ROOT / "blog"
POSTS_SRC = Path(__file__).resolve().parent / "blog_posts"
TURN_MIN = 10          # ₹ Cr: same liquidity rule as the site (Kestrel.rules.good)
MAIN_PAGES = ["index.html", "screener.html", "screener.html?view=sectors", "funds.html", "ipo.html", "learn.html", "guide.html", "blog/"]


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def load(name):
    p = DATA / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def nf(v, d=0):
    if v is None:
        return "--"
    s = f"{abs(v):,.{d}f}"
    # Indian grouping for whole part (12,34,567)
    whole, _, frac = s.replace(",", "").partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        whole = head + "," + tail
    return ("-" if v < 0 else "") + whole + ("." + frac if frac else "")


def pct(v, d=1):
    if v is None:
        return "--"
    return ("+" if v > 0 else "−" if v < 0 else "") + f"{abs(v):.{d}f}%"


def long_date(iso):
    d = dt.date.fromisoformat(iso)
    return f"{d.strftime('%A')}, {d.day} {d.strftime('%B %Y')}"


def short_date(iso):
    d = dt.date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%b %Y')}"


def pts(v):
    """Weekly change in percentage points, in words."""
    return "unchanged in a week" if abs(v) < 0.05 else f"{'up' if v > 0 else 'down'} {abs(v):.1f} pts in a week"


def good(r):
    return r.get("cap") != "MI" and (r.get("turnover") or 0) >= TURN_MIN


# ---------------------------------------------------------------- facts for one session
def facts():
    d = load("IN-daily.json")
    if not d or not d.get("rows"):
        return None
    session = d["session"]
    rows = d["rows"]
    try:
        g = dt.datetime.fromisoformat(str(d.get("generated")).replace("Z", "+00:00"))
        age = dt.datetime.now(dt.timezone.utc) - (g if g.tzinfo else g.replace(tzinfo=dt.timezone.utc))
    except ValueError:
        age = None
    if age is None or age > dt.timedelta(hours=36):
        print("blog: data is not fresh, no new post")
        return None
    ist = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    if session == ist.date().isoformat() and dt.time(9, 0) <= ist.time() < dt.time(15, 45):
        print("blog: market still open, no post yet")
        return None
    prov = bool(d.get("provisional")) and (d["provisional"] or {}).get("date") == session
    up = sum(1 for r in rows if (r.get("chg") or 0) > 0)
    down = sum(1 for r in rows if (r.get("chg") or 0) < 0)
    br = {b["key"]: b for b in d.get("breadth", [])}

    def brv(k):
        b = br.get(k)
        if not b:
            return None
        h = b.get("history") or []
        return {"v": b.get("value"), "d5": round(b["value"] - h[-6], 1) if len(h) >= 6 and h[-6] is not None and b.get("value") is not None else None}

    liq = [r for r in rows if good(r) and r.get("chg") is not None]
    mv = lambda r: {"t": r["ticker"], "n": r.get("name") or r["ticker"], "s": r.get("sector") or "", "c": r["chg"], "rs": r.get("rs"), "cap": r.get("cap")}
    gain = [mv(r) for r in sorted(liq, key=lambda r: -r["chg"])[:5] if r["chg"] > 0]
    lose = [mv(r) for r in sorted(liq, key=lambda r: r["chg"])[:5] if r["chg"] < 0]
    highs = [r for r in liq if r.get("from52") is not None and r["from52"] >= -0.5 and r["chg"] > 0]
    highs_top = [mv(r) for r in sorted(highs, key=lambda r: -(r.get("rs") or 0))[:8]]

    # Results: the move on the results day (e0) or the day after (e2) when results came after the close.
    days = sorted({r["lastEarn"] for r in rows if r.get("lastEarn") and r["lastEarn"] <= session})
    recent = set(days[-2:]) if days else set()
    res = []
    for r in rows:
        if r.get("lastEarn") not in recent or r.get("cap") == "MI":
            continue
        move = r.get("e0") if r["lastEarn"] == session else r.get("e2")
        if move is not None and abs(move) >= 4 and (r.get("turnover") or 0) >= TURN_MIN:
            res.append({**mv(r), "c": move, "day": r["lastEarn"]})
    res.sort(key=lambda x: -abs(x["c"]))
    end = (dt.date.fromisoformat(session) + dt.timedelta(days=7)).isoformat()
    upcoming = sorted(({"t": r["ticker"], "n": r.get("name") or r["ticker"], "d": r["nextEarn"], "cap": r["cap"]} for r in rows
                       if r.get("nextEarn") and session < r["nextEarn"] <= end and r.get("cap") in ("LC", "MC")), key=lambda x: (x["d"], x["t"]))

    sec = load("IN-sectoridx.json") or {}
    srows = [x for x in sec.get("rows", []) if x.get("kind") == "sector" and x.get("date") == session and (x.get("ret") or {}).get("1D") is not None]
    srows.sort(key=lambda x: -x["ret"]["1D"])
    s1 = lambda x: {"n": x.get("short") or x["name"], "c": x["ret"]["1D"], "g3": (x.get("gap") or {}).get("3M"), "trend": x.get("trend")}
    sec_top, sec_low = [s1(x) for x in srows[:3]], [s1(x) for x in srows[-3:][::-1]]
    strong = sorted((x for x in srows if (x.get("gap") or {}).get("3M") is not None), key=lambda x: -x["gap"]["3M"])[:3]

    ipo = load("IN-ipo.json") or {}
    lists = [{"n": re.sub(r" Limited$", "", x.get("company") or x["symbol"], flags=re.I), "sme": bool(x.get("sme")), "p": x.get("price"), "g": x.get("gain"), "go": x.get("gainOpen")}
             for x in (ipo.get("history") or {}).get("recent", []) if x.get("listed") == session and x.get("gain") is not None]

    return {
        "session": session, "provisional": prov, "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "indices": [{"n": x["name"], "v": x.get("value"), "c": x.get("chg")} for x in d.get("indices", [])],
        "up": up, "down": down, "total": len(rows),
        "breadth": {k: brv(k) for k in ("e20", "e200", "hi52", "bo")},
        "gain": gain, "lose": lose, "highs": len(highs), "highsTop": highs_top,
        "results": res[:8], "upcoming": upcoming[:12],
        "secTop": sec_top, "secLow": sec_low, "secStrong": [s1(x) for x in strong],
        "ipos": lists,
    }


def save_facts(f, archive: Path):
    archive.mkdir(parents=True, exist_ok=True)
    p = archive / f"{f['session']}.json"
    if p.exists():
        old = json.loads(p.read_text(encoding="utf-8"))
        if not old.get("provisional") or f["provisional"]:
            return False       # final post already there, or both provisional: keep the first
    p.write_text(json.dumps(f, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


# ---------------------------------------------------------------- writing the wrap
def pick(seed, options):
    """Same phrasing for the same day on every rebuild, different across days."""
    h = int(hashlib.sha1(seed.encode()).hexdigest(), 16)
    return options[h % len(options)]


def stock_link(t, label=None):
    return f'<a href="screener.html?stock={esc(t)}">{esc(label or t)}</a>'


def wrap(f):
    s = f["session"]
    nifty = next((x for x in f["indices"] if x["n"] == "Nifty 50"), None)
    c = (nifty or {}).get("c") or 0
    dirw = "rises" if c > 0.05 else "falls" if c < -0.05 else "ends flat"
    lead = f["secTop"][0]["n"] if f["secTop"] and f["secTop"][0]["c"] > 0 else None
    lag = f["secLow"][0]["n"] if f["secLow"] and f["secLow"][0]["c"] < 0 else None
    tail = f", {lead} leads" if lead and c >= 0 else f", {lag} lags" if lag else ""
    title = f"Market close, {short_date(s)}: Nifty {dirw}{' ' + pct(abs(c), 2).lstrip('+') if dirw != 'ends flat' else ''}{tail}"
    ratio = f["up"] / max(1, f["down"])
    mood = "broad buying" if ratio >= 1.5 else "more stocks up than down" if ratio > 1.05 else "heavy selling" if ratio <= 0.5 else "more stocks down than up" if ratio < 0.95 else "an even split"
    e200 = (f["breadth"].get("e200") or {})
    desc = f"Nifty 50 {pct(c, 2)} on {short_date(s)}. {nf(f['up'])} NSE stocks rose and {nf(f['down'])} fell; {nf(f['highs'])} liquid stocks closed at a 52-week high."

    p = []
    open_ = pick(s + "o", ["The Nifty 50 closed at {v} on {d}, {c}.", "On {d} the Nifty 50 finished at {v}, {c}.", "{d}: the Nifty 50 ended the session at {v}, {c}."])
    cw = "up " + pct(c, 2).lstrip("+") if c > 0.005 else "down " + pct(c, 2).lstrip("−") if c < -0.005 else "unchanged"
    if nifty:
        p.append(f"<p class=\"lede\">{open_.format(v=nf(nifty['v'], 1), d=long_date(s), c=cw)} Across the {nf(f['total'])} NSE stocks we track, {nf(f['up'])} rose and {nf(f['down'])} fell: {mood}."
                 + (f" {nf(e200['v'], 0)}% of stocks are above their 200-day average" + (f", {pts(e200['d5'])}." if e200.get('d5') is not None else ".") if e200.get("v") is not None else "") + "</p>")
    if f.get("provisional"):
        p.append('<p class="b-note">Built from provisional prices: the official end-of-day figures were not out yet. Volume-based numbers can change slightly.</p>')

    if f["indices"]:
        p.append("<h2>Indices</h2><table class=\"b-t\"><thead><tr><th>Index</th><th>Close</th><th>Change</th></tr></thead><tbody>"
                 + "".join(f"<tr><td>{esc(x['n'])}</td><td>{nf(x['v'], 1)}</td><td class=\"{'pos' if (x['c'] or 0) > 0 else 'neg' if (x['c'] or 0) < 0 else ''}\">{pct(x['c'], 2)}</td></tr>" for x in f["indices"]) + "</tbody></table>")

    if f["secTop"]:
        st = ", ".join(f"{esc(x['n'])} ({pct(x['c'], 2)})" for x in f["secTop"])
        sl = ", ".join(f"{esc(x['n'])} ({pct(x['c'], 2)})" for x in f["secLow"])
        h2 = pick(s + "s", ["Sectors", "Where the money went", "Sector moves"])
        p.append(f"<h2>{h2}</h2><p>Best NSE sector indices on the day: {st}. Weakest: {sl}.</p>")
        if f["secStrong"]:
            p.append("<p>Over three months the strongest sectors against the Nifty 500 are " + ", ".join(f"{esc(x['n'])} ({'+' if x['g3'] > 0 else ''}{x['g3']:.1f} pts)" for x in f["secStrong"])
                     + '. See every sector on the <a href="screener.html?view=sectors">Sectors scorecard</a>.</p>')

    if f["gain"] or f["lose"]:
        li = lambda xs: "".join(f"<li>{stock_link(x['t'])} <span class=\"{'pos' if x['c'] > 0 else 'neg'}\">{pct(x['c'], 1)}</span> <small>{esc(x['s'])}</small></li>" for x in xs)
        p.append("<h2>Biggest moves</h2><p>Among liquid stocks (no micro caps, ₹10 Cr+ traded):</p><div class=\"b-cols\">"
                 + (f"<div><h3>Up</h3><ul class=\"b-l\">{li(f['gain'])}</ul></div>" if f["gain"] else "")
                 + (f"<div><h3>Down</h3><ul class=\"b-l\">{li(f['lose'])}</ul></div>" if f["lose"] else "") + "</div>")

    hi = f["breadth"].get("hi52") or {}
    if f["highs"]:
        p.append(f"<h2>New 52-week highs</h2><p>{nf(f['highs'])} liquid stock{'s' if f['highs'] != 1 else ''} closed higher at or near a 52-week high."
                 + (" The strongest by RS rank: " + ", ".join(stock_link(x["t"]) + (f" (RS {x['rs']})" if x.get("rs") else "") for x in f["highsTop"]) + "." if f["highsTop"] else "")
                 + ' <a href="screener.html?preset=high52">See the full list</a>.</p>')
    elif hi.get("v") is not None:
        p.append(f"<h2>New 52-week highs</h2><p>No liquid stock closed at a fresh 52-week high. {nf(hi['v'], 0)}% of stocks are within 5% of one.</p>")

    if f["results"] or f["upcoming"]:
        p.append("<h2>Results</h2>")
        if f["results"]:
            p.append("<p>Stocks that moved 4% or more on their latest quarterly results:</p><ul class=\"b-l\">"
                     + "".join(f"<li>{stock_link(x['t'])} <span class=\"{'pos' if x['c'] > 0 else 'neg'}\">{pct(x['c'], 1)}</span> <small>{esc(x['s'])} · results {short_date(x['day'])}</small></li>" for x in f["results"]) + "</ul>")
        if f["upcoming"]:
            p.append("<p>Large and mid caps with results due in the next week: "
                     + ", ".join(f"{stock_link(x['t'])} ({dt.date.fromisoformat(x['d']).day} {dt.date.fromisoformat(x['d']).strftime('%b')})" for x in f["upcoming"]) + ".</p>")

    if f["ipos"]:
        p.append("<h2>IPO listings</h2><ul class=\"b-l\">" + "".join(
            f"<li><b>{esc(x['n'])}</b>{' <small>SME</small>' if x['sme'] else ''}: issue ₹{nf(x['p'])}, listing-day close <span class=\"{'pos' if x['g'] > 0 else 'neg'}\">{pct(x['g'], 1)}</span> against the issue price</li>" for x in f["ipos"])
            + '</ul><p><a href="ipo.html">All IPOs and demand figures</a>.</p>')

    e20 = f["breadth"].get("e20") or {}
    if e20.get("v") is not None:
        p.append(f"<h2>Breadth</h2><p>{nf(e20['v'], 0)}% of stocks are above their 20-day average"
                 + (f" ({pts(e20['d5'])})" if e20.get("d5") is not None else "")
                 + (f" and {nf(e200['v'], 0)}% above their 200-day average." if e200.get("v") is not None else ".")
                 + ' <a href="learn.html#market">How to read breadth</a>.</p>')

    p.append('<p class="b-how">This summary is written automatically each evening from Kestrel\'s end-of-day data. It describes what happened; it is not advice to buy or sell anything.</p>')
    return {"slug": f"market-close-{s}", "title": title, "desc": desc, "date": s, "kind": "Market close", "body": "\n".join(p)}


# ---------------------------------------------------------------- hand-written posts
def hand_posts():
    out = []
    for p in sorted(POSTS_SRC.glob("*.html")):
        txt = p.read_text(encoding="utf-8")
        m = re.match(r"\s*<!--\s*(\{.*?\})\s*-->", txt, re.S)
        if not m:
            continue
        meta = json.loads(m.group(1))
        out.append({"slug": p.stem, "title": meta["title"], "desc": meta["description"], "date": meta["date"], "kind": meta.get("kind", "Guide"), "body": txt[m.end():].strip()})
    return out


# ---------------------------------------------------------------- page shell
def shell():
    """Header, bottom nav and footer taken from learn.html, so the blog always matches the site."""
    src = (ROOT / "learn.html").read_text(encoding="utf-8")
    head = re.search(r"<link rel=\"preconnect\".*?<link rel=\"stylesheet\" href=\"assets/styles.css\" />", src, re.S).group(0)
    top = re.search(r"<header class=\"k-top\">.*?</header>", src, re.S).group(0)
    bnav = re.search(r"<nav class=\"k-bnav\".*?</nav>", src, re.S).group(0)
    foot = re.search(r"<footer class=\"k-foot\">.*?</footer>", src, re.S).group(0)
    return head, top, bnav, foot


def page(site, path, title, desc, body, head, top, bnav, foot, og="article", ld=None):
    url = f"{site}/{path}"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <base href="../" />
  <meta name="theme-color" content="#f6f7fb" />
  <title>{esc(title)} · Kestrel</title>
  <meta name="description" content="{esc(desc)}" />
  <link rel="canonical" href="{esc(url)}" />
  <link rel="alternate" type="application/rss+xml" title="Kestrel blog" href="{esc(site)}/blog/feed.xml" />
  <meta property="og:type" content="{og}" />
  <meta property="og:site_name" content="Kestrel" />
  <meta property="og:title" content="{esc(title)}" />
  <meta property="og:description" content="{esc(desc)}" />
  <meta property="og:url" content="{esc(url)}" />
  <link rel="icon" type="image/svg+xml" href="assets/logo.svg" />
  {head}
  <script>try{{document.documentElement.dataset.theme=localStorage.getItem("kestrel-theme")||"light"}}catch(e){{}}</script>
  {('<script type="application/ld+json">' + json.dumps(ld, ensure_ascii=False).replace("<", "\\u003c") + '</script>') if ld else ''}
</head>
<body class="has-bnav" data-page="blog">
  <a class="skip-link" href="{esc(path)}#main-content">Skip to main content</a>
  {top}
  <main id="main-content" class="b-wrap">
{body}
  </main>
  {foot}
  {bnav}
  <script src="assets/data.js"></script>
  <script src="assets/shell.js"></script>
  <script src="assets/theme.js"></script>
</body>
</html>
"""


def render(site, archive: Path):
    head, top, bnav, foot = shell()
    posts = hand_posts()
    for p in sorted(archive.glob("*.json")):
        try:
            posts.append(wrap(json.loads(p.read_text(encoding="utf-8"))))
        except (ValueError, KeyError, TypeError) as e:
            print("skip", p.name, e)
    posts.sort(key=lambda x: (x["date"], x["kind"] != "Market close"), reverse=True)
    OUT.mkdir(exist_ok=True)
    keep = set()
    for i, x in enumerate(posts):
        newer = posts[i - 1] if i > 0 else None
        older = posts[i + 1] if i + 1 < len(posts) else None
        nav = '<nav class="b-pn">' + (f'<a href="blog/{older["slug"]}.html">← {esc(older["title"])}</a>' if older else "<span></span>") + (f'<a href="blog/{newer["slug"]}.html">{esc(newer["title"])} →</a>' if newer else "") + "</nav>"
        body = f"""    <p class="b-crumb"><a href="blog/">Blog</a> · {esc(x['kind'])}</p>
    <article class="b-post">
      <h1>{esc(x['title'])}</h1>
      <p class="b-meta"><time datetime="{x['date']}">{long_date(x['date'])}</time></p>
{x['body']}
    </article>
    {nav}"""
        ld = {"@context": "https://schema.org", "@type": "Article", "headline": x["title"], "description": x["desc"], "datePublished": x["date"], "dateModified": x["date"],
              "author": {"@type": "Organization", "name": "Kestrel"}, "publisher": {"@type": "Organization", "name": "Kestrel"}, "mainEntityOfPage": f"{site}/blog/{x['slug']}.html"}
        (OUT / f"{x['slug']}.html").write_text(page(site, f"blog/{x['slug']}.html", x["title"], x["desc"], body, head, top, bnav, foot, ld=ld), encoding="utf-8")
        keep.add(f"{x['slug']}.html")
    for old in OUT.glob("*.html"):
        if old.name not in keep and old.name != "index.html":
            old.unlink()

    def card(x):
        return f'<li><a href="blog/{x["slug"]}.html"><small>{esc(x["kind"])} · {short_date(x["date"])}</small><b>{esc(x["title"])}</b><span>{esc(x["desc"])}</span></a></li>'
    guides = [x for x in posts if x["kind"] != "Market close"]
    wraps = [x for x in posts if x["kind"] == "Market close"]
    body = f"""    <h1>Kestrel blog</h1>
    <p class="l-lead">A short market close every trading evening, built from end-of-day NSE data, plus plain-English guides to reading the market.</p>
    {('<h2>Guides</h2><ul class="b-list">' + "".join(card(x) for x in guides) + "</ul>") if guides else ""}
    <h2>Market close</h2>
    {('<ul class="b-list">' + "".join(card(x) for x in wraps[:60]) + "</ul>") if wraps else '<p class="caption">The first market close appears after the next trading session.</p>'}
    <p class="caption"><a href="blog/feed.xml">RSS feed</a></p>"""
    (OUT / "index.html").write_text(page(site, "blog/", "Blog: daily market close and guides", "A short summary of the Indian stock market every trading evening, and plain-English guides to breadth, stages, sectors and IPOs.", body, head, top, bnav, foot, og="website"), encoding="utf-8")

    items = "".join(f"<item><title>{esc(x['title'])}</title><link>{esc(site)}/blog/{x['slug']}.html</link><guid>{esc(site)}/blog/{x['slug']}.html</guid><pubDate>{dt.datetime.fromisoformat(x['date'] + 'T18:30:00').strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate><description>{esc(x['desc'])}</description></item>" for x in posts[:40])
    (OUT / "feed.xml").write_text(f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Kestrel blog</title><link>{esc(site)}/blog/</link><description>Daily market close and guides</description>{items}</channel></rss>', encoding="utf-8")

    today = dt.date.today().isoformat()
    urls = [(f"{site}/{p}", today) for p in MAIN_PAGES] + [(f"{site}/blog/{x['slug']}.html", x["date"]) for x in posts]
    (ROOT / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                                      + "".join(f"<url><loc>{esc(u)}</loc><lastmod>{m}</lastmod></url>" for u, m in urls) + "</urlset>", encoding="utf-8")
    print(f"blog: {len(posts)} posts ({len(wraps)} market close, {len(guides)} guides)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", required=True, help="folder that keeps each day's facts, e.g. archive/blog")
    ap.add_argument("--site", required=True, help="public site URL, no trailing slash")
    ap.add_argument("--render-only", action="store_true")
    a = ap.parse_args()
    archive = Path(a.archive)
    if not a.render_only:
        f = facts()
        if f:
            print("saved" if save_facts(f, archive) else "kept", f["session"], "(provisional)" if f["provisional"] else "")
    render(a.site.rstrip("/"), archive)


if __name__ == "__main__":
    main()
