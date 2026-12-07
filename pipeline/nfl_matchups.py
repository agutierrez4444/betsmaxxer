"""Matchup edges: an offense that gains a lot of yards one way (passing or
rushing) against a defense that gives up a lot of them the same way - or the
reverse, a weak offense into one of the stingiest defenses.

Teams are ranked on an index that mixes yards per game with yards per play,
so a defense isn't punished only for facing lots of attempts while ahead.
Each edge suggests player props for the players most involved, shaped like
player trends so the site's trend popup (any line, + Builder) works on them.
"""
import math

from . import trends

PASS_STATS = ("pass", "passAtt")
RUSH_STATS = ("rush", "rushAtt")


def _per_play(games, yds, att):
    a = sum(r[att] for r in games)
    return sum(r[yds] for r in games) / float(a) if a else None


def team_numbers(games):
    """Per-game and per-play yards for and against from a team's sample games."""
    if not games:
        return None
    n = float(len(games))
    out = {}
    for kind in ("pass", "rush"):
        out[kind] = {
            "ypg": sum(r[kind] for r in games) / n, "per": _per_play(games, kind, kind + "Att"),
            "ypgA": sum(r[kind + "A"] for r in games) / n, "perA": _per_play(games, kind + "A", kind + "AttA"),
        }
    return out


def _z(values):
    vals = [v for v in values.values() if v is not None]
    if len(vals) < 2:
        return {k: 0.0 for k in values}
    m = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / len(vals)) or 1.0
    return {k: 0.0 if v is None else (v - m) / sd for k, v in values.items()}


def rank_teams(nums):
    """{kind: {"off": {team: rank}, "def": {team: rank}, "lg": league avg ypg}}
    off rank 1 = gains the most; def rank 1 = gives up the most."""
    out = {}
    teams = [t for t in nums if nums[t]]
    for kind in ("pass", "rush"):
        idx = {}
        for side, (a, b) in (("off", ("ypg", "per")), ("def", ("ypgA", "perA"))):
            za = _z({t: nums[t][kind][a] for t in teams})
            zb = _z({t: nums[t][kind][b] for t in teams})
            score = {t: (za[t] + zb[t]) / 2 for t in teams}
            order = sorted(teams, key=lambda t: score[t], reverse=True)
            idx[side] = {t: i + 1 for i, t in enumerate(order)}
        idx["lg"] = sum(nums[t][kind]["ypg"] for t in teams) / float(len(teams)) if teams else 0
        out[kind] = idx
    return out


# Props suggested per edge: (positions, stat, label, how many players)
PICKS = {
    "pass": [({"QB"}, "pass_yds", "passing yards", 1), ({"WR", "TE"}, "rec_yds", "receiving yards", 2),
             ({"WR", "TE"}, "any_td", "touchdowns (anytime)", 2)],
    "rush": [({"RB"}, "rush_yds", "rushing yards", 1), ({"RB"}, "carries", "rush attempts", 1),
             ({"RB"}, "any_td", "touchdowns (anytime)", 1), ({"QB"}, "rush_yds", "rushing yards", 1)],
}
TOUGH_PICKS = {
    "pass": [({"QB"}, "pass_yds", "passing yards", 1), ({"WR", "TE"}, "rec_yds", "receiving yards", 2)],
    "rush": [({"RB"}, "rush_yds", "rushing yards", 1), ({"RB"}, "carries", "rush attempts", 1)],
}
SHARE = {"pass_yds": "att", "rec_yds": "tgt", "any_td": "tgt", "rush_yds": "carries", "carries": "carries"}
USAGE = {"QB": lambda r: r["att"] >= 15, "RB": lambda r: r["carries"] >= 8, "WR": lambda r: r["tgt"] >= 3, "TE": lambda r: r["tgt"] >= 3}


def _active(rows, team_weeks):
    """Played in one of the team's last two games (a rough injury filter)."""
    return bool(rows) and rows[0]["week"] in team_weeks[:2]


def _book_line(vals, stat):
    if stat == "any_td":
        return 0.5
    s = sorted(vals)
    med = s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) / 2.0
    return med - 0.5 if med % 1 == 0 else math.floor(med) + 0.5


