"""Draw docs/img/stars.svg: stars over time, from the GitHub stargazers API. Run by .github/workflows/stars.yml."""
import json, os, sys, urllib.request
from datetime import date, datetime, timedelta

REPO = os.environ.get("REPO", "smalllampstudio/pagelamp")


def get(url, token):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github.star+json", "User-Agent": "pagelamp-star-chart",
                                               **({"Authorization": f"Bearer {token}"} if token else {})})
    return json.load(urllib.request.urlopen(req, timeout=30))


def stars(token):
    out, page = [], 1
    while True:
        rows = get(f"https://api.github.com/repos/{REPO}/stargazers?per_page=100&page={page}", token)
        out += [datetime.fromisoformat(r["starred_at"].replace("Z", "+00:00")).date() for r in rows]
        if len(rows) < 100:
            return sorted(out)
        page += 1


def svg(days, start, today):
    W, H, L, R, T, B = 640, 260, 48, 16, 20, 36
    span = max((today - start).days, 1)
    top = max(5, len(days))
    step = next(s for s in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000) if top / s <= 5)
    top = -(-top // step) * step
    x = lambda d: L + (W - L - R) * (d - start).days / span
    y = lambda n: T + (H - T - B) * (1 - n / top)
    pts, n = [(x(start), y(0))], 0
    for d in days:
        pts.append((x(d), y(n))); n += 1; pts.append((x(d), y(n)))
    pts.append((x(today), y(n)))
    path = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in pts)
    grid = "".join(f'<line x1="{L}" x2="{W-R}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="g"/><text x="{L-8}" y="{y(v)+4:.1f}" text-anchor="end">{v}</text>'
                   for v in range(0, top + 1, step))
    ticks = [start + timedelta(days=round(span * i / 4)) for i in range(5)]
    anchor = lambda i: "start" if i == 0 else "end" if i == 4 else "middle"
    xl = "".join(f'<text x="{x(d):.1f}" y="{H-12}" text-anchor="{anchor(i)}">{d:%b %d}</text>' for i, d in enumerate(ticks))
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{REPO} stars over time: {len(days)} on {today}">
<style>text{{font:12px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;fill:#57575e}}.g{{stroke:#e4e4e7}}.l{{stroke:#b45309;stroke-width:2;fill:none}}
@media (prefers-color-scheme:dark){{text{{fill:#a1a1aa}}.g{{stroke:#3f3f46}}.l{{stroke:#f5a524}}}}</style>
{grid}{xl}<path class="l" d="{path}"/><text x="{W-R}" y="{T-6}" text-anchor="end">{len(days)} star{"" if len(days) == 1 else "s"} · {today}</text></svg>
'''


if __name__ == "__main__":
    token = os.environ.get("GITHUB_TOKEN")
    days = stars(token)
    today = date.today()
    start = datetime.fromisoformat(get(f"https://api.github.com/repos/{REPO}", token)["created_at"].replace("Z", "+00:00")).date()
    start = min(start, today - timedelta(days=14))
    open(sys.argv[1] if len(sys.argv) > 1 else "docs/img/stars.svg", "w").write(svg(days, start, today))
