"""Refresh the LeetCode numbers in README.md and assets/hero.svg.

Reads public profile data from LeetCode's GraphQL endpoint and rewrites only the
marked spots:

* README block between ``<!-- LEETCODE-BADGES:START -->`` and ``<!-- LEETCODE-BADGES:END -->``
* README inline values written as ``<!--lc:KEY-->value<!--/lc-->``
* README badge gallery between ``<!-- LEETCODE-GALLERY:START -->`` and ``<!-- LEETCODE-GALLERY:END -->``
* the ``· N solved`` text in the hero image

Badge icons are downloaded once, shrunk with Pillow and stored in
``assets/leetcode-badges/``; LeetCode's originals are 1-2 MB each.

If LeetCode can't be reached or returns something unexpected, the script exits
with an error and writes nothing, so the last good numbers stay in place.

Needs only the standard library plus Pillow (for the badge icons).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

GRAPHQL_URL = "https://leetcode.com/graphql"
TIMEOUT_SECONDS = 20
MAX_ATTEMPTS = 3
ICON_PIXELS = 144  # shown at 72 px, stored at 2x for sharp high-DPI screens
ICON_DIR = Path("assets") / "leetcode-badges"

QUERY = """
query profile($username: String!) {
  matchedUser(username: $username) {
    submitStats { acSubmissionNum { difficulty count } }
    badges { id displayName icon creationDate category }
    activeBadge { id }
    userCalendar { streak totalActiveDays }
  }
  userContestRanking(username: $username) {
    rating
    attendedContestsCount
    topPercentage
  }
}
"""

BADGES_START = "<!-- LEETCODE-BADGES:START -->"
BADGES_END = "<!-- LEETCODE-BADGES:END -->"
GALLERY_START = "<!-- LEETCODE-GALLERY:START -->"
GALLERY_END = "<!-- LEETCODE-GALLERY:END -->"
DCC_ICON = re.compile(r"dcc-(\d{4})-(\d{1,2})")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
# Same grouping and order as the badge list on LeetCode
CATEGORIES = (
    ("SUBMISSION", "Submission Days", False),
    ("ANNUAL", "Annual Medals", False),
    ("DCC", "Daily Challenge Medals", True),
)
INLINE_VALUE = re.compile(r"(<!--lc:(?P<key>[a-z_]+)-->)(?P<value>.*?)(<!--/lc-->)")
HERO_SOLVED = re.compile(r"(· )\d[\d,]*( solved)")
DAYS_BADGE = re.compile(r"^(\d+) Days Badge$")
ANNUAL_BADGE = re.compile(r"^Annual Badge (\d{4})$")


class StatsError(Exception):
    """LeetCode data was missing or not in the expected shape."""


@dataclass(frozen=True)
class Badge:
    id: str
    name: str
    icon_url: str
    earned: str
    category: str
    active: bool = False

    @property
    def icon_file(self) -> str:
        return f"{self.id}.png"

    @property
    def label(self) -> str:
        """Short caption; monthly challenge badges become e.g. "Nov 2026"."""
        m = DCC_ICON.search(self.icon_url)
        if self.category == "DCC" and m:
            return f"{MONTHS[int(m.group(2)) - 1]} {m.group(1)}"
        return self.name.replace(" Badge", "")


@dataclass(frozen=True)
class Stats:
    username: str
    solved: int
    easy: int
    medium: int
    hard: int
    streak: int
    active_days: int
    badge_count: int
    highlight_badges: tuple[str, ...]
    contest_rating: int | None
    contest_top_percent: float | None
    contests_attended: int
    badges: tuple[Badge, ...] = ()


# ── Pure logic ─────────────────────────────────────────────────────────────


def pick_highlight_badges(names: list[str]) -> tuple[str, ...]:
    """The two longest all-time "N Days" badges, then the newest annual badge."""
    days = sorted(
        {int(m.group(1)) for n in names if (m := DAYS_BADGE.match(n))}, reverse=True
    )
    annual = sorted(
        {int(m.group(1)) for n in names if (m := ANNUAL_BADGE.match(n))}, reverse=True
    )
    picked = [f"{d} Days" for d in days[:2]]
    if annual:
        picked.append(f"Annual {annual[0]}")
    return tuple(picked)


def parse_stats(username: str, payload: dict) -> Stats:
    """Turn a GraphQL response into Stats, rejecting anything incomplete."""
    if payload.get("errors"):
        raise StatsError(f"LeetCode returned errors: {payload['errors']}")
    data = payload.get("data") or {}
    user = data.get("matchedUser")
    if not user:
        raise StatsError(f"LeetCode user {username!r} not found")

    try:
        counts = {
            row["difficulty"]: int(row["count"])
            for row in user["submitStats"]["acSubmissionNum"]
        }
        solved, easy = counts["All"], counts["Easy"]
        medium, hard = counts["Medium"], counts["Hard"]
        calendar = user.get("userCalendar") or {}
        active_id = (user.get("activeBadge") or {}).get("id")
        badges = tuple(
            Badge(
                id=str(b["id"]),
                name=b["displayName"],
                icon_url=absolute_url(b["icon"]),
                earned=str(b.get("creationDate") or ""),
                category=str(b.get("category") or "OTHER"),
                active=str(b["id"]) == str(active_id),
            )
            for b in user.get("badges") or []
        )
        badge_names = [b.name for b in badges]
    except (KeyError, TypeError, ValueError) as exc:
        raise StatsError(f"Unexpected LeetCode response shape: {exc!r}") from exc

    if solved <= 0 or easy + medium + hard != solved:
        raise StatsError(
            f"Implausible counts: all={solved}, easy={easy}, "
            f"medium={medium}, hard={hard}"
        )

    contest = data.get("userContestRanking") or {}
    rating = contest.get("rating")
    top = contest.get("topPercentage")
    return Stats(
        username=username,
        solved=solved,
        easy=easy,
        medium=medium,
        hard=hard,
        streak=int(calendar.get("streak") or 0),
        active_days=int(calendar.get("totalActiveDays") or 0),
        badge_count=len(badge_names),
        highlight_badges=pick_highlight_badges(badge_names),
        contest_rating=round(rating) if rating else None,
        contest_top_percent=round(float(top), 1) if top else None,
        contests_attended=int(contest.get("attendedContestsCount") or 0),
        badges=badges,
    )


def absolute_url(icon: str) -> str:
    return icon if icon.startswith("http") else f"https://leetcode.com{icon}"


def render_gallery(stats: Stats, available: set[str], per_row: int = 4) -> str:
    """HTML tables of badge icons grouped like LeetCode's badge list.

    Only badges whose icon file exists are shown, so a failed download hides
    one badge instead of showing a broken image.
    """
    known = {c for c, _, _ in CATEGORIES}
    groups = [*CATEGORIES, ("OTHER", "Other Badges", False)]
    parts = []
    for category, title, collapsed in groups:
        items = [
            b
            for b in stats.badges
            if b.icon_file in available
            and (b.category == category or (category == "OTHER" and b.category not in known))
        ]
        if not items:
            continue
        items.sort(key=lambda b: b.earned, reverse=True)
        rows = []
        for i in range(0, len(items), per_row):
            cells = []
            for b in items[i : i + per_row]:
                status = "✅ Active" if b.active else b.earned
                cells.append(
                    f'<td align="center" width="25%"><img src="{ICON_DIR.as_posix()}/{b.icon_file}" '
                    f'width="72" alt="{b.name}" title="{b.name}"><br>'
                    # plain text on purpose: GitHub gives <sub> zero line-height,
                    # which makes stacked captions overlap
                    f"<b>{b.label}</b><br>{status}</td>"
                )
            rows.append("<tr>" + "".join(cells) + "</tr>")
        table = "<table>\n" + "\n".join(rows) + "\n</table>"
        heading = f"{title} ({len(items)})"
        if collapsed:
            parts.append(f"<details>\n<summary><b>{heading}</b></summary>\n<br>\n\n{table}\n\n</details>")
        else:
            parts.append(f"<b>{heading}</b>\n\n{table}")
    return "\n\n".join(parts)


def shield(label: str, message: str, color: str, logo: str | None = None) -> str:
    """URL of a static shields.io badge, escaping its special characters."""

    def esc(text: str) -> str:
        return urllib.parse.quote(text.replace("-", "--").replace("_", "__"), safe="")

    url = f"https://img.shields.io/badge/{esc(label)}-{esc(message)}-{color}?style=for-the-badge"
    if logo:
        url += f"&logo={logo}&logoColor=white"
    return url


def render_badges(stats: Stats) -> str:
    profile = f"https://leetcode.com/u/{stats.username}/"
    items = [
        ("LeetCode", f"{stats.solved:,} solved", "FFA116", "leetcode"),
        ("Hard", f"{stats.hard:,}", "EF4743", None),
    ]
    if stats.contest_rating:
        message = f"{stats.contest_rating}"
        if stats.contest_top_percent is not None:
            message += f" · top {stats.contest_top_percent:g}%"
        items.append(("Contest", message, "6C47FF", None))
    if stats.streak:
        items.append(("Streak", f"{stats.streak} days", "2EA44F", None))
    if stats.highlight_badges:
        items.append(("Badges", " · ".join(stats.highlight_badges), "B8860B", None))

    lines = [
        f'  <a href="{profile}"><img src="{shield(label, msg, color, logo)}" '
        f'alt="{label}: {msg}"></a>'
        for label, msg, color, logo in items
    ]
    return "\n".join(lines)


def inline_values(stats: Stats) -> dict[str, str]:
    return {
        "solved": f"{stats.solved:,}",
        "hard": f"{stats.hard:,}",
        "rating": f"{stats.contest_rating}" if stats.contest_rating else "–",
        "streak": f"{stats.streak}",
        "badges": f"{stats.badge_count}",
    }


def replace_block(text: str, start_marker: str, end_marker: str, body: str) -> str:
    start, end = text.find(start_marker), text.find(end_marker)
    if start == -1 or end == -1 or end < start:
        raise StatsError(f"README is missing the {start_marker} / {end_marker} markers")
    return text[:start] + f"{start_marker}\n{body}\n" + text[end:]


def update_readme(text: str, stats: Stats, available_icons: set[str] | None = None) -> str:
    text = replace_block(text, BADGES_START, BADGES_END, render_badges(stats))
    if available_icons is not None:
        text = replace_block(
            text, GALLERY_START, GALLERY_END, render_gallery(stats, available_icons)
        )

    values = inline_values(stats)

    def replace(m: re.Match[str]) -> str:
        key = m.group("key")
        if key not in values:
            raise StatsError(f"Unknown README marker lc:{key}")
        return f"{m.group(1)}{values[key]}{m.group(4)}"

    return INLINE_VALUE.sub(replace, text)


def update_hero(svg: str, stats: Stats) -> str:
    updated, count = HERO_SOLVED.subn(rf"\g<1>{stats.solved:,}\g<2>", svg)
    if count != 1:
        raise StatsError(f"Expected one '· N solved' in hero.svg, found {count}")
    return updated


# ── IO ─────────────────────────────────────────────────────────────────────


def fetch_payload(username: str) -> dict:
    body = json.dumps({"query": QUERY, "variables": {"username": username}}).encode()
    request = urllib.request.Request(
        GRAPHQL_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Referer": f"https://leetcode.com/u/{username}/",
            "User-Agent": "Mozilla/5.0 (profile-readme-stats)",
        },
    )
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as resp:
                return json.load(resp)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < MAX_ATTEMPTS:
                time.sleep(2**attempt)
    raise StatsError(
        f"LeetCode unreachable after {MAX_ATTEMPTS} attempts: {last_error!r}"
    )


def sync_icons(badges: tuple[Badge, ...], icon_dir: Path) -> set[str]:
    """Download and shrink icons not stored yet; return the files available.

    A badge whose icon can't be fetched is skipped (and reported) rather than
    failing the whole update.
    """
    from PIL import Image  # imported here so the pure logic and tests need no Pillow

    icon_dir.mkdir(parents=True, exist_ok=True)
    for badge in badges:
        target = icon_dir / badge.icon_file
        if target.exists():
            continue
        try:
            request = urllib.request.Request(
                badge.icon_url, headers={"User-Agent": "Mozilla/5.0 (profile-readme-stats)"}
            )
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as resp:
                image = Image.open(BytesIO(resp.read()))
                image.load()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"warning: icon for {badge.name!r} not fetched: {exc!r}", file=sys.stderr)
            continue
        image = image.convert("RGBA")
        image.thumbnail((ICON_PIXELS, ICON_PIXELS), Image.LANCZOS)
        image.save(target, "PNG", optimize=True)
    return {p.name for p in icon_dir.glob("*.png")}


def main() -> int:
    username = os.environ.get("LEETCODE_USERNAME", "JIhaan_Jain_3277")
    root = Path(__file__).resolve().parent.parent
    readme_path, hero_path = root / "README.md", root / "assets" / "hero.svg"
    try:
        stats = parse_stats(username, fetch_payload(username))
        readme = readme_path.read_text(encoding="utf-8")
        hero = hero_path.read_text(encoding="utf-8")
        available = sync_icons(stats.badges, root / ICON_DIR)
        new_readme = update_readme(readme, stats, available)
        new_hero = update_hero(hero, stats)
    except StatsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    changed = []
    for path, old, new in (
        (readme_path, readme, new_readme),
        (hero_path, hero, new_hero),
    ):
        if new != old:
            path.write_text(new, encoding="utf-8", newline="")
            changed.append(path.name)

    print(
        f"{stats.username}: {stats.solved} solved "
        f"(E{stats.easy}/M{stats.medium}/H{stats.hard}), streak {stats.streak}, "
        f"rating {stats.contest_rating}, badges {stats.badge_count}. "
        f"Updated: {', '.join(changed) or 'nothing'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
