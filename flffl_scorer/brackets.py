"""Playoff brackets for the five FLFFL bowls.

Each bowl is a fixed 16-team bracket (no reseeding) that decides every place
from 1st to 16th, the same format as the hand-made 2025 brackets:

- Week 1 of the playoffs pairs seeds 1v16, 8v9, 4v13, 5v12, 3v14, 6v11, 7v10,
  2v15, top to bottom.
- Every game's winner moves on in its group and its loser drops into the
  group playing for the places just below. The 16-team group's first-round
  losers play for 9th-16th, its second-round losers for 5th-8th, its semifinal
  losers for 3rd. Those groups split the same way (9th-16th's first-round
  losers play for 13th-16th, and so on) until every game is a single game for
  two adjacent places.
- Losers meet in bracket order: the losers of 1v16 and 8v9 play each other,
  just as the winners do.

That is 8 games a week for the 4 playoff weeks, 32 per bowl.

Results are optional: with none, only the first week's matchups are filled in
and later lines stay blank, as on a freshly posted bracket.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field

from . import config

FIRST_ROUND_SEED_ORDER = [1, 16, 8, 9, 4, 13, 5, 12, 3, 14, 6, 11, 7, 10, 2, 15]
BOWL_SIZE = 16


@dataclass(frozen=True)
class Team:
    seed: int  # seed within the bowl, 1-16
    rank: int  # overall league rank, 1-80
    name: str


@dataclass
class Game:
    week: int
    a: Team | None
    b: Team | None
    score_a: float | None = None
    score_b: float | None = None
    winner: Team | None = None
    loser: Team | None = None


@dataclass
class Group:
    """Teams playing for places first_place .. first_place + len(entrants) - 1,
    starting in start_week. rounds[k] holds the k-th week's games; children
    are the groups that this group's losers drop into, one per round."""

    first_place: int
    start_week: int
    entrants: list[Team | None]
    rounds: list[list[Game]] = field(default_factory=list)
    children: list["Group"] = field(default_factory=list)
    place_winner: Team | None = None  # who finishes in first_place, once decided

    @property
    def size(self) -> int:
        return len(self.entrants)

    @property
    def last_place(self) -> int:
        return self.first_place + self.size - 1

    def all_groups(self):
        yield self
        for child in self.children:
            yield from child.all_groups()


@dataclass
class Bowl:
    key: str
    title: str
    seeds: list[Team]
    root: Group


class ResultsError(Exception):
    pass


# --- rankings.php -----------------------------------------------------------

# Run in the rankings page: every row of the table whose header has
# "Rank" and "Bowl", as plain cell text.
_RANKINGS_JS = """
() => {
  const table = [...document.querySelectorAll('table')].find(t => {
    const head = t.querySelector('tr');
    return head && /\\bRank\\b/.test(head.innerText) && /\\bBowl\\b/.test(head.innerText);
  });
  if (!table) return null;
  const rows = [...table.querySelectorAll('tr')];
  const header = [...rows[0].querySelectorAll('th,td')].map(c => c.innerText.trim());
  return {header, rows: rows.slice(1).map(r => [...r.querySelectorAll('td')].map(c => c.innerText.trim()))};
}
"""


def read_rankings(page) -> list[dict]:
    """Parse the rankings table on an already-loaded rankings.php page into
    [{'rank': 1, 'name': 'TEXAS POKES', 'bowl': 'Fingerlakes', ...}] in rank order."""
    data = page.evaluate(_RANKINGS_JS)
    if not data:
        raise ValueError("no rankings table (with Rank and Bowl columns) on this page")
    header = [h.lower() for h in data["header"]]

    def col(prefix: str) -> int:
        for i, h in enumerate(header):
            if h.startswith(prefix):
                return i
        raise ValueError(f"rankings table has no {prefix!r} column (columns: {data['header']})")

    i_rank, i_name, i_bowl = col("rank"), col("team"), col("bowl")
    out = []
    for cells in data["rows"]:
        if len(cells) <= max(i_rank, i_name, i_bowl) or not cells[i_rank].isdigit():
            continue
        out.append({"rank": int(cells[i_rank]), "name": cells[i_name], "bowl": cells[i_bowl],
                    "cells": dict(zip(data["header"], cells))})
    out.sort(key=lambda r: r["rank"])
    return out


