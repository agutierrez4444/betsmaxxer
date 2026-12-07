"""Game-time weather for NFL stadiums from Open-Meteo (free, no key).

  * forecast API - next 16 days (with rain probability) plus the last 10 days
  * archive API  - actual weather for older games (a few days' delay)

One request per stadium covers a whole season, so the cost is ~30 calls per
season (cached forever for finished seasons, refreshed daily for this one).
Domes are skipped. Weather is extra information only: it never changes flags.
"""
import json
import os
import time
from datetime import datetime, timedelta

from .nba_api import _get
from .nhl_api import ROOT

CACHE_DIR = os.path.join(ROOT, ".cache", "nfl", "weather")
STADIUMS = json.load(open(os.path.join(os.path.dirname(__file__), "nfl_stadiums.json"), encoding="utf-8"))
HOURLY = "temperature_2m,precipitation,snowfall,wind_speed_10m,wind_gusts_10m"
UNITS = "&wind_speed_unit=mph&temperature_unit=fahrenheit&precipitation_unit=inch&timezone=GMT"
FORECAST = "https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&hourly=" + HOURLY + \
           ",precipitation_probability&past_days=10&forecast_days=16" + UNITS
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive?latitude=%s&longitude=%s&start_date=%s&end_date=%s&hourly=" + HOURLY + UNITS
GAME_HOURS = 4  # kickoff hour + the next 3


def _cached(name, url, max_age_h):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, name)
    if os.path.exists(path) and (max_age_h is None or time.time() - os.path.getmtime(path) < max_age_h * 3600):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    try:
        data = _get(url)
    except Exception as e:  # weather is optional: never break the build
        print("  ! weather unavailable (%s)" % e)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        return None
    h = data.get("hourly") or {}
    out = {t: {k: h[k][i] for k in h if k != "time"} for i, t in enumerate(h.get("time") or [])}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)
    return out


