"""Health data: ingest from the phone and summaries computed by code (stage 8).

The phone reads Health Connect (Samsung Health, Google Fit, Zepp… write there) and posts raw
samples. Everything the assistant says about health is computed here, deterministically:
the LLM receives only the resulting numbers, never the raw series.

"Stress" is an estimate, not Samsung's stress index (it is not exported anywhere): heart rate
well above the personal resting level while awake and not moving (no steps, no workout).
"""

import statistics
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import VitalSample

KINDS = {
    "hr": "пульс", "rest_hr": "пульс покоя", "hrv": "вариабельность пульса (HRV)",
    "steps": "шаги", "sleep": "сон", "spo2": "кислород (SpO2)", "resp": "частота дыхания",
    "weight": "вес", "bp": "давление", "exercise": "тренировки", "temp": "температура тела",
    "calories": "активные калории",
}
SLEEP_STAGES = {"awake", "light", "deep", "rem", "sleeping", "out_of_bed", "unknown"}
STAGE_RU = {"deep": "глубокий", "rem": "быстрый (REM)", "light": "лёгкий", "awake": "пробуждения"}
DISCLAIMER = ("Это оценки по данным часов и телефона, не медицинский вывод. "
              "При тревожных симптомах — к врачу.")

BUCKET_S = 300  # steps are spread over 5-minute buckets to tell "moving" from "resting"
ACTIVE_STEPS = 150  # steps in the 15 minutes around a heart-rate sample = moving
HIGH_REST_BPM = 100  # resting tachycardia threshold used by clinicians
MAX_BATCH = 5000