def seeds_by_bowl(rankings: list[dict]) -> dict[str, list[Team]]:
    """Group ranked teams by the table's Bowl column, seeding 1-16 within each
    bowl in rank order, and check each bowl's teams hold consecutive ranks."""
    known = {k.lower(): k for k in config.BOWLS}
    grouped: dict[str, list[dict]] = {k: [] for k in config.BOWLS}
    for row in rankings:
        key = known.get(row["bowl"].strip().lower())
        if key is None:
            raise ValueError(f"rank {row['rank']} {row['name']!r} is in unknown bowl {row['bowl']!r}; "
                             f"expected one of {list(config.BOWLS)}")
        grouped[key].append(row)
    out = {}
    for key, rows in grouped.items():
        if len(rows) != BOWL_SIZE:
            raise ValueError(f"{key} bowl has {len(rows)} teams, expected {BOWL_SIZE}")
        ranks = [r["rank"] for r in rows]
        if ranks != list(range(ranks[0], ranks[0] + BOWL_SIZE)):
            raise ValueError(f"{key} bowl's ranks aren't consecutive: {ranks}")
        out[key] = [Team(seed=i + 1, rank=r["rank"], name=r["name"]) for i, r in enumerate(rows)]
    return out


# --- match_ups.php ---------------------------------------------------------

# Run in any logged-in flffl.com page: POST the week picker on match_ups.php
# for one week and return its games. A scored row is
#   # | name A | score A | vs | score B | name B
# with the winner's two cells classed "bluefade" (a tie's winner by the site's
# tie-break rules also gets a leading "*"). A playoff week posted before any
# scores has just  # | name A | vs | name B,  and prefixes names with the
# overall rank ("#1 TEXAS POKES (G4)"). So each side is read from the cells
# on its side of "vs": the one holding a bold <span> is the name, a numeric
# one is the score.
_MATCHUPS_JS = """
async (week) => {
  const html = await fetch(location.origin + PATH, {
    method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: 'Week=' + encodeURIComponent(week),
  }).then(r => r.text());
  const doc = new DOMParser().parseFromString(html, 'text/html');
  const weeks = [...doc.querySelectorAll('select[name=Week] option')].map(o => parseInt(o.value, 10));
  const side = cells => {
    const nameCell = cells.find(c => c.querySelector('span'));
    const scoreCell = cells.find(c => c !== nameCell && /^-?\\d+(\\.\\d+)?$/.test(c.textContent.trim()));
    return {
      name: nameCell ? nameCell.querySelector('span').textContent.trim() : null,
      score: scoreCell ? parseFloat(scoreCell.textContent.trim()) : null,
      blue: cells.some(c => c.classList.contains('bluefade')),
    };
  };
  const games = [];
  for (const row of doc.querySelectorAll('tr')) {
    const td = [...row.children].filter(c => c.tagName === 'TD');
    const vs = td.findIndex(c => c.textContent.trim() === 'vs');
    if (vs < 2) continue;
    const a = side(td.slice(1, vs)), b = side(td.slice(vs + 1));
    if (!a.name || !b.name) continue;
    games.push({a: a.name, score_a: a.score, b: b.name, score_b: b.score,
                winner: a.blue && !b.blue ? 'a' : b.blue && !a.blue ? 'b' : null});
  }
  return {weeks, games};
}
"""


def clean_team_name(raw: str) -> str:
    """'*#12 ORKIN GRINDERS (P2)' -> 'ORKIN GRINDERS'."""
    name = raw.strip().lstrip("*").strip()
    name = re.sub(r"^#\d+\s+", "", name)
    name = re.sub(r"\s*\([A-Z]\d+\)$", "", name)
    return name.strip()


def read_matchups(page, weeks: list[int]) -> dict[int, list[dict]]:
    """Games for each of `weeks` that match_ups.php offers, as
    {week: [{'a', 'b', 'score_a', 'score_b', 'winner': 'a'|'b'|None}]}.
    `page` must be a logged-in flffl.com page."""
    js = _MATCHUPS_JS.replace("PATH", json.dumps(config.MATCHUPS_URL.split("flffl.com", 1)[1]))
    out: dict[int, list[dict]] = {}
    offered = None
    for week in weeks:
        if offered is not None and week not in offered:
            continue
        data = page.evaluate(js, week)
        offered = set(data["weeks"])
        if week not in offered:
            continue
        out[week] = [{**g, "a": clean_team_name(g["a"]), "b": clean_team_name(g["b"])} for g in data["games"]]
    return out