class Weather:
    def __init__(self, today_str, cfg):
        self.today = today_str
        self.cfg = cfg
        self._series = {}

    def _forecast(self, sid):
        key = ("f", sid)
        if key not in self._series:
            s = STADIUMS[sid]
            self._series[key] = _cached("fc_%s.json" % sid, FORECAST % (s["lat"], s["lon"]), 3) or {}
        return self._series[key]

    def _archive(self, sid, season):
        key = ("a", sid, season)
        if key not in self._series:
            s = STADIUMS[sid]
            end_cap = (datetime.strptime(self.today, "%Y-%m-%d") - timedelta(days=6)).strftime("%Y-%m-%d")
            start, end = "%d-09-01" % season, min("%d-02-20" % (season + 1), end_cap)
            done = end < end_cap
            self._series[key] = {} if end < start else _cached(
                "ar_%s_%d.json" % (sid, season), ARCHIVE % (s["lat"], s["lon"], start, end), None if done else 24) or {}
        return self._series[key]

    def at(self, sid, start_utc, season, roof_hint=""):
        """Weather over the game window, or None (dome / unknown stadium / too far ahead)."""
        st = STADIUMS.get(sid)
        if not st or st["roof"] == "dome" or roof_hint in ("dome", "closed"):
            return None
        t0 = datetime.strptime(start_utc[:13], "%Y-%m-%dT%H")
        hours = [(t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(GAME_HOURS)]
        fc = self._forecast(sid)
        rows = [fc.get(h) for h in hours]
        source = "forecast" if start_utc[:10] >= self.today else "actual"
        if not all(rows):
            ar = self._archive(sid, season)
            rows = [ar.get(h) for h in hours]
            source = "actual"
        rows = [r for r in rows if r and r.get("temperature_2m") is not None]
        if not rows:
            return None
        num = lambda k: [r.get(k) for r in rows if r.get(k) is not None]
        probs = num("precipitation_probability")
        w = {
            "source": source, "roof": "retractable" if st["roof"] == "retractable" and roof_hint != "open" else "outdoor",
            "temp": round(sum(num("temperature_2m")) / len(rows)),
            "wind": round(max(num("wind_speed_10m") or [0])), "gust": round(max(num("wind_gusts_10m") or [0])),
            "rain": round(sum(num("precipitation")), 2), "snow": round(sum(num("snowfall")), 2),
            "prob": max(probs) if probs and source == "forecast" else None,
        }
        w["reasons"] = self.reasons(w)
        w["bad"] = bool(w["reasons"])
        return w

    def reasons(self, w):
        c = self.cfg
        out = []
        if w["snow"] >= c["snow_in"]:
            out.append("snow (%.1f in)" % w["snow"])
        if w["prob"] is not None:
            if (w["prob"] >= c["rain_prob"] and w["rain"] >= c["rain_in_with_prob"]) or w["rain"] >= c["rain_in"]:
                out.append("%d%% chance of rain (%.2f in expected)" % (w["prob"], w["rain"]))
        elif w["rain"] >= c["rain_in"]:
            out.append("rain (%.2f in during the game)" % w["rain"])
        if w["wind"] >= c["wind_mph"] or w["gust"] >= c["gust_mph"]:
            out.append("wind %d mph, gusts %d mph" % (w["wind"], w["gust"]))
        return out


# ---------- what bad weather did in past games ----------

def history(logs, wx, seasons):
    """Tag each past game record with its weather (r["wx"]), once per game."""
    seen = {}
    for team in logs:
        for r in logs[team]:
            if r["season"] not in seasons or "wx" in r:
                continue
            if r["gameId"] not in seen:
                st = STADIUMS.get(r["stadium"]) or {}
                # retractable roofs count only when we know they were open
                skip = st.get("roof") == "retractable" and r.get("roof") != "open"
                seen[r["gameId"]] = None if skip else wx.at(r["stadium"], r["start"], r["season"], r.get("roof") or "")
            r["wx"] = seen[r["gameId"]]


def _pct(a, b):
    return None if not b else round(a / b - 1, 3)


def league_effect(logs):
    """Average team passing/rushing yards in bad-weather games vs everything else."""
    bad, ok = [], []
    for team in logs:
        for r in logs[team]:
            if "wx" in r:
                (bad if r["wx"] and r["wx"]["bad"] else ok).append(r)
    if len(bad) < 10 or not ok:
        return None
    avg = lambda rows, k: sum(r[k] for r in rows) / float(len(rows))
    return {"n": len(bad) // 2, "pass": round(avg(bad, "pass")), "passPct": _pct(avg(bad, "pass"), avg(ok, "pass")),
            "rush": round(avg(bad, "rush")), "rushPct": _pct(avg(bad, "rush"), avg(ok, "rush"))}


def team_effect(log):
    """A team's own bad-weather games, each compared with that season's average."""
    by_season = {}
    for r in log:
        by_season.setdefault(r["season"], []).append(r)
    games = []
    for r in log:
        w = r.get("wx")
        if not w or not w["bad"]:
            continue
        season = by_season[r["season"]]
        others = [x for x in season if x is not r] or season
        p_avg = sum(x["pass"] for x in others) / float(len(others))
        r_avg = sum(x["rush"] for x in others) / float(len(others))
        games.append({"tag": "W%d '%02d" % (r["week"], r["season"] % 100), "opp": r["opp"], "home": r["home"],
                      "pass": round(r["pass"]), "passPct": _pct(r["pass"], p_avg),
                      "rush": round(r["rush"]), "rushPct": _pct(r["rush"], r_avg), "why": ", ".join(w["reasons"])})
    if not games:
        return None
    mean = lambda k: round(sum(g[k] for g in games if g[k] is not None) / float(len(games)), 3)
    return {"n": len(games), "passPct": mean("passPct"), "rushPct": mean("rushPct"), "games": games[:6]}