def _utc(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _pct(values: list[float], p: float) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    k = (len(v) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def _hm(minutes: float) -> str:
    m = int(round(minutes))
    return f"{m // 60} ч {m % 60:02d} мин" if m >= 60 else f"{m} мин"


def _as_utc(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)  # SQLite returns naive datetimes


@dataclass(slots=True)
class _Point:
    start_at: datetime
    value: float


class VitalsStore:
    def __init__(self, sessions: async_sessionmaker, tz: Callable[[], str]):
        self.sessions = sessions
        self.tz = tz

    # ---------- ingest ----------

    async def ingest(self, samples: list[dict], device_id: uuid.UUID | None = None) -> int:
        """Store new samples; known uids are skipped, so the phone may resend freely."""
        rows: dict[str, VitalSample] = {}
        for s in samples[:MAX_BATCH]:
            kind = str(s.get("kind", ""))
            uid = str(s.get("uid", ""))[:160]
            if kind not in KINDS or not uid:
                continue
            try:
                start = _utc(str(s["start"]))
                end = _utc(str(s["end"])) if s.get("end") else None
                value = float(s.get("value") or 0)
                value2 = float(s["value2"]) if s.get("value2") is not None else None
            except (KeyError, ValueError, TypeError):
                continue
            rows[uid] = VitalSample(uid=uid, kind=kind, start_at=start, end_at=end, value=value,
                                    value2=value2, text=str(s.get("text") or "")[:40],
                                    source=str(s.get("source") or "")[:80], device_id=device_id)
        if not rows:
            return 0
        added = 0
        uids = list(rows)
        async with self.sessions.begin() as s:
            for i in range(0, len(uids), 500):
                chunk = uids[i:i + 500]
                known = set((await s.execute(
                    select(VitalSample.uid).where(VitalSample.uid.in_(chunk)))).scalars())
                for u in chunk:
                    if u not in known:
                        s.add(rows[u])
                        added += 1
        return added

    async def status(self) -> dict:
        async with self.sessions() as s:
            res = await s.execute(select(VitalSample.kind, func.count(), func.min(
                VitalSample.start_at), func.max(VitalSample.start_at)).group_by(VitalSample.kind))
            last_sync = await s.scalar(select(func.max(VitalSample.created_at)))
        kinds = {k: {"name": KINDS.get(k, k), "count": n,
                     "first": _as_utc(a).isoformat() if a else None,
                     "last": _as_utc(b).isoformat() if b else None} for k, n, a, b in res}
        return {"kinds": kinds, "total": sum(v["count"] for v in kinds.values()),
                "last_sync": _as_utc(last_sync).isoformat() if last_sync else None}

    async def forget(self) -> int:
        from sqlalchemy import delete  # noqa: PLC0415
        async with self.sessions.begin() as s:
            res = await s.execute(delete(VitalSample))
        return res.rowcount or 0

    async def _load(self, start: datetime, end: datetime) -> dict[str, list[VitalSample]]:
        async with self.sessions() as s:
            res = (await s.execute(select(VitalSample).where(
                VitalSample.start_at >= start - timedelta(hours=16),  # sleep began the evening
                VitalSample.start_at < end).order_by(VitalSample.start_at))).scalars().all()
        out: dict[str, list[VitalSample]] = defaultdict(list)
        for r in res:
            r.start_at = _as_utc(r.start_at)
            r.end_at = _as_utc(r.end_at) if r.end_at else None
            out[r.kind].append(r)
        return out

    # ---------- analysis ----------

    async def analyze(self, days: int = 7, day: date | None = None) -> dict:
        """Summary for the last ``days`` local days (or one given ``day``)."""
        zone = ZoneInfo(self.tz())
        now = datetime.now(zone)
        if day is not None:
            start_l = datetime.combine(day, datetime.min.time(), zone)
            end_l = start_l + timedelta(days=1)
        else:
            days = max(1, min(days, 365))
            start_l = datetime.combine(now.date() - timedelta(days=days - 1),
                                       datetime.min.time(), zone)
            end_l = now
        start, end = start_l.astimezone(UTC), end_l.astimezone(UTC)
        data = await self._load(start, end)

        def loc(t: datetime) -> datetime:
            return t.astimezone(zone)

        def inside(r: VitalSample) -> bool:
            return start <= r.start_at < end

        out: dict = {"period": {"from": start_l.date().isoformat(),
                                "to": (end_l - timedelta(seconds=1)).date().isoformat(),
                                "days": ((end_l - timedelta(seconds=1)).date()
                                         - start_l.date()).days + 1},
                     "tz": str(zone)}

        # --- context: steps per 5 min, workouts, sleep intervals ---
        # Several apps count the same steps (phone, Health Connect, Google Fit, Samsung
        # Health): per 5-minute bucket the largest source wins instead of the sum.
        by_src: dict[str, dict[int, float]] = defaultdict(lambda: defaultdict(float))
        day_totals: dict[str, float] = defaultdict(float)
        for r in data["steps"]:
            a = r.start_at
            b = r.end_at or a + timedelta(minutes=1)
            span = max((b - a).total_seconds(), 1)
            if span > 6 * 3600:  # a daily total, not an interval: count for the day only
                if inside(r):
                    d = loc(a).date().isoformat()
                    day_totals[d] = max(day_totals[d], r.value)
                continue
            t = a
            while t < b:
                nxt = min(b, datetime.fromtimestamp((int(t.timestamp()) // BUCKET_S + 1)
                                                    * BUCKET_S, UTC))
                by_src[r.source][int(t.timestamp()) // BUCKET_S] += \
                    r.value * (nxt - t).total_seconds() / span
                t = nxt
        steps_b: dict[int, float] = defaultdict(float)
        for buckets in by_src.values():
            for k, v in buckets.items():
                steps_b[k] = max(steps_b[k], v)
        steps_day: dict[str, float] = defaultdict(float)
        steps_hour: dict[int, float] = defaultdict(float)
        for k, v in steps_b.items():
            t = datetime.fromtimestamp(k * BUCKET_S, UTC)
            if start <= t < end:
                steps_day[loc(t).date().isoformat()] += v
                steps_hour[loc(t).hour] += v
        for d, v in day_totals.items():
            steps_day[d] = max(steps_day[d], v)

        # The same workout often comes from 2–3 apps: drop sessions mostly covered by a
        # longer one already kept.
        ex_kept: list[VitalSample] = []
        for r in sorted(data["exercise"], key=lambda r: -((r.end_at or r.start_at)
                                                         - r.start_at).total_seconds()):
            a, z = r.start_at, r.end_at or r.start_at
            dur = max((z - a).total_seconds(), 1)
            if any((min(z, k.end_at or k.start_at) - max(a, k.start_at)).total_seconds()
                   > 0.5 * dur for k in ex_kept):
                continue
            ex_kept.append(r)
        ex_kept.sort(key=lambda r: r.start_at)
        workouts = [(r.start_at, r.end_at or r.start_at) for r in ex_kept]

        # Sleep: apps rewrite sessions (overlapping copies) — merge them into blocks
        # (gaps under 30 min join), and count stages per minute, so nothing doubles.
        raw = sorted(((r.start_at, r.end_at) for r in data["sleep"]
                      if r.text == "session" and r.end_at), key=lambda x: x[0])
        sleep_iv: list[tuple[datetime, datetime]] = []
        for a, z in raw:
            if sleep_iv and a <= sleep_iv[-1][1] + timedelta(minutes=30):
                sleep_iv[-1] = (sleep_iv[-1][0], max(sleep_iv[-1][1], z))
            else:
                sleep_iv.append((a, z))
        stage_at: dict[int, str] = {}
        for r in data["sleep"]:
            if r.text in SLEEP_STAGES and r.end_at:
                for m in range(int(r.start_at.timestamp()) // 60, int(r.end_at.timestamp()) // 60):
                    if stage_at.get(m) in (None, "sleeping", "unknown"):
                        stage_at[m] = r.text

        def minutes(ivs: list[tuple[datetime, datetime]]) -> set[int]:
            out_m: set[int] = set()
            for a, z in ivs:
                out_m.update(range(int(a.timestamp()) // 60, int(z.timestamp()) // 60 + 1))
            return out_m

        workout_min, sleep_min = minutes(workouts), minutes(sleep_iv)

        def moving(t: datetime) -> bool:
            b = int(t.timestamp()) // BUCKET_S
            if (steps_b.get(b - 2, 0) + steps_b.get(b - 1, 0) + steps_b.get(b, 0)
                    + steps_b.get(b + 1, 0)) >= ACTIVE_STEPS:
                return True
            return int(t.timestamp()) // 60 in workout_min

        def asleep(t: datetime) -> bool:
            return int(t.timestamp()) // 60 in sleep_min

        # --- heart rate ---
        # one value per minute: watches measure every second during workouts, and denser
        # sampling must not weigh more
        per_min: dict[int, list[float]] = defaultdict(list)
        for r in data["hr"]:
            if inside(r) and 25 <= r.value <= 230:
                per_min[int(r.start_at.timestamp()) // 60].append(r.value)
        hr = [_Point(datetime.fromtimestamp(m * 60, UTC), statistics.fmean(v))
              for m, v in sorted(per_min.items())]
        rest_records = [r.value for r in data["rest_hr"] if inside(r)]
        if hr:
            calm, sleeping_hr = [], []
            for r in hr:
                if asleep(r.start_at):
                    sleeping_hr.append(r)
                elif not moving(r.start_at):
                    calm.append(r)
            calm_v = [r.value for r in calm]
            if rest_records:
                base, base_src = statistics.median(rest_records), "по данным часов"
            elif calm_v:
                base, base_src = _pct(calm_v, 0.15), "оценка по спокойным замерам"
            else:
                base, base_src = _pct([r.value for r in hr], 0.1), "грубая оценка"
            threshold = max(base + 20, base * 1.25)
            elevated = [r for r in calm if r.value >= threshold]

            by_hour: dict[int, list[float]] = defaultdict(list)
            el_hour: dict[int, int] = defaultdict(int)
            for r in calm:
                by_hour[loc(r.start_at).hour].append(r.value)
            for r in elevated:
                el_hour[loc(r.start_at).hour] += 1
            hours = []
            for h in range(24):
                v = by_hour.get(h, [])
                if v:
                    hours.append({"hour": h, "avg": round(statistics.fmean(v)),
                                  "samples": len(v), "stress_share":
                                  round(el_hour.get(h, 0) / len(v), 2)})
            stress_hours = sorted((x for x in hours if x["samples"] >= 3 and x["stress_share"]),
                                  key=lambda x: -x["stress_share"])[:4]

            def episodes(rows: list[_Point], gap_min: int = 15) -> list[dict]:
                eps: list[dict] = []
                for r in rows:
                    t = r.start_at
                    if eps and (t - eps[-1]["_end"]).total_seconds() <= gap_min * 60:
                        e = eps[-1]
                        e["_end"], e["max"] = t, max(e["max"], r.value)
                        e["n"] += 1
                    else:
                        eps.append({"_start": t, "_end": t, "max": r.value, "n": 1})
                out_e = []
                for e in eps:
                    s_, z = loc(e["_start"]), loc(e["_end"])
                    out_e.append({"start": s_.isoformat(timespec="minutes"),
                                  "end": z.isoformat(timespec="minutes"),
                                  "minutes": max(1, round((z - s_).total_seconds() / 60)),
                                  "max": round(e["max"]), "samples": e["n"]})
                return out_e

            # a lone high minute is noise (talking, standing up): episodes need a few minutes
            stress_eps = sorted((e for e in episodes(elevated) if e["samples"] >= 3),
                                key=lambda e: (-e["minutes"], -e["max"]))
            high_rest = [e for e in episodes([r for r in calm if r.value > HIGH_REST_BPM])
                         if e["samples"] >= 2]
            top = max(hr, key=lambda r: r.value)
            daily: dict[str, list[float]] = defaultdict(list)
            for r in hr:
                daily[loc(r.start_at).date().isoformat()].append(r.value)
            weekday_stress: dict[int, list[int]] = defaultdict(lambda: [0, 0])
            for r in calm:
                wd = loc(r.start_at).weekday()
                weekday_stress[wd][1] += 1
                if r.value >= threshold:
                    weekday_stress[wd][0] += 1
            out["heart"] = {
                "samples": len(hr), "resting": round(base), "resting_source": base_src,
                "stress_threshold": round(threshold),
                "avg_awake_calm": round(statistics.fmean(calm_v)) if calm_v else None,
                "avg_sleep": round(statistics.fmean(r.value for r in sleeping_hr))
                if sleeping_hr else None,
                "max": {"bpm": round(top.value), "at": loc(top.start_at).isoformat(
                    timespec="minutes"), "moving": moving(top.start_at)},
                "min": round(min(r.value for r in hr)),
                "calm_samples": len(calm), "elevated_calm_samples": len(elevated),
                "stress_share": round(len(elevated) / len(calm), 3) if calm else 0,
                "by_hour": hours, "stress_hours": stress_hours,
                "stress_episodes": stress_eps[:6], "stress_episode_count": len(stress_eps),
                "high_at_rest": sorted(high_rest, key=lambda e: -e["max"])[:6],
                "high_at_rest_count": len(high_rest),
                "weekday_stress": {wd: round(a / n, 2) for wd, (a, n) in
                                   sorted(weekday_stress.items()) if n >= 10},
                "daily": [{"date": d, "min": round(min(v)), "avg": round(statistics.fmean(v)),
                           "max": round(max(v))} for d, v in sorted(daily.items())],
            }
        if rest_records:
            out.setdefault("heart", {})["resting_daily"] = [
                {"date": loc(r.start_at).date().isoformat(), "bpm": round(r.value)}
                for r in data["rest_hr"] if inside(r)]

        # --- HRV ---
        hrv = [r for r in data["hrv"] if inside(r) and 0 < r.value < 400]
        if hrv:
            by_d: dict[str, list[float]] = defaultdict(list)
            for r in hrv:
                by_d[loc(r.start_at).date().isoformat()].append(r.value)
            avg = statistics.fmean(r.value for r in hrv)
            daily_h = [{"date": d, "ms": round(statistics.fmean(v))} for d, v in
                       sorted(by_d.items())]
            out["hrv"] = {"avg_ms": round(avg), "daily": daily_h,
                          "low_days": [d for d in daily_h if d["ms"] < avg * 0.8]}

        # --- sleep ---
        nights = []
        for a, z in sleep_iv:
            if not (start <= z < end + timedelta(hours=1)):
                continue
            stages: dict[str, float] = defaultdict(float)
            for m in range(int(a.timestamp()) // 60, int(z.timestamp()) // 60):
                if m in stage_at:
                    stages[stage_at[m]] += 1
            total = (z - a).total_seconds() / 60
            asleep_min = total - stages.get("awake", 0) - stages.get("out_of_bed", 0)
            nights.append({"date": loc(z).date().isoformat(),
                           "bed": loc(a).strftime("%H:%M"), "wake": loc(z).strftime("%H:%M"),
                           "minutes": round(asleep_min),
                           "nap": asleep_min < 180 and 9 <= loc(a).hour < 21,
                           "stages": {k: round(v) for k, v in stages.items()
                                      if k in STAGE_RU}})
        if nights:
            main = [n for n in nights if not n["nap"]] or nights
            out["sleep"] = {"nights": nights,
                            "avg_minutes": round(statistics.fmean(n["minutes"] for n in main)),
                            "shortest": min(main, key=lambda n: n["minutes"]),
                            "longest": max(main, key=lambda n: n["minutes"]),
                            "naps": sum(1 for n in nights if n["nap"])}

        # --- steps ---
        if steps_day:
            days_l = [{"date": d, "steps": round(v)} for d, v in sorted(steps_day.items())]
            out["steps"] = {"daily": days_l,
                            "avg": round(statistics.fmean(d["steps"] for d in days_l)),
                            "best": max(days_l, key=lambda d: d["steps"]),
                            "active_hours": [h for h, _ in sorted(
                                steps_hour.items(), key=lambda kv: -kv[1])[:3]]}

        # --- the rest ---
        spo2 = [r for r in data["spo2"] if inside(r) and 50 <= r.value <= 100]
        if spo2:
            low = [r for r in spo2 if r.value < 92]
            out["spo2"] = {"avg": round(statistics.fmean(r.value for r in spo2), 1),
                           "min": round(min(r.value for r in spo2)),
                           "low": [{"at": loc(r.start_at).isoformat(timespec="minutes"),
                                    "pct": round(r.value)} for r in low[:5]],
                           "low_count": len(low)}
        resp = [r.value for r in data["resp"] if inside(r)]
        if resp:
            out["resp"] = {"avg": round(statistics.fmean(resp), 1)}
        weight = [r for r in data["weight"] if inside(r)]
        if weight:
            out["weight"] = {"first": round(weight[0].value, 1), "last": round(weight[-1].value, 1),
                             "change": round(weight[-1].value - weight[0].value, 1)}
        bp = [r for r in data["bp"] if inside(r) and r.value2]
        if bp:
            out["bp"] = {"last": f"{round(bp[-1].value)}/{round(bp[-1].value2 or 0)}",
                         "avg": f"{round(statistics.fmean(r.value for r in bp))}/"
                                f"{round(statistics.fmean(r.value2 or 0 for r in bp))}",
                         "count": len(bp)}
        ex = [r for r in ex_kept if inside(r)]
        if ex:
            kinds: dict[str, float] = defaultdict(float)
            for r in ex:
                kinds[r.text or "тренировка"] += ((r.end_at or r.start_at) - r.start_at)\
                    .total_seconds() / 60
            out["exercise"] = {"count": len(ex), "minutes": round(sum(kinds.values())),
                               "types": {k: round(v) for k, v in kinds.items()}}
        cal = [r.value for r in data["calories"] if inside(r)]
        if cal:
            out["calories"] = {"total": round(sum(cal)),
                               "per_day": round(sum(cal) / out["period"]["days"])}
        return out


WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def _t(iso: str, with_date: bool) -> str:
    t = datetime.fromisoformat(iso)
    return t.strftime("%d.%m %H:%M") if with_date else t.strftime("%H:%M")


def summary_text(a: dict, detail: str = "") -> str:
    """Compact Russian text for the assistant (and the Telegram/answer), from analyze()."""
    p = a["period"]
    multi = p["days"] > 1
    lines = [f"Период: {p['from']} — {p['to']} ({p['days']} дн.), часовой пояс {a['tz']}."]
    h = a.get("heart")
    if h and h.get("samples"):
        lines.append(f"Пульс: {h['samples']} мин. с замерами; покоя ≈{h['resting']} уд/мин "
                     f"({h['resting_source']}); днём в покое в среднем "
                     f"{h['avg_awake_calm'] or '—'}; во сне {h['avg_sleep'] or '—'}; "
                     f"минимум {h['min']}; максимум {h['max']['bpm']} "
                     f"({_t(h['max']['at'], multi)}, "
                     f"{'в движении' if h['max']['moving'] else 'в покое'}).")
        lines.append(f"Признак стресса — пульс ≥{h['stress_threshold']} без движения и не во "
                     f"сне: {round(h['stress_share'] * 100)}% минут в покое, "
                     f"эпизодов: {h['stress_episode_count']}.")
        if h["stress_hours"]:
            lines.append("Часы, когда это бывает чаще всего: " + ", ".join(
                f"{x['hour']:02d}–{(x['hour'] + 1) % 24:02d} ({round(x['stress_share'] * 100)}%)"
                for x in h["stress_hours"]) + ".")
        if h["stress_episodes"]:
            lines.append("Самые долгие эпизоды: " + "; ".join(
                f"{_t(e['start'], multi)}–{_t(e['end'], False)} до {e['max']}"
                for e in h["stress_episodes"][:(15 if detail == "heart" else 4)]) + ".")
        if h["high_at_rest_count"]:
            lines.append(f"Пульс выше {HIGH_REST_BPM} в покое, эпизодов: "
                         f"{h['high_at_rest_count']} — "
                         + "; ".join(f"{_t(e['start'], multi)} до {e['max']} ({e['minutes']} мин)"
                                     for e in h["high_at_rest"][:4]) + ".")
        if len(h.get("weekday_stress", {})) >= 5:
            worst = sorted(h["weekday_stress"].items(), key=lambda kv: -kv[1])[:2]
            lines.append("Дни недели с большим напряжением: " + ", ".join(
                f"{WEEKDAYS[int(d)]} ({round(s * 100)}%)" for d, s in worst) + ".")
        hrs = [x for x in h["by_hour"] if x["samples"] >= 3]
        if hrs:
            lines.append("Средний пульс в покое по часам: " + ", ".join(
                f"{x['hour']:02d}ч {x['avg']}" for x in hrs) + ".")
        if multi and len(h["daily"]) > 1:
            lines.append("По дням (мин/сред/макс): " + "; ".join(
                f"{d['date'][5:]} {d['min']}/{d['avg']}/{d['max']}"
                for d in h["daily"][-(120 if detail == "heart" else 14):]))
    if "hrv" in a:
        v = a["hrv"]
        lines.append(f"HRV (RMSSD) в среднем {v['avg_ms']} мс" + (
            "; заметно ниже обычного: " + ", ".join(f"{d['date'][5:]} {d['ms']}"
                                                   for d in v["low_days"][:5])
            if v["low_days"] else "") + ". Низкий HRV часто бывает при стрессе, недосыпе, "
                                        "болезни.")
    if "sleep" in a:
        s = a["sleep"]
        lines.append(f"Сон: в среднем {_hm(s['avg_minutes'])}; самая короткая ночь "
                     f"{s['shortest']['date'][5:]} ({_hm(s['shortest']['minutes'])})"
                     + (f"; коротких снов/дрём (<3 ч): {s['naps']}" if s.get("naps") else "")
                     + ".")
        for n in s["nights"][-(120 if detail == "sleep" else 7):]:
            st = ", ".join(f"{STAGE_RU[k]} {_hm(v)}" for k, v in n["stages"].items())
            lines.append(f"  {n['date'][5:]}: {n['bed']}–{n['wake']}, {_hm(n['minutes'])}"
                         + (" — дрёма" if n.get("nap") else "") + (f" ({st})" if st else ""))
    if "steps" in a:
        s = a["steps"]
        lines.append(f"Шаги: в среднем {s['avg']} в день; лучший день {s['best']['date'][5:]} "
                     f"({s['best']['steps']}); активнее всего в "
                     + ", ".join(f"{x:02d}ч" for x in s["active_hours"]) + ".")
        if multi:
            lines.append("  " + "; ".join(f"{d['date'][5:]} {d['steps']}"
                                          for d in s["daily"][-(120 if detail == "steps"
                                                                else 14):]))
    if "spo2" in a:
        s = a["spo2"]
        lines.append(f"SpO2: в среднем {s['avg']}%, минимум {s['min']}%"
                     + (f"; ниже 92%: {s['low_count']} раз" if s["low_count"] else "") + ".")
    if "resp" in a:
        lines.append(f"Дыхание: в среднем {a['resp']['avg']} в минуту.")
    if "weight" in a:
        w = a["weight"]
        lines.append(f"Вес: {w['first']} → {w['last']} кг ({w['change']:+}).")
    if "bp" in a:
        lines.append(f"Давление: последнее {a['bp']['last']}, среднее {a['bp']['avg']} "
                     f"({a['bp']['count']} изм.).")
    if "exercise" in a:
        e = a["exercise"]
        lines.append(f"Тренировки: {e['count']}, всего {_hm(e['minutes'])} — " + ", ".join(
            f"{k} {_hm(v)}" for k, v in e["types"].items()) + ".")
    if "calories" in a:
        lines.append(f"Активные калории: {a['calories']['per_day']} в день.")
    if len(lines) == 1:
        lines.append("Данных за период нет. Если часы носились — откройте приложение "
                     "CoreAssistant на телефоне: «Ещё → Здоровье → Синхронизировать».")
    lines.append(DISCLAIMER)
    return "\n".join(lines)