# --- results ---------------------------------------------------------------

def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


class Results:
    """Playoff scores, keyed by week then team name (matched ignoring case and
    punctuation), plus which weeks are final.

    From flffl.com (from_matchups): a final week's winners are the ones the
    site marks, which settles ties by the site's tie-break rules. A week that
    isn't final yet shows its scores so far but advances nobody.

    From a hand-written JSON file (load), every week counts as final and the
    higher score wins:

        {"scores": {"12": {"TEXAS POKES": 201, "MATT'S MILITIA": 188, ...}, ...},
         "tiebreak_winners": {"12": ["TEXAS POKES"]}}

    A tied game there needs its winner listed under tiebreak_winners.
    """

    def __init__(self, scores: dict | None = None, tiebreak_winners: dict | None = None,
                 site_winners: dict | None = None, live_weeks: set[int] | None = None):
        self.scores = {int(w): {_norm(n): float(s) for n, s in teams.items() if s is not None}
                       for w, teams in (scores or {}).items()}
        self.tiebreak = {int(w): {_norm(n) for n in names} for w, names in (tiebreak_winners or {}).items()}
        self.site_winners = {int(w): {_norm(n) for n in names} for w, names in (site_winners or {}).items()}
        self.live_weeks = set(live_weeks or ())

    @classmethod
    def load(cls, path: str) -> "Results":
        with open(path) as f:
            data = json.load(f)
        return cls(data.get("scores"), data.get("tiebreak_winners"))

    @classmethod
    def from_matchups(cls, matchups: dict[int, list[dict]], final_through: int) -> "Results":
        """Scores from read_matchups(); weeks after `final_through` are in progress."""
        scores: dict[int, dict] = {}
        winners: dict[int, list[str]] = {}
        for week, games in matchups.items():
            week = int(week)
            for g in games:
                scores.setdefault(week, {})[g["a"]] = g["score_a"]
                scores.setdefault(week, {})[g["b"]] = g["score_b"]
                if g["winner"] and week <= final_through:
                    winners.setdefault(week, []).append(g[g["winner"]])
        live = {int(w) for w in matchups if int(w) > final_through}
        return cls(scores, site_winners=winners, live_weeks=live)

    @property
    def weeks_with_scores(self) -> list[int]:
        return sorted(w for w, s in self.scores.items() if s)

    def score(self, week: int, team: Team) -> float | None:
        return self.scores.get(week, {}).get(_norm(team.name))

    def decide(self, game: Game) -> None:
        if game.a is None or game.b is None:
            return
        game.score_a, game.score_b = self.score(game.week, game.a), self.score(game.week, game.b)
        if game.score_a is None or game.score_b is None or game.week in self.live_weeks:
            return
        if game.week in self.site_winners:
            marked = self.site_winners[game.week]
            a_in, b_in = _norm(game.a.name) in marked, _norm(game.b.name) in marked
            if a_in != b_in:
                game.winner, game.loser = (game.a, game.b) if a_in else (game.b, game.a)
            # Neither or both marked: the site's pairing differs from the
            # bracket's (check_pairings reports it), so leave it undecided.
            return
        if game.score_a != game.score_b:
            a_wins = game.score_a > game.score_b
        else:
            listed = self.tiebreak.get(game.week, set())
            a_in, b_in = _norm(game.a.name) in listed, _norm(game.b.name) in listed
            if a_in == b_in:
                raise ResultsError(f"week {game.week}: {game.a.name} and {game.b.name} tied "
                                   f"{game.score_a:g}-{game.score_b:g}; list the winner under "
                                   f"tiebreak_winners[\"{game.week}\"]")
            a_wins = a_in
        game.winner, game.loser = (game.a, game.b) if a_wins else (game.b, game.a)


def check_pairings(bowls: list["Bowl"], matchups: dict[int, list[dict]]) -> list[str]:
    """Compare every bracket game whose two teams are known with the site's
    pairings for that week. Returns one line per disagreement: a team the
    site pairs with someone else, or doesn't list that week."""
    problems = []
    for week, games in matchups.items():
        opponent = {}
        for g in games:
            opponent[_norm(g["a"])] = g["b"]
            opponent[_norm(g["b"])] = g["a"]
        if not opponent:
            continue
        for bowl in bowls:
            for group in bowl.root.all_groups():
                for rnd in group.rounds:
                    for game in rnd:
                        if game.week != int(week) or game.a is None or game.b is None:
                            continue
                        site_opp = opponent.get(_norm(game.a.name))
                        if site_opp is None:
                            problems.append(f"week {week} {bowl.key}: site doesn't list {game.a.name}")
                        elif _norm(site_opp) != _norm(game.b.name):
                            problems.append(f"week {week} {bowl.key}: bracket has {game.a.name} vs "
                                            f"{game.b.name}, site has {game.a.name} vs {site_opp}")
    return problems


