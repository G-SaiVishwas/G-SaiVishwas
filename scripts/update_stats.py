#!/usr/bin/env python3
"""Regenerate the stats cards and the merged pull request section of README.md.

Usage: python3 scripts/update_stats.py [--selftest]
GITHUB_TOKEN is optional and only raises the API rate limit.
"""
import html
import json
import os
import re
import sys
import tempfile
import textwrap
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

USER = "G-SaiVishwas"
ROOT = Path(__file__).resolve().parent.parent
START, END = "<!-- OSS:START -->", "<!-- OSS:END -->"
MIN_STARS = 100
MAX_PRS = 8
MAX_CARDS = 3

SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
THEMES = {
    "light": {
        "surface": "#ffffff", "line": "#dcdff3", "text": "#1b1f3b", "muted": "#5a6282",
        "a": "#6d3ff0", "b": "#0891b2", "rest": "#b4bad0",
        "langs": ["#7c3aed", "#4f6bf0", "#0ea5e9", "#14b8a6", "#e879b9", "#f0a04b"],
    },
    "dark": {
        "surface": "#121726", "line": "#2a2f4a", "text": "#eef1fb", "muted": "#a3acc8",
        "a": "#a78bfa", "b": "#22d3ee", "rest": "#5b6484",
        "langs": ["#a78bfa", "#6d8bff", "#38bdf8", "#2dd4bf", "#f29bcb", "#f7b86c"],
    },
}
# Octicons, MIT licensed.
MERGE_ICON = "M5.45 5.154A4.25 4.25 0 0 0 9.25 7.5h1.378a2.251 2.251 0 1 1 0 1.5H9.25A5.734 5.734 0 0 1 5 7.123v3.505a2.25 2.25 0 1 1-1.5 0V5.372a2.25 2.25 0 1 1 1.95-.218ZM4.25 13.5a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5Zm8.5-4.5a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5ZM5 3.25a.75.75 0 1 0 0 .005V3.25Z"
STAR_ICON = "M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 4.192a.751.751 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"


# GitHub API

def get(path, **params):
    url = "https://api.github.com/" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": USER}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as res:
        if res.status != 200:
            raise RuntimeError(f"{path} returned HTTP {res.status}")
        return json.load(res)


def own_repos():
    repos, page = [], 1
    while True:
        batch = get(f"users/{USER}/repos", per_page=100, page=page)
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    # The profile endpoint is public only, but the check costs nothing.
    repos = [r for r in repos if not r["private"] and not r["fork"]]
    if not repos:
        raise RuntimeError("no public repositories returned")
    return repos


def external_prs(state):
    # is:public matters: a personal token would otherwise count private repositories.
    query = f"author:{USER} is:pr is:{state} is:public -user:{USER}"
    items, page = [], 1
    while True:
        data = get("search/issues", q=query, per_page=100, page=page)
        if data["incomplete_results"]:
            raise RuntimeError(f"incomplete search results for is:{state}")
        items += data["items"]
        if len(items) >= data["total_count"]:
            break
        if not data["items"]:
            raise RuntimeError(f"search for is:{state} ended early")
        page += 1  # GitHub search stops at 1000 results, after which this fails safely.
    return items


def repo_name(pr):
    return pr["repository_url"].split("/repos/", 1)[1]


def collect():
    profile = get(f"users/{USER}")
    repos = own_repos()

    langs = Counter()
    for repo in repos:
        if repo["language"]:
            langs.update(get(f"repos/{repo['full_name']}/languages"))
    if not sum(langs.values()):
        raise RuntimeError("no language data returned")

    merged = external_prs("merged")
    opened = external_prs("open")
    if not merged:
        raise RuntimeError("no merged pull requests returned")

    details = {name: get(f"repos/{name}") for name in sorted({repo_name(p) for p in merged})}
    highlights = [
        {
            "repo": repo_name(p),
            "number": p["number"],
            "title": " ".join(p["title"].split()),
            "url": p["html_url"],
            "stars": details[repo_name(p)]["stargazers_count"],
            "merged": datetime.fromisoformat(p["pull_request"]["merged_at"].replace("Z", "+00:00")),
        }
        for p in merged
        if not details[repo_name(p)]["private"]
        and details[repo_name(p)]["stargazers_count"] >= MIN_STARS
    ]
    if not highlights:
        raise RuntimeError("no highlighted pull requests found")
    highlights.sort(key=lambda p: p["merged"], reverse=True)

    return {
        "stats": [
            (len(merged), "Merged PRs to other repos"),
            (len(opened), "Open PRs to other repos"),
            (len({repo_name(p) for p in opened}), "Repos with my open PRs"),
            (profile["public_repos"], "Public repositories"),
            (sum(r["stargazers_count"] for r in repos), "Stars on my own repos"),
            (profile["followers"], "Followers"),
        ],
        "langs": langs,
        "prs": highlights[:MAX_PRS],
    }


# Rendering

def esc(value):
    return html.escape(str(value), quote=True)


def compact(n):
    if n < 1000:
        return str(n)
    return f"{n / 1000:.1f}".removesuffix(".0") + "k"


