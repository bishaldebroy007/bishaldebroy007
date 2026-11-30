#!/usr/bin/env python3
"""Rebuild the animated SVGs and the generated README blocks from live GitHub data.

What updates by itself:
  * project cards and project list  <- your pinned repositories (falls back to recent repos)
  * skills strip and language row   <- languages and topics found across your public repos
  * hero, terminal, about table     <- your GitHub name, bio, company and location

Everything you edit by hand lives in profile.config.json.

Usage:
  python scripts/update_profile.py                      # live, uses GITHUB_TOKEN if set
  python scripts/update_profile.py --fixture sample.json  # offline test with saved data
"""
import argparse
import json
import os
import random
import re
import sys
import textwrap
import urllib.error
import urllib.request
from collections import Counter
from math import pi, sin
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "profile.config.json").read_text(encoding="utf-8"))
ASSETS = ROOT / "assets"
PROJECT_ASSETS = ASSETS / "projects"

SANS = "'Segoe UI', system-ui, -apple-system, 'Helvetica Neue', Arial, sans-serif"
MONO = "ui-monospace, 'SF Mono', 'Cascadia Code', Consolas, Menlo, 'Courier New', monospace"
CYAN, VIOLET, PINK = "#22d3ee", "#a78bfa", "#f472b6"


# ------------------------------------------------------------------ helpers
def n(x):
    s = f"{x:.4f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def lst(vals):
    return ";".join(n(v) if isinstance(v, (int, float)) else str(v) for v in vals)


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def clean(s):
    """Normalise text pulled from GitHub: no long dashes, single spaces."""
    s = (s or "").replace(chr(0x2014), ",").replace(chr(0x2013), "-")
    return re.sub(r"\s+", " ", s).strip()


def clip(s, limit):
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def slug(name):
    return re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-")


def anim(attr, kt, vals, dur, calc="linear"):
    return (
        f'<animate attributeName="{attr}" keyTimes="{lst(kt)}" values="{lst(vals)}" '
        f'dur="{n(dur)}s" calcMode="{calc}" repeatCount="indefinite"/>'
    )


def wrap_svg(w, h, title, defs, body):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img">\n'
        f"<title>{esc(title)}</title>\n<defs>\n{defs}\n</defs>\n{body}\n</svg>\n"
    )