# --- building --------------------------------------------------------------

def build_group(entrants: list[Team | None], first_place: int, start_week: int, results: Results) -> Group:
    group = Group(first_place=first_place, start_week=start_week, entrants=list(entrants))
    current = list(entrants)
    week = start_week
    while len(current) > 1:
        games = [Game(week, current[i], current[i + 1]) for i in range(0, len(current), 2)]
        for g in games:
            results.decide(g)
        group.rounds.append(games)
        losers = [g.loser for g in games]
        group.children.append(build_group(losers, first_place + len(games), week + 1, results))
        current = [g.winner for g in games]
        week += 1
    group.place_winner = current[0]
    return group


def build_bowl(key: str, seeds: list[Team], results: Results | None = None) -> Bowl:
    by_seed = {t.seed: t for t in seeds}
    entrants = [by_seed[s] for s in FIRST_ROUND_SEED_ORDER]
    root = build_group(entrants, 1, config.PLAYOFF_FIRST_WEEK, results or Results())
    return Bowl(key=key, title=config.BOWLS[key], seeds=sorted(seeds, key=lambda t: t.seed), root=root)


# --- rendering -------------------------------------------------------------

def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _place_label(group: Group) -> str:
    if group.size == 2:
        return "Championship" if group.first_place == 1 else f"{ordinal(group.first_place)} place game"
    return "Championship" if group.first_place == 1 else \
        f"{ordinal(group.first_place)}–{ordinal(group.last_place)} place"


def _fmt_score(s: float | None) -> str:
    return "" if s is None else f"{s:g}"


def seeded_name(team: Team) -> str:
    """The team's name with its seed after it, as the commissioner asked: "Texas Pokes (1)"."""
    return f"{team.name} ({team.seed})"


# Each bowl's accent color (strong, soft tint). The palette follows flffl.com's
# own: grass green, football brown and lake blue, with gold for the top bowl.
BOWL_COLORS: dict[str, tuple[str, str]] = {
    "Fingerlakes": ("#b8860b", "#fbf1d6"),
    "Cayuga": ("#194b8c", "#e1eaf6"),
    "Seneca": ("#00697c", "#ddf0f3"),
    "Keuka": ("#990100", "#f8e1e0"),
    "Canandaigua": ("#5e4420", "#f1e9dc"),
}
_DEFAULT_COLORS = ("#374b18", "#e8eedd")


class _Svg:
    def __init__(self):
        self.parts: list[str] = []
        self.tiebreaks = 0          # games on this page decided by tiebreaker

    def line(self, x1, y1, x2, y2, cls="ln"):
        self.parts.append(f'<line class="{cls}" x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}"/>')

    def rect(self, x, y, w, h, cls, rx=2.5):
        self.parts.append(f'<rect class="{cls}" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}"/>')

    def raw(self, s: str):
        self.parts.append(s)

    def text(self, x, y, s, cls, anchor="start", fit: float | None = None):
        fit_attr = f' data-fit="{fit:.1f}"' if fit else ""
        self.parts.append(f'<text class="{cls}" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}"{fit_attr}>'
                          f'{html.escape(s)}</text>')

    def team_slot(self, x, y, w, h, team: Team | None, score: float | None, won: bool | None,
                  champion: bool = False, tiebreak: bool = False):
        """A box `h` tall centred on y holding the team's name and seed,
        "TEXAS POKES (1)", with its score at the right end. Winners get the
        bowl's tint and an accent stripe; losers are greyed. A team that won
        a tied game on the tiebreaker gets a "TB" badge before its score."""
        top = y - h / 2
        if team is None:
            self.rect(x, top, w, h, "slot empty" + (" champ" if champion else ""))
            return
        state = " champ" if champion else " win" if won else " lost" if won is False else ""
        self.rect(x, top, w, h, "slot" + state)
        if won or champion:
            self.rect(x, top, 3, h, "stripe", rx=1)
        score_s = _fmt_score(score)
        name_cls = "nm" + state
        base = y + (3.4 if champion else 3)
        score_w = 6 * len(score_s) + 6 if score_s else 0
        tb_w = 14 if tiebreak and won else 0
        self.text(x + 6, base, seeded_name(team), name_cls, fit=w - 9 - score_w - tb_w)
        if score_s:
            self.text(x + w - 4, y + 3, score_s, "sc" + (" win" if won else ""), anchor="end")
        if tb_w:
            self.tiebreaks += 1
            bx = x + w - 4 - (6 * len(score_s)) - 15
            self.rect(bx, y - 4.5, 12, 9, "tb", rx=2)
            self.text(bx + 6, y + 2.3, "TB", "tbt", anchor="middle")