def day(d):
    return f"{d.day} {d:%b %Y}"


def clip(text, width):
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def svg(width, height, label, css, body, t):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="{esc(label)}">
  <defs><linearGradient id="g"><stop offset="0" stop-color="{t['a']}"/><stop offset="1" stop-color="{t['b']}"/></linearGradient></defs>
  <style>
    text {{ font-family: {SANS}; fill: {t['text']}; }}
    .muted {{ fill: {t['muted']}; }}
    {css}
    @media (prefers-reduced-motion: reduce) {{ * {{ animation: none !important; }} }}
  </style>
  <rect x=".75" y=".75" width="{width - 1.5}" height="{height - 1.5}" rx="16" fill="{t['surface']}" stroke="{t['line']}" stroke-width="1.5"/>
{body}
</svg>
"""


def stats_svg(stats, now, t):
    css = """.n { font-size: 32px; font-weight: 750; letter-spacing: -.5px; }
    .bar { animation: breathe 6s ease-in-out infinite; }
    @keyframes breathe { 50% { opacity: .35; } }"""
    body = ['  <text x="24" y="38" font-size="17" font-weight="700">GitHub activity</text>']
    for i, (value, label) in enumerate(stats):
        x, y = 24 + (i % 2) * 188, 60 + (i // 2) * 64
        body.append(
            f'  <rect class="bar" style="animation-delay:{i * 0.4:.1f}s" x="{x}" y="{y + 3}" width="3" height="44" rx="1.5" fill="{t["a"] if i % 2 == 0 else t["b"]}"/>\n'
            f'  <text class="n" x="{x + 14}" y="{y + 29}">{esc(compact(value))}</text>\n'
            f'  <text class="muted" x="{x + 14}" y="{y + 48}" font-size="12.5">{esc(label)}</text>'
        )
    body.append(f'  <text class="muted" x="24" y="264" font-size="11.5">Updated {day(now)} UTC</text>')
    label = "GitHub activity. " + ". ".join(f"{name}: {value}" for value, name in stats)
    return svg(400, 282, label, css, "\n".join(body), t)


def langs_svg(langs, t):
    total = sum(langs.values())
    top = langs.most_common(6)
    rows = [(name, size, t["langs"][i]) for i, (name, size) in enumerate(top)]
    if rest := total - sum(size for _, size in top):
        rows.append(("Other", rest, t["rest"]))

    css = """.sheen { animation: sheen 7s ease-in-out infinite; }
    @keyframes sheen { 0%, 40% { transform: translateX(0); } 90%, 100% { transform: translateX(480px); } }"""
    body = [
        '  <defs><clipPath id="bar"><rect x="24" y="60" width="352" height="12" rx="6"/></clipPath>'
        '<linearGradient id="s"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".55"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>',
        '  <text x="24" y="38" font-size="17" font-weight="700">Top languages</text>',
        '  <g clip-path="url(#bar)">',
    ]
    x = 24.0
    for _, size, color in rows:
        width = 352 * size / total
        body.append(f'    <rect x="{x:.2f}" y="60" width="{width:.2f}" height="12" fill="{color}"/>')
        x += width
    body.append('    <rect class="sheen" x="-80" y="60" width="80" height="12" fill="url(#s)"/>\n  </g>')
    for i, (name, size, color) in enumerate(rows):
        y = 100 + i * 22
        body.append(
            f'  <circle cx="30" cy="{y - 4.5}" r="5" fill="{color}"/>\n'
            f'  <text x="44" y="{y}" font-size="14" font-weight="500">{esc(clip(name, 28))}</text>\n'
            f'  <text class="muted" x="376" y="{y}" font-size="13.5" text-anchor="end">{100 * size / total:.1f}%</text>'
        )
    body.append('  <text class="muted" x="24" y="264" font-size="11.5">By bytes of code in my public repos, forks excluded</text>')
    label = "Top languages. " + ", ".join(f"{name} {100 * size / total:.1f}%" for name, size, _ in rows)
    return svg(400, 282, label, css, "\n".join(body), t)


def pr_svg(pr, index, t):
    owner, name = pr["repo"].split("/", 1)
    lines = textwrap.wrap(pr["title"], 29)
    if len(lines) > 4:
        lines = lines[:3] + [clip(" ".join(lines[3:]), 29)]
    css = f""".trace {{ stroke-dasharray: 18 82; animation: trace 9s linear {-3 * index}s infinite; }}
    @keyframes trace {{ to {{ stroke-dashoffset: -100; }} }}"""
    title = "\n".join(
        f'  <text x="22" y="{128 + i * 20}" font-size="14.5">{esc(line)}</text>' for i, line in enumerate(lines)
    )
    body = f"""  <rect class="trace" pathLength="100" x=".75" y=".75" width="268.5" height="236.5" rx="16" fill="none" stroke="url(#g)" stroke-width="1.5"/>
  <rect x="22" y="22" width="88" height="26" rx="13" fill="{t['a']}" fill-opacity=".14"/>
  <path transform="translate(32 28) scale(.875)" fill="{t['a']}" d="{MERGE_ICON}"/>
  <text x="51" y="39.5" font-size="13" font-weight="600" style="fill:{t['a']}">Merged</text>
  <text class="muted" x="248" y="39.5" font-size="13" text-anchor="end">#{pr['number']}</text>
  <text class="muted" x="22" y="74" font-size="12.5">{esc(clip(owner, 32))}</text>
  <text x="22" y="97" font-size="20" font-weight="700">{esc(clip(name, 20))}</text>
{title}
  <path transform="translate(22 207) scale(.8125)" fill="{t['b']}" d="{STAR_ICON}"/>
  <text class="muted" x="40" y="218" font-size="12.5">{compact(pr['stars'])} stars</text>
  <text class="muted" x="248" y="218" font-size="12.5" text-anchor="end">{day(pr['merged'])}</text>"""
    return svg(270, 238, f"{pr['repo']} #{pr['number']}: {pr['title']}", css, body, t)


def oss_section(prs):
    # Plain HTML keeps Markdown characters inside PR titles literal, and a title inside
    # a link stops GitHub from turning words like @inbounds into user mentions.
    cards = "\n".join(
        f'  <a href="{esc(p["url"])}"><picture>'
        f'<source media="(prefers-color-scheme: dark)" srcset="assets/oss-{i}-dark.svg">'
        f'<img src="assets/oss-{i}-light.svg" width="265" alt="{esc(p["repo"])} pull request {p["number"]}, merged {day(p["merged"])}">'
        f"</picture></a>"
        for i, p in enumerate(prs[:MAX_CARDS], 1)
    )
    rows = "\n".join(
        f'  <li><b>{esc(p["repo"])}#{p["number"]}</b><br><a href="{esc(p["url"])}">{esc(p["title"])}</a></li>'
        for p in prs
    )
    return f'<p align="center">\n{cards}\n</p>\n\n<ul>\n{rows}\n</ul>'


def replace_section(readme, section):
    if readme.count(START) != 1 or readme.count(END) != 1 or readme.index(START) > readme.index(END):
        raise RuntimeError("README.md needs exactly one OSS:START marker followed by one OSS:END marker")
    head, tail = readme.split(START)[0], readme.split(END)[1]
    return f"{head}{START}\n{section}\n{END}{tail}"


def render(data, readme, now):
    files = {}
    for theme, t in THEMES.items():
        files[f"assets/stats-{theme}.svg"] = stats_svg(data["stats"], now, t)
        files[f"assets/languages-{theme}.svg"] = langs_svg(data["langs"], t)
        for i, pr in enumerate(data["prs"][:MAX_CARDS], 1):
            files[f"assets/oss-{i}-{theme}.svg"] = pr_svg(pr, i, t)
    for content in files.values():
        ET.fromstring(content)
    files["README.md"] = replace_section(readme, oss_section(data["prs"]))
    return files


def write_all(files, root):
    # Stage everything first so a failed write cannot leave a half updated profile.
    with tempfile.TemporaryDirectory(dir=root, prefix=".stats-") as tmp:
        staged = []
        for i, (name, content) in enumerate(files.items()):
            temp = Path(tmp, str(i))
            temp.write_text(content, encoding="utf-8")
            target = Path(root, name)
            target.parent.mkdir(exist_ok=True)
            staged.append((temp, target))
        for temp, target in staged:
            os.replace(temp, target)


def selftest():
    nasty = 'a <b> & "c" \\1 `d` *e* ' + END + " ]]> " + "x" * 200
    data = {
        "stats": [(1, "One & <two>")] * 6,
        "langs": Counter({"C<&>": 5, "D": 1}),
        "prs": [{
            "repo": "o&o/<r>", "number": 7, "title": nasty, "url": "https://example.com/?a=1&b=2",
            "stars": 1234, "merged": datetime(2026, 1, 2, tzinfo=timezone.utc),
        }],
    }
    readme = f"before\n{START}\nold\n{END}\nafter\n"
    once = render(data, readme, datetime(2026, 1, 2, tzinfo=timezone.utc))
    out = once["README.md"]
    assert out.startswith(f"before\n{START}\n") and out.endswith(f"\n{END}\nafter\n")
    assert "old" not in out and "&lt;b&gt; &amp; &quot;c&quot; \\1" in out
    assert replace_section(out, oss_section(data["prs"])) == out
    label = ET.fromstring(once["assets/oss-1-dark.svg"]).get("aria-label")
    assert label == f"o&o/<r> #7: {nasty}"
    assert (compact(999), compact(2000), compact(48312)) == ("999", "2k", "48.3k")
    for bad in ("no markers", START, END + START, readme + readme):
        try:
            replace_section(bad, "x")
        except RuntimeError:
            continue
        raise AssertionError(f"accepted bad markers: {bad!r}")
    print("selftest passed")


def main():
    if "--selftest" in sys.argv[1:]:
        return selftest()
    try:
        data = collect()
        # Read after the slow API calls so edits made meanwhile are not overwritten.
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        write_all(render(data, readme, datetime.now(timezone.utc)), ROOT)
    except Exception as error:
        sys.exit(f"Nothing was written. {type(error).__name__}: {error}")
    print("Profile stats updated")


if __name__ == "__main__":
    main()