def _picks(team, kind, side, by_team, team_weeks, all_rows, scale, dists, cfg):
    out = []
    plan = (PICKS if side == "over" else TOUGH_PICKS)[kind]
    roster = by_team.get(team, {})
    for pos_set, stat, label, n in plan:
        cands = []
        for pid, rows in roster.items():
            pos = rows[0]["pos"]
            if pos not in pos_set or not _active(rows, team_weeks.get(team, [])):
                continue
            used = [r for r in rows if USAGE[pos](r)][: cfg["pick_games"]]
            if len(used) < cfg["min_games"]:
                continue
            if stat == "rush_yds" and pos == "QB" and sum(r["rush_yds"] for r in used) / float(len(used)) < cfg["qb_rush_min"]:
                continue
            share = sum(r[SHARE[stat]] for r in used) / float(len(used))
            cands.append((share, pid, pos, used))
        cands.sort(key=lambda c: c[0], reverse=True)
        for _, pid, pos, used in cands[:n]:
            vals = [r[stat] for r in used]
            if stat == "any_td" and sum(1 for v in vals if v > 0) < cfg["td_min_rate"] * len(vals):
                continue
            line = _book_line(vals, stat)
            pick_side = "under" if side == "under" else "over"
            flags = [(v > line) if pick_side == "over" else (v < line) for v in vals]
            rate, hits, cnt = trends._rate(flags)
            dk = "%s|%s" % (stat, pos)
            pool = [r[stat] for r in all_rows if r["pos"] == pos and USAGE[pos](r)]
            if dk not in dists:
                dists[dk] = trends._dist(pool)
            base = trends._rate([(v > line) if pick_side == "over" else (v < line) for v in pool])[0]
            avg = sum(vals) / float(len(vals))
            proj = None if stat == "any_td" else round(avg * scale)
            word = "over" if pick_side == "over" else "under"
            out.append({
                "kind": "player", "team": team, "pid": pid, "name": used[0]["name"], "pos": pos,
                "headshot": used[0].get("headshot"), "vals": vals, "tags": [trends._tag(r) for r in used],
                "dk": dk, "what": label, "label": "%s %s %s %s" % (used[0]["name"], word, line, label),
                "hits": hits, "n": cnt, "rate": round(rate, 3) if rate is not None else None,
                "base": round(base, 3) if base is not None else None, "avg": round(avg, 1), "proj": proj,
                "prop": {"pid": pid, "stat": stat, "side": pick_side, "line": line},
            })
    return out


def edges(off, deff, ranks, nums, by_team, team_weeks, all_rows, dists, cfg):
    """Edges for `off`'s offense against `deff`'s defense (0-2 items)."""
    out = []
    n_teams = len(ranks["pass"]["off"])
    for kind in ("pass", "rush"):
        r = ranks[kind]
        o_rank, d_rank = r["off"].get(off), r["def"].get(deff)
        if o_rank is None or d_rank is None:
            continue
        o, d = nums[off][kind], nums[deff][kind]
        lg = r["lg"]
        proj = o["ypg"] + d["ypgA"] - lg  # simple additive matchup projection
        if o_rank <= cfg["off_top"] and d_rank <= cfg["def_bottom"]:
            side = "over"
            strength = "strong" if o_rank <= cfg["strong_top"] and d_rank <= cfg["strong_top"] else "edge"
        elif d_rank > n_teams - cfg["tough_def_top"] and o_rank > cfg["tough_off_below"]:
            side = "under"
            strength = "strong" if d_rank > n_teams - 3 and o_rank > n_teams - 8 else "edge"
        else:
            continue
        word = "passing" if kind == "pass" else "rushing"
        unit = "pass" if kind == "pass" else "rush"
        per = "yds/att" if kind == "pass" else "yds/carry"
        if side == "over":
            title = "%s %s edge" % (off, word)
            text = "%s's %s offense ranks #%d; %s's %s defense gives up the #%d most." % (off, word, o_rank, deff, word, d_rank)
        else:
            title = "Tough %s matchup for %s" % (word, off)
            text = "%s's %s offense ranks #%d; %s's %s defense is #%d stingiest." % (off, word, o_rank, deff, word, n_teams - d_rank + 1)
        scale = proj / o["ypg"] if o["ypg"] else 1.0
        out.append({
            "team": off, "opp": deff, "type": kind, "side": side, "strength": strength,
            "title": title, "text": text,
            "offRank": o_rank, "defRank": d_rank, "nTeams": n_teams,
            "off": {"ypg": round(o["ypg"]), "per": round(o["per"] or 0, 1)},
            "def": {"ypg": round(d["ypgA"]), "per": round(d["perA"] or 0, 1)},
            "lg": round(lg), "proj": round(proj), "unit": unit, "perUnit": per,
            "picks": _picks(off, kind, side, by_team, team_weeks, all_rows, scale, dists, cfg),
        })
    return out