def _trophy(x: float, y: float, s: float = 1.0) -> str:
    """A small gold trophy, top-left at (x, y), about 22x26 at s=1."""
    return (f'<g transform="translate({x:.1f},{y:.1f}) scale({s})" class="trophy">'
            '<path d="M5 1h12v7a6 6 0 0 1-12 0z"/>'
            '<path d="M5 3H1.5v2.5A4 4 0 0 0 5.5 10M17 3h3.5v2.5A4 4 0 0 1 16.5 10" class="handles"/>'
            '<rect x="9.5" y="13.5" width="3" height="5"/>'
            '<rect x="6" y="18.5" width="10" height="3" rx="1"/>'
            '<rect x="4.5" y="21.5" width="13" height="3" rx="1"/></g>')


def draw_group(svg: _Svg, group: Group, x: float, y: float, col_w: float, gap: float,
               week_labels: bool = True) -> tuple[float, float]:
    """Draw `group` as a left-to-right tree with its top-left corner at (x, y):
    one column per round plus a final column for the place winner. `gap` is
    the vertical distance between first-round slots. Returns (width, height)."""
    header_h = 13
    champ = group.first_place == 1
    svg.text(x, y + 9, _place_label(group), "gh")
    svg.rect(x, y + 12, 26, 2, "bar", rx=1)
    top = y + header_h + (22 if week_labels else 12)
    h = min(15, gap - 4)
    sw = col_w - 12                         # slot width; the rest holds connectors
    ys = [top + i * gap for i in range(group.size)]
    for k, games in enumerate(group.rounds):
        cx = x + k * col_w
        if week_labels:
            svg.text(cx + 1, top - h / 2 - 6, f"WEEK {games[0].week}", "wk")
        next_ys = []
        for j, g in enumerate(games):
            ya, yb = ys[2 * j], ys[2 * j + 1]
            decided = g.winner is not None
            tb = decided and g.score_a is not None and g.score_a == g.score_b
            svg.team_slot(cx, ya, sw, h, g.a, g.score_a, (g.winner is g.a) if decided else None, tiebreak=tb)
            svg.team_slot(cx, yb, sw, h, g.b, g.score_b, (g.winner is g.b) if decided else None, tiebreak=tb)
            jx = cx + sw + 6
            mid = (ya + yb) / 2
            svg.line(cx + sw, ya, jx, ya)
            svg.line(cx + sw, yb, jx, yb)
            svg.line(jx, ya, jx, yb)
            svg.line(jx, mid, cx + col_w, mid)
            next_ys.append(mid)
        ys = next_ys
    fx = x + len(group.rounds) * col_w
    if champ:
        ch = h + 6
        svg.team_slot(fx, ys[0], sw + 10, ch, group.place_winner, None, None, champion=True)
        svg.raw(_trophy(fx + (sw + 10) / 2 - 15, ys[0] - ch / 2 - 33, 1.3))
        svg.text(fx + (sw + 10) / 2, ys[0] + ch / 2 + 12, "CHAMPION", "pl champ", anchor="middle")
    else:
        svg.team_slot(fx, ys[0], sw, h, group.place_winner, None, None)
        svg.text(fx + 2, ys[0] + h / 2 + 8, ordinal(group.first_place).upper(), "pl")
    width = (len(group.rounds) + 1) * col_w
    height = (top - y) + (group.size - 1) * gap + 10
    return width, height


def _groups_by_place(bowl: Bowl) -> dict[int, Group]:
    return {g.first_place: g for g in bowl.root.all_groups() if g.size >= 2}