def write_if_changed(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False
    path.write_text(content, encoding="utf-8")
    return True


def wave_path(width, base, amp, period, bottom):
    pts = [(x, base + amp * sin(2 * pi * x / period)) for x in range(0, width + 1, 10)]
    d = f"M0,{n(bottom)} L" + " L".join(f"{n(px)},{n(py)}" for px, py in pts)
    return d + f" L{n(width)},{n(bottom)} Z"


def dedupe(items):
    seen, out = set(), []
    for it in items:
        k = it.lower()
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out


# ------------------------------------------------------------------ data
GQL = """
query($login:String!){
  user(login:$login){
    name bio company location websiteUrl
    pinnedItems(first:6, types:REPOSITORY){
      nodes{ ... on Repository{
        name description url homepageUrl stargazerCount isArchived
        primaryLanguage{name}
        repositoryTopics(first:6){nodes{topic{name}}}
      } }
    }
    repositories(first:100, ownerAffiliations:OWNER, privacy:PUBLIC, isFork:false,
                 orderBy:{field:PUSHED_AT, direction:DESC}){
      nodes{
        name description url homepageUrl stargazerCount isArchived
        primaryLanguage{name}
        languages(first:6, orderBy:{field:SIZE, direction:DESC}){edges{size node{name}}}
        repositoryTopics(first:6){nodes{topic{name}}}
      }
    }
  }
}
"""


def http_json(url, token=None, payload=None):
    headers = {"User-Agent": "profile-readme-builder", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def repo_from_node(node):
    topics = [t["topic"]["name"] for t in (node.get("repositoryTopics") or {}).get("nodes", [])]
    return {
        "name": node["name"],
        "description": clean(node.get("description")),
        "url": node["url"],
        "homepage": node.get("homepageUrl") or "",
        "language": (node.get("primaryLanguage") or {}).get("name"),
        "topics": topics,
        "stars": node.get("stargazerCount", 0),
        "archived": bool(node.get("isArchived")),
    }


def fetch_graphql(login, token):
    user = http_json("https://api.github.com/graphql", token, {"query": GQL, "variables": {"login": login}})
    if "errors" in user:
        raise RuntimeError(user["errors"])
    u = user["data"]["user"]
    repos, languages = [], Counter()
    for node in u["repositories"]["nodes"]:
        repos.append(repo_from_node(node))
        for edge in node["languages"]["edges"]:
            languages[edge["node"]["name"]] += edge["size"]
    pinned = [repo_from_node(x) for x in u["pinnedItems"]["nodes"] if x.get("name")]
    return {
        "name": u.get("name"), "bio": u.get("bio"), "company": u.get("company"),
        "location": u.get("location"), "website": u.get("websiteUrl"),
        "pinned": pinned, "repos": repos, "languages": dict(languages),
    }


def fetch_rest(login, token=None):
    u = http_json(f"https://api.github.com/users/{login}", token)
    raw = http_json(f"https://api.github.com/users/{login}/repos?per_page=100&sort=pushed&type=owner", token)
    repos, languages = [], Counter()
    for r in raw:
        if r.get("fork"):
            continue
        repos.append({
            "name": r["name"], "description": clean(r.get("description")), "url": r["html_url"],
            "homepage": r.get("homepage") or "", "language": r.get("language"),
            "topics": r.get("topics") or [], "stars": r.get("stargazers_count", 0),
            "archived": bool(r.get("archived")),
        })
        if r.get("language"):
            languages[r["language"]] += max(r.get("size", 1), 1)
    return {
        "name": u.get("name"), "bio": u.get("bio"), "company": u.get("company"),
        "location": u.get("location"), "website": u.get("blog"),
        "pinned": [], "repos": repos, "languages": dict(languages),
    }


def load_data(login, fixture):
    if fixture:
        return json.loads(Path(fixture).read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        try:
            return fetch_graphql(login, token)
        except (urllib.error.URLError, RuntimeError, KeyError) as exc:
            print(f"GraphQL failed ({exc}); falling back to REST (pinned repos unavailable)", file=sys.stderr)
    return fetch_rest(login, token)


# ------------------------------------------------------------------ derived values
def display_name(data):
    return CFG.get("display_name") or clean(data.get("name")) or CFG["username"]


def bio_text(data):
    return re.sub(r"^[^\w]+", "", clean(data.get("bio")))


def company_info(data):
    """Return (display name, link or None) for the company field."""
    raw = clean(data.get("company"))
    if not raw:
        return "", None
    key = raw.lstrip("@")
    shown = CFG.get("org_names", {}).get(key.lower(), key)
    link = f"https://github.com/{key}" if raw.startswith("@") else None
    return shown, link


def pick_projects(data):
    skip = {x.lower() for x in CFG.get("exclude_repos", [])} | {CFG["username"].lower()}
    ok = lambda r: r["name"].lower() not in skip and not r["archived"]
    pinned = [r for r in data.get("pinned", []) if ok(r)]
    pool = pinned or [r for r in data.get("repos", []) if ok(r)][:4]
    return pool[: CFG.get("max_projects", 6)]


def skill_rows(data):
    names = CFG.get("language_names", {})
    exclude = set(CFG.get("exclude_languages", []))
    langs = [names.get(l, l) for l, _ in sorted(data.get("languages", {}).items(), key=lambda kv: -kv[1]) if l not in exclude][:8]
    topic_map = CFG.get("topic_names", {})
    counts = Counter(t for r in data.get("repos", []) for t in r["topics"] if t in topic_map)
    topics = [topic_map[t] for t, _ in counts.most_common()]
    row1 = dedupe(langs + topics + CFG.get("stack_core", []))[: CFG.get("max_skill_pills", 18)]
    row2 = dedupe(CFG.get("practices", []))
    return row1, row2, langs


# ------------------------------------------------------------------ SVG builders
def build_hero(data):
    random.seed(11)
    W, H = 1000, 300
    name = display_name(data)
    roles = dedupe(CFG.get("roles", []) + ([bio_text(data)] if bio_text(data) else []))[:5] or ["Developer"]
    company, _ = company_info(data)
    bits = [clean(data.get("location"))] + [CFG.get("research_org", "")] + [company]
    subtitle = "  |  ".join(b for b in dedupe([b for b in bits if b]))
    size = 64 if len(name) <= 16 else max(30, int(64 * 16 / len(name)))
    defs = f"""
<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#0b1020"/><stop offset="1" stop-color="#111a33"/></linearGradient>
<linearGradient id="tg" gradientUnits="userSpaceOnUse" x1="250" y1="0" x2="750" y2="0" spreadMethod="reflect">
<stop offset="0" stop-color="{CYAN}"/><stop offset="0.5" stop-color="{VIOLET}"/><stop offset="1" stop-color="{PINK}"/>
<animate attributeName="x1" values="250;750;250" dur="8s" repeatCount="indefinite"/>
<animate attributeName="x2" values="750;1250;750" dur="8s" repeatCount="indefinite"/>
</linearGradient>
<radialGradient id="gl"><stop offset="0" stop-color="{CYAN}" stop-opacity="0.22"/><stop offset="1" stop-color="{CYAN}" stop-opacity="0"/></radialGradient>
<linearGradient id="wa" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{CYAN}" stop-opacity="0.35"/><stop offset="1" stop-color="{CYAN}" stop-opacity="0.02"/></linearGradient>
<linearGradient id="wb" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{VIOLET}" stop-opacity="0.35"/><stop offset="1" stop-color="{VIOLET}" stop-opacity="0.02"/></linearGradient>
<pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" stroke="#1f2937" stroke-width="1" opacity="0.55"/></pattern>
<clipPath id="card"><rect width="{W}" height="{H}" rx="18"/></clipPath>
"""
    b = ['<g clip-path="url(#card)">']
    b.append(f'<rect width="{W}" height="{H}" fill="url(#bg)"/><rect width="{W}" height="{H}" fill="url(#grid)"/>')
    b.append(
        '<ellipse cx="500" cy="150" rx="380" ry="120" fill="url(#gl)">'
        '<animate attributeName="rx" values="340;430;340" dur="6s" repeatCount="indefinite"/></ellipse>'
    )
    cols = [CYAN, VIOLET, PINK, "#e5e7eb"]
    for i in range(24):
        x, y = random.randint(20, 980), random.randint(70, 250)
        r = random.choice([1, 1.4, 1.8, 2.4])
        dur = random.uniform(5, 10)
        begin = -random.uniform(0, dur)
        b.append(
            f'<circle cx="{x}" cy="{y}" r="{r}" fill="{cols[i % 4]}" opacity="0">'
            f'<animate attributeName="cy" values="{y};{y - 70}" dur="{n(dur)}s" begin="{n(begin)}s" repeatCount="indefinite"/>'
            f'<animate attributeName="opacity" values="0;0.85;0" dur="{n(dur)}s" begin="{n(begin)}s" repeatCount="indefinite"/></circle>'
        )

    def rings(cx, cy, c1, c2, flip):
        s = -1 if flip else 1
        return (
            f'<g transform="translate({cx},{cy})">'
            f'<g><animateTransform attributeName="transform" type="rotate" from="0" to="{360 * s}" dur="26s" repeatCount="indefinite"/>'
            f'<circle r="72" fill="none" stroke="{c1}" stroke-width="1.5" stroke-dasharray="3 11" opacity="0.8"/>'
            f'<circle cx="72" cy="0" r="4" fill="{c1}"/><circle cx="-72" cy="0" r="2.5" fill="{c2}"/></g>'
            f'<g><animateTransform attributeName="transform" type="rotate" from="0" to="{-360 * s}" dur="17s" repeatCount="indefinite"/>'
            f'<circle r="50" fill="none" stroke="{c2}" stroke-width="1.5" stroke-dasharray="2 9" opacity="0.8"/>'
            f'<circle cx="0" cy="-50" r="3" fill="{c2}"/></g>'
            f'<circle r="7" fill="{c1}" opacity="0.9"><animate attributeName="r" values="5;9;5" dur="3s" repeatCount="indefinite"/>'
            f'<animate attributeName="opacity" values="0.9;0.35;0.9" dur="3s" repeatCount="indefinite"/></circle></g>'
        )

    b.append(rings(880, 140, CYAN, PINK, False))
    b.append(rings(120, 140, VIOLET, CYAN, True))
    b.append(
        f'<path d="{wave_path(1500, 268, 9, 500, H)}" fill="url(#wa)">'
        '<animateTransform attributeName="transform" type="translate" values="0 0;-500 0" dur="10s" repeatCount="indefinite"/></path>'
    )
    b.append(
        f'<path d="{wave_path(1400, 277, 8, 400, H)}" fill="url(#wb)">'
        '<animateTransform attributeName="transform" type="translate" values="-400 0;0 0" dur="7s" repeatCount="indefinite"/></path>'
    )
    b.append(
        '<g opacity="0"><animate attributeName="opacity" from="0" to="1" dur="1.2s" fill="freeze"/>'
        '<animateTransform attributeName="transform" type="translate" values="0 16;0 0" dur="1.2s" fill="freeze"/>'
        f'<text x="500" y="140" text-anchor="middle" font-family="{SANS}" font-size="{size}" font-weight="700" '
        f'letter-spacing="1" fill="url(#tg)">{esc(name)}</text></g>'
    )
    count = len(roles)
    cyc = 3.2 * count
    for i, role in enumerate(roles):
        s, e = i / count, (i + 1) / count
        kt = [0, s, s + 0.03, e - 0.03, e, 1]
        tr = ["0 10", "0 10", "0 0", "0 0", "0 -8", "0 -8"]
        b.append(
            '<g opacity="0">' + anim("opacity", kt, [0, 0, 1, 1, 0, 0], cyc)
            + f'<animateTransform attributeName="transform" type="translate" keyTimes="{lst(kt)}" values="{";".join(tr)}" dur="{n(cyc)}s" repeatCount="indefinite"/>'
            + f'<text x="500" y="196" text-anchor="middle" font-family="{MONO}" font-size="24">'
            f'<tspan fill="#64748b">&gt; </tspan><tspan fill="#e5e7eb">{esc(clip(role, 40))}</tspan>'
            f'<tspan fill="{CYAN}"><animate attributeName="fill-opacity" values="1;0" keyTimes="0;0.5" dur="1s" calcMode="discrete" repeatCount="indefinite"/>_</tspan></text></g>'
        )
    if subtitle:
        b.append(
            '<g opacity="0"><animate attributeName="opacity" from="0" to="1" dur="1s" begin="1.2s" fill="freeze"/>'
            f'<text x="500" y="238" text-anchor="middle" font-family="{SANS}" font-size="14" letter-spacing="1.5" fill="#94a3b8">{esc(clip(subtitle, 90))}</text></g>'
        )
    b.append("</g>")
    b.append(f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="18" fill="none" stroke="#1f2937"/>')
    return wrap_svg(W, H, f"{name}, profile banner", defs, "\n".join(b))


def build_terminal(data):
    W, H = 900, 372
    cw = 9.0
    G, WH, BL, MU = "#7ee787", "#e6edf3", "#79c0ff", "#a5d6ff"
    name = display_name(data)
    bio = bio_text(data) or (CFG.get("roles") or ["developer"])[0]
    company, _ = company_info(data)
    now_bits = [f"Researcher at {CFG['research_org']}"] if CFG.get("research_org") else []
    if company:
        now_bits.append(f"Working at {company}")
    out = [
        clip(f"{name} | {bio}", 88),
        clip(" | ".join(now_bits) or clean(data.get("location")), 88),
        clip("  ".join(CFG.get("focus", [])), 88),
        clip(CFG.get("belief", ""), 88),
    ]
    cmds = ["whoami", "cat now.txt", "ls ./focus", "cat beliefs.txt"]
    colors = [BL, BL, MU, BL]
    lines = []
    for cmd, text, col in zip(cmds, out, colors):
        lines.append(("p", [("$ ", G), (cmd, WH)]))
        lines.append(("o", [(text, col)]))
    lines.append(("p", [("$ ", G)]))

    t, sched = 0.6, []
    for kind, parts in lines:
        txt = "".join(p for p, _ in parts)
        if kind == "p":
            dt = 0.07
            dur = len(txt) * dt
            sched.append((t, dur, dt))
            t += dur + 0.3
        else:
            sched.append((t, 0.5, None))
            t += 0.85
    C = t + 5.0

    defs, body = [], []
    body.append(f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="12" fill="#0d1117" stroke="#30363d"/>')
    body.append('<path d="M0.5 38V12.5a12 12 0 0 1 12-12h875a12 12 0 0 1 12 12V38z" fill="#161b22"/><line x1="0" y1="38" x2="900" y2="38" stroke="#30363d"/>')
    for cx, c in ((24, "#ff5f56"), (46, "#ffbd2e"), (68, "#27c93f")):
        body.append(f'<circle cx="{cx}" cy="19" r="6" fill="{c}"/>')
    body.append(f'<text x="450" y="24" text-anchor="middle" font-family="{MONO}" font-size="13" fill="#8b949e">{esc(CFG["username"])}: ~/portfolio</text>')
    for i, ((kind, parts), (ts, dur, dt)) in enumerate(zip(lines, sched)):
        y = 84 + i * 30
        txt = "".join(p for p, _ in parts)
        nch = len(txt)
        if kind == "p":
            kt = [0] + [(ts + k * dt) / C for k in range(nch)] + [1]
            vals = [0] + [2 + (k + 1) * cw + (8 if k + 1 == nch else 3) for k in range(nch)] + [2 + nch * cw + 8]
            clip_anim = anim("width", kt, vals, C, "discrete")
        else:
            wfull = 2 + nch * cw + 14
            clip_anim = anim("width", [0, ts / C, (ts + dur) / C, 1], [0, 0, wfull, wfull], C)
        defs.append(f'<clipPath id="c{i}"><rect x="26" y="{y - 18}" width="0" height="26">{clip_anim}</rect></clipPath>')
        tspans = "".join(f'<tspan fill="{c}">{esc(p)}</tspan>' for p, c in parts)
        body.append(
            f'<text x="28" y="{y}" font-family="{MONO}" font-size="15" xml:space="preserve" style="white-space:pre" '
            f'clip-path="url(#c{i})">{tspans}</text>'
        )
        if kind == "p":
            te = ts + nch * dt
            xs = [28] + [28 + (k + 1) * cw for k in range(nch)] + [28 + nch * cw]
            kt_x = [0] + [(ts + k * dt) / C for k in range(nch)] + [1]
            if i == len(lines) - 1:
                m = int((C - te) / 0.5)
                kt_o = [0, ts / C] + [(te + 0.5 * j) / C for j in range(m)] + [1]
                v_o = [0, 1] + [1 if j % 2 == 0 else 0 for j in range(m)] + [0]
            else:
                kt_o, v_o = [0, ts / C, (te + 0.3) / C, 1], [0, 1, 0, 0]
            body.append(
                f'<rect x="28" y="{y - 14}" width="8" height="18" fill="{G}" opacity="0">'
                f'{anim("x", kt_x, xs, C, "discrete")}{anim("opacity", kt_o, v_o, C, "discrete")}</rect>'
            )
    return wrap_svg(W, H, "Terminal style introduction", "\n".join(defs), "\n".join(body))


def build_skills(row1, row2):
    W, H = 1000, 150

    def pw(t):
        return len(t) * 7.5 + 34

    def row(items, y, color, direction):
        if not items:
            return ""
        x, parts = 20, []
        for it in items:
            w = pw(it)
            parts.append((it, x, w))
            x += w + 14
        wset = x - 20
        # repeat the set until a single pass is wider than the banner so the loop never shows a gap
        reps = 2 if wset >= W else 2 + int(W // wset)
        g = []
        for copy in range(reps):
            for it, px, w in parts:
                ox = px + copy * wset
                g.append(
                    f'<rect x="{n(ox)}" y="{y}" width="{n(w)}" height="38" rx="19" fill="#0f172a" stroke="{color}" stroke-opacity="0.6"/>'
                    f'<text x="{n(ox + w / 2)}" y="{y + 24}" text-anchor="middle" font-family="{SANS}" font-size="14" font-weight="500" fill="#e5e7eb">{esc(it)}</text>'
                )
        vals = f"0 0;{n(-wset)} 0" if direction < 0 else f"{n(-wset)} 0;0 0"
        return (
            f'<g><animateTransform attributeName="transform" type="translate" values="{vals}" dur="{n(wset / 48)}s" repeatCount="indefinite"/>'
            + "".join(g) + "</g>"
        )

    defs = (
        '<linearGradient id="fg" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#000"/><stop offset="0.07" stop-color="#fff"/>'
        '<stop offset="0.93" stop-color="#fff"/><stop offset="1" stop-color="#000"/></linearGradient>'
        f'<mask id="m" maskUnits="userSpaceOnUse" x="0" y="0" width="{W}" height="{H}"><rect width="{W}" height="{H}" fill="url(#fg)"/></mask>'
    )
    body = (
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="14" fill="#0b1020" stroke="#1f2937"/>'
        f'<g mask="url(#m)">{row(row1, 26, CYAN, -1)}{row(row2, 86, VIOLET, 1)}</g>'
    )
    return wrap_svg(W, H, "Technology and research skills", defs, body)


def build_divider():
    defs = (
        '<linearGradient id="ln" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#22d3ee" stop-opacity="0"/>'
        '<stop offset="0.3" stop-color="#22d3ee" stop-opacity="0.7"/><stop offset="0.7" stop-color="#a78bfa" stop-opacity="0.7"/>'
        '<stop offset="1" stop-color="#a78bfa" stop-opacity="0"/></linearGradient>'
        '<filter id="b" x="-100%" y="-100%" width="300%" height="300%"><feGaussianBlur stdDeviation="4"/></filter>'
    )
    body = (
        '<line x1="0" y1="14" x2="1000" y2="14" stroke="url(#ln)" stroke-width="1.5"/>'
        '<circle r="9" cy="14" fill="#22d3ee" filter="url(#b)"><animate attributeName="cx" values="0;1000" dur="5s" repeatCount="indefinite"/></circle>'
        '<circle r="3" cy="14" fill="#ffffff"><animate attributeName="cx" values="0;1000" dur="5s" repeatCount="indefinite"/></circle>'
        '<g transform="translate(500,14)"><rect x="-5" y="-5" width="10" height="10" fill="#0b1020" stroke="#a78bfa" stroke-width="1.5">'
        '<animateTransform attributeName="transform" type="rotate" values="45;225;405" dur="6s" repeatCount="indefinite"/></rect></g>'
    )
    return wrap_svg(1000, 28, "Divider", defs, body)


def build_card(repo, phase):
    W, H = 470, 260
    title = repo["name"]
    tsize = 30 if len(title) <= 18 else max(18, int(30 * 18 / len(title)))
    desc = repo["description"] or "No description yet. Add one on GitHub and this card will update itself."
    lines = textwrap.wrap(desc, width=56, max_lines=3, placeholder="...")
    topic_map = CFG.get("topic_names", {})
    chips = []
    if repo["language"]:
        chips.append(CFG.get("language_names", {}).get(repo["language"], repo["language"]))
    for t in repo["topics"]:
        label = topic_map.get(t, t)
        if len(label) <= 14:
            chips.append(label)
    if repo["stars"]:
        chips.append(f"★ {repo['stars']}")
    chips = dedupe(chips)

    defs = (
        f'<linearGradient id="rg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{CYAN}"/><stop offset="0.5" stop-color="{VIOLET}"/><stop offset="1" stop-color="{PINK}"/></linearGradient>'
        f'<linearGradient id="tt" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="{CYAN}"/><stop offset="1" stop-color="{VIOLET}"/></linearGradient>'
        f'<radialGradient id="gw"><stop offset="0" stop-color="{VIOLET}" stop-opacity="0.35"/><stop offset="1" stop-color="{VIOLET}" stop-opacity="0"/></radialGradient>'
        '<clipPath id="cl"><rect x="1" y="1" width="468" height="258" rx="16"/></clipPath>'
    )
    b = ['<rect x="1" y="1" width="468" height="258" rx="16" fill="#0d1117" stroke="#1f2937"/>']
    b.append(
        '<g clip-path="url(#cl)"><circle cx="440" cy="20" r="110" fill="url(#gw)">'
        '<animate attributeName="opacity" values="0.4;1;0.4" dur="5s" repeatCount="indefinite"/></circle></g>'
    )
    b.append(
        '<rect x="1" y="1" width="468" height="258" rx="16" fill="none" stroke="url(#rg)" stroke-width="2" pathLength="1000" stroke-dasharray="170 830">'
        f'<animate attributeName="stroke-dashoffset" values="1000;0" dur="7s" begin="{n(phase)}s" repeatCount="indefinite"/></rect>'
    )
    tag = "PINNED PROJECT"
    tw = len(tag) * 8.2 + 24
    b.append(
        f'<rect x="24" y="22" width="{n(tw)}" height="22" rx="11" fill="{CYAN}" fill-opacity="0.1" stroke="{CYAN}" stroke-opacity="0.45"/>'
        f'<text x="{n(24 + tw / 2)}" y="37" text-anchor="middle" font-family="{SANS}" font-size="10.5" font-weight="600" letter-spacing="1.2" fill="{CYAN}">{tag}</text>'
    )
    b.append(
        f'<text x="446" y="38" text-anchor="end" font-family="{SANS}" font-size="12" fill="#94a3b8">repository '
        f'<tspan fill="{CYAN}">&#8599;<animate attributeName="fill-opacity" values="1;0.3;1" dur="2s" repeatCount="indefinite"/></tspan></text>'
    )
    b.append(f'<text x="24" y="90" font-family="{SANS}" font-size="{tsize}" font-weight="700" fill="url(#tt)">{esc(title)}</text>')
    for i, ln in enumerate(lines):
        b.append(f'<text x="24" y="{120 + i * 22}" font-family="{SANS}" font-size="13.5" fill="#9ca3af">{esc(ln)}</text>')
    x = 24
    for c in chips:
        w = len(c) * 6.9 + 24
        if x + w > 446:
            break
        b.append(
            f'<rect x="{n(x)}" y="206" width="{n(w)}" height="28" rx="14" fill="#111827" stroke="#374151"/>'
            f'<text x="{n(x + w / 2)}" y="224.5" text-anchor="middle" font-family="{SANS}" font-size="12" fill="#e5e7eb">{esc(c)}</text>'
        )
        x += w + 8
    return wrap_svg(W, H, title, defs, "\n".join(b))


def build_footer():
    tagline = CFG.get("tagline", "")
    defs = (
        '<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#0b1020"/><stop offset="1" stop-color="#111a33"/></linearGradient>'
        + "".join(
            f'<linearGradient id="w{i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{c}" stop-opacity="0.38"/><stop offset="1" stop-color="{c}" stop-opacity="0.02"/></linearGradient>'
            for i, c in enumerate((CYAN, VIOLET, PINK))
        )
        + '<clipPath id="cl"><rect width="1000" height="150" rx="18"/></clipPath>'
    )
    b = ['<g clip-path="url(#cl)"><rect width="1000" height="150" fill="url(#bg)"/>']
    for width, base, amp, per, dur, d, i in [(1500, 112, 9, 500, 11, -1, 0), (1400, 120, 8, 400, 8, 1, 1), (1600, 128, 7, 800, 14, -1, 2)]:
        vals = f"0 0;{-per} 0" if d < 0 else f"{-per} 0;0 0"
        b.append(
            f'<path d="{wave_path(width, base, amp, per, 150)}" fill="url(#w{i})">'
            f'<animateTransform attributeName="transform" type="translate" values="{vals}" dur="{dur}s" repeatCount="indefinite"/></path>'
        )
    b.append(
        f'<text x="500" y="56" text-anchor="middle" font-family="{SANS}" font-size="22" font-weight="600" fill="#e5e7eb">Thanks for stopping by.'
        '<animate attributeName="fill-opacity" values="1;0.7;1" dur="4s" repeatCount="indefinite"/></text>'
        f'<text x="500" y="82" text-anchor="middle" font-family="{MONO}" font-size="14" fill="#94a3b8">{esc(tagline)}</text></g>'
    )
    return wrap_svg(1000, 150, "Footer", defs, "\n".join(b))


# ------------------------------------------------------------------ README blocks
def block_about(data):
    company, link = company_info(data)
    eng = f"[{company}]({link})" if company and link else company
    rows = [("Research", CFG.get("research_org", "")),
            ("Engineering", eng),
            ("Education", CFG.get("education", "")),
            ("Focus", CFG.get("focus_text", "")),
            ("Learning", CFG.get("learning", "")),
            ("Based in", " ".join(x for x in [clean(data.get("location")), f"({CFG['timezone']})" if CFG.get("timezone") else ""] if x))]
    lines = ["| | |", "| :-- | :-- |"]
    lines += [f"| **{k}** | {v} |" for k, v in rows if v]
    return "\n".join(lines)


def block_toolbox(langs):
    rows = [("Languages in my repos", ", ".join(langs))] + list(CFG.get("toolbox", {}).items())
    lines = ["| Area | What I work with |", "| :-- | :-- |"]
    lines += [f"| **{k}** | {v} |" for k, v in rows if v]
    return "\n".join(lines)


def block_projects(projects):
    if not projects:
        return "_Pin repositories on your GitHub profile and they will appear here._"
    out = ["<table>"]
    for i in range(0, len(projects), 2):
        out.append("  <tr>")
        for r in projects[i : i + 2]:
            out.append(
                f'    <td width="50%" align="center"><a href="{r["url"]}">'
                f'<img src="assets/projects/{slug(r["name"])}.svg" alt="{esc(r["name"])} project card" width="100%"></a></td>'
            )
        if len(projects[i : i + 2]) == 1:
            out.append('    <td width="50%"></td>')
        out.append("  </tr>")
    out.append("</table>\n")
    for r in projects:
        text = r["description"] or "Work in progress."
        extra = f" ([live demo]({r['homepage']}))" if r["homepage"] else ""
        out.append(f"- **[{r['name']}]({r['url']})**: {text}{extra}")
    return "\n".join(out)


def replace_block(text, name, content):
    pattern = re.compile(rf"(<!-- {name}:START -->)(.*?)(<!-- {name}:END -->)", re.S)
    if not pattern.search(text):
        raise SystemExit(f"README.md is missing the <!-- {name}:START --> / <!-- {name}:END --> markers")
    return pattern.sub(lambda m: f"{m.group(1)}\n{content}\n{m.group(3)}", text)


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", help="JSON file with saved GitHub data (offline testing)")
    args = ap.parse_args()

    data = load_data(CFG["username"], args.fixture)
    projects = pick_projects(data)
    row1, row2, langs = skill_rows(data)
    changed = []

    files = {
        ASSETS / "hero.svg": build_hero(data),
        ASSETS / "terminal.svg": build_terminal(data),
        ASSETS / "skills.svg": build_skills(row1, row2),
        ASSETS / "divider.svg": build_divider(),
        ASSETS / "footer.svg": build_footer(),
    }
    wanted = set()
    for i, repo in enumerate(projects):
        path = PROJECT_ASSETS / f"{slug(repo['name'])}.svg"
        wanted.add(path)
        files[path] = build_card(repo, -3.5 * i)
    for path, content in files.items():
        if write_if_changed(path, content):
            changed.append(str(path.relative_to(ROOT)))

    # remove cards of repositories that are no longer pinned
    if PROJECT_ASSETS.exists():
        for old in PROJECT_ASSETS.glob("*.svg"):
            if old not in wanted:
                old.unlink()
                changed.append(f"{old.relative_to(ROOT)} (removed)")

    readme_path = ROOT / "README.md"
    text = readme_path.read_text(encoding="utf-8")
    new = replace_block(text, "ABOUT", block_about(data))
    new = replace_block(new, "TOOLBOX", block_toolbox(langs))
    new = replace_block(new, "PROJECTS", block_projects(projects))
    if new != text:
        readme_path.write_text(new, encoding="utf-8")
        changed.append("README.md")

    print("Projects:", ", ".join(r["name"] for r in projects) or "none")
    print("Updated:", ", ".join(changed) if changed else "nothing, already up to date")


if __name__ == "__main__":
    main()