def render_bowl_svg(bowl: Bowl, year: int, subtitle: str, banner_uri: str | None = None) -> str:
    W, H = 1000, 740
    acc, soft = BOWL_COLORS.get(bowl.key, _DEFAULT_COLORS)
    svg = _Svg()

    # Header band: the league banner on the left, the titles on the right.
    band_h = 56
    svg.raw('<defs><linearGradient id="band" x1="0" x2="1" y1="0" y2="0">'
            '<stop offset="0" stop-color="#16260b"/><stop offset="0.55" stop-color="#2c3f14"/>'
            '<stop offset="1" stop-color="#4a3418"/></linearGradient>'
            '<clipPath id="bandclip"><rect x="0" y="0" width="1000" height="56" rx="6"/></clipPath></defs>')
    svg.rect(0, 0, W, band_h, "band", rx=6)
    tx = W / 2
    if banner_uri:
        bw = band_h * 920 / 216
        svg.raw(f'<image href="{banner_uri}" x="0" y="0" width="{bw:.1f}" height="{band_h}" '
                f'preserveAspectRatio="xMidYMid slice" clip-path="url(#bandclip)"/>')
        tx = bw + (W - bw) / 2
    svg.rect(0, band_h - 4, W, 4, "accent", rx=0)
    svg.text(tx, 19, f"FLFFL {year} PLAYOFFS", "t1", anchor="middle")
    svg.text(tx, 37, bowl.title, "t2", anchor="middle")
    if subtitle:
        svg.text(tx, 48, subtitle, "t3", anchor="middle")

    g = _groups_by_place(bowl)
    # Championship tree and the 3rd-place game beside its final.
    draw_group(svg, g[1], 0, 66, 140, 21)
    draw_group(svg, g[3], 700, 345, 125, 21, week_labels=False)
    # Lower half: the other places, smaller.
    lower = 440
    svg.line(0, lower - 10, 680, lower - 10, "divider")
    draw_group(svg, g[9], 0, lower, 130, 18)
    draw_group(svg, g[13], 0, lower + 174, 120, 18)
    draw_group(svg, g[11], 385, lower + 174, 120, 18, week_labels=False)
    draw_group(svg, g[15], 385, lower + 229, 120, 18, week_labels=False)
    draw_group(svg, g[5], 560, lower, 135, 18)
    draw_group(svg, g[7], 560, lower + 100, 125, 18, week_labels=False)

    # Seeds table, top right.
    tx, ty, tw = W - 175, 66, 175
    svg.rect(tx, ty, tw, 17, "thead", rx=3)
    svg.text(tx + 7, ty + 12, "SEEDS", "th")
    svg.text(tx + tw - 6, ty + 12, "OVERALL", "th small", anchor="end")
    for i, t in enumerate(bowl.seeds):
        ry = ty + 17 + i * 15
        svg.rect(tx, ry, tw, 15, "row" + (" alt" if i % 2 else ""), rx=0)
        svg.text(tx + 7, ry + 10.5, seeded_name(t), "nm", fit=tw - 44)
        svg.text(tx + tw - 6, ry + 10.5, f"#{t.rank}", "sd", anchor="end")
    svg.rect(tx, ty, tw, 17 + 16 * 15, "tframe", rx=3)

    if svg.tiebreaks:
        svg.rect(W - 175, H - 26, 12, 9, "tb", rx=2)
        svg.text(W - 169, H - 19.2, "TB", "tbt", anchor="middle")
        svg.text(W - 159, H - 19, "won a tied game on the tiebreaker", "legend")
    svg.text(W, H - 2, "flffl.com", "foot", anchor="end")
    return (f'<svg class="page" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
            f'style="--acc:{acc};--soft:{soft}">' + "".join(svg.parts) + "</svg>")


_CSS = """
@page { size: letter landscape; margin: 0.35in; }
html, body { margin: 0; padding: 0; }
body { font-family: "Helvetica Neue", Helvetica, Arial, sans-serif; }
svg.page { width: 10.3in; height: 7.6in; display: block; page-break-after: always; }
svg.page:last-child { page-break-after: auto; }
text { fill: #1b1b1b; }
.band { fill: url(#band); }
.accent, .bar, .stripe, .thead { fill: var(--acc); }
.t1 { font-size: 11px; font-weight: 700; letter-spacing: 3px; fill: #e9d48a; }
.t2 { font-size: 16px; font-weight: 800; letter-spacing: 0.6px; fill: #fff; }
.t3 { font-size: 7.5px; fill: #c9cfbf; }
.gh { font-size: 10px; font-weight: 800; text-transform: uppercase; letter-spacing: 1px; fill: var(--acc); }
.wk { font-size: 7px; font-weight: 700; letter-spacing: 1px; fill: #8a8f84; }
.ln { stroke: var(--acc); stroke-width: 1; fill: none; opacity: 0.75; }
.divider { stroke: #d9dcd3; stroke-width: 0.8; stroke-dasharray: 3 3; }
.slot { fill: #f3f4f0; stroke: #d3d6cc; stroke-width: 0.6; }
.slot.win { fill: var(--soft); stroke: var(--acc); stroke-width: 0.8; }
.slot.lost { fill: #fafaf8; stroke: #e2e3de; }
.slot.empty { fill: #fff; stroke: #c9ccc2; stroke-dasharray: 2.5 2; }
.slot.champ { fill: #fff6d8; stroke: #b8860b; stroke-width: 1.4; }
.slot.champ.empty { fill: #fffbea; stroke: #d4b04a; stroke-dasharray: 3 2; }
.nm { font-size: 8.5px; font-weight: 700; }
.nm.lost { fill: #9a9d95; font-weight: 400; }
.nm.champ { font-size: 10px; font-weight: 800; fill: #5a3d00; }
.sc { font-size: 8px; fill: #6d7066; }
.sc.win { fill: #111; font-weight: 800; }
.pl { font-size: 7px; font-weight: 800; letter-spacing: 1px; fill: var(--acc); }
.pl.champ { font-size: 9px; letter-spacing: 2.5px; fill: #b8860b; }
.trophy path, .trophy rect { fill: #d4a017; stroke: #8a6508; stroke-width: 0.6; }
.trophy .handles { fill: none; stroke: #b8860b; stroke-width: 1.6; }
.th { font-size: 9px; font-weight: 800; letter-spacing: 1.2px; fill: #fff; }
.th.small { font-size: 6.5px; font-weight: 600; opacity: 0.85; }
.row { fill: #fff; }
.row.alt { fill: var(--soft); }
.tframe { fill: none; stroke: var(--acc); stroke-width: 0.8; }
.sd { font-size: 7.5px; fill: #888; }
.foot { font-size: 7px; fill: #aaa; letter-spacing: 1px; }
.tb { fill: var(--acc); }
.tbt { font-size: 6px; font-weight: 800; fill: #fff; letter-spacing: 0.3px; }
.legend { font-size: 7.5px; fill: #555; }
"""

# Fit any name wider than its slot (data-fit, in px) so it never runs into the
# score or the next column: a smaller font first, then condensed letters.
_FIT_JS = """
() => {
  for (const t of document.querySelectorAll('text[data-fit]')) {
    const max = parseFloat(t.dataset.fit);
    const len = t.getComputedTextLength();
    if (len > max) {
      // Shrink the font first (to no less than 80%), then condense what's left.
      const size = parseFloat(getComputedStyle(t).fontSize);
      t.style.fontSize = (size * Math.max(0.8, max / len)) + 'px';
    }
    if (t.getComputedTextLength() > max) {
      t.setAttribute('textLength', max);
      t.setAttribute('lengthAdjust', 'spacingAndGlyphs');
    }
  }
}
"""


def banner_data_uri(path: str) -> str | None:
    """The league banner saved by make_brackets.py, as a data: URI, or None."""
    import base64, os
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()


def render_html(bowls: list[Bowl], year: int, subtitle: str, banner_uri: str | None = None) -> str:
    pages = "".join(render_bowl_svg(b, year, subtitle, banner_uri) for b in bowls)
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{_CSS}</style></head><body>{pages}</body></html>"


def write_pdf(page, bowls: list[Bowl], year: int, subtitle: str, pdf_path: str, html_path: str | None = None,
              banner_uri: str | None = None) -> None:
    """Render the bowls (one landscape letter page each) with a Playwright page."""
    doc = render_html(bowls, year, subtitle, banner_uri)
    page.set_content(doc)
    page.evaluate(_FIT_JS)
    if html_path:
        with open(html_path, "w") as f:
            f.write(page.content())
    page.pdf(path=pdf_path, format="Letter", landscape=True, print_background=True,
             margin={"top": "0.35in", "bottom": "0.35in", "left": "0.35in", "right": "0.35in"})
