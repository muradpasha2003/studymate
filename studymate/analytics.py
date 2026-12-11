"""Stats rollups and rule-based recommendations.

The rules are a placeholder for Member 3's model: same output shape
(`recommendations` table), so swapping in the real analyser changes nothing else.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .db import Store, jdumps
from .engine import iso, new_id, parse_ts

TZ = ZoneInfo("Africa/Cairo")


def _local_date(ts: str) -> str:
    return parse_ts(ts).astimezone(TZ).date().isoformat()


def daily(store: Store, student_id: str, date: str | None = None) -> dict:
    date = date or datetime.now(TZ).date().isoformat()
    # started_at is UTC; bucket by the user's local day
    rows = [r for r in store.all("SELECT * FROM sessions WHERE student_id=?", (student_id,))
            if _local_date(r["started_at"]) == date]
    totals = {k: 0.0 for k in ("focused", "distracted", "drowsy", "away")}
    for r in rows:
        for k in totals:
            totals[k] += float(r[f"{k}_s"])
    tracked = sum(totals.values())
    scores = [r["score"] for r in rows if r["score"] is not None]
    return {
        "date": date,
        "sessions": len(rows),
        "tracked_seconds": round(tracked, 1),
        "totals": {k: round(v, 1) for k, v in totals.items()},
        "focus_ratio": round(totals["focused"] / tracked, 3) if tracked else None,
        "score_avg": round(sum(scores) / len(scores), 1) if scores else None,
        "alerts": sum(int(r["alerts"]) for r in rows),
    }


def overview(store: Store, student_id: str, days: int = 7) -> dict:
    today = datetime.now(TZ).date()
    out = []
    for i in range(days - 1, -1, -1):
        out.append(daily(store, student_id, (today - timedelta(days=i)).isoformat()))
    tracked = sum(d["tracked_seconds"] for d in out)
    return {
        "student_id": student_id,
        "days": out,
        "totals": {
            "sessions": sum(d["sessions"] for d in out),
            "tracked_seconds": round(tracked, 1),
            "alerts": sum(d["alerts"] for d in out),
        },
        "focus_ratio": round(sum(d["totals"]["focused"] for d in out) / tracked, 3) if tracked else None,
    }


def rules(store: Store, student_id: str) -> list[dict]:
    """Cheap, explainable suggestions from the last 7 days. Evidence is kept per item."""
    ov = overview(store, student_id, 7)
    tracked = ov["totals"]["tracked_seconds"]
    if tracked < 600:
        return []
    focused = sum(d["totals"]["focused"] for d in ov["days"])
    drowsy = sum(d["totals"]["drowsy"] for d in ov["days"])
    distracted = sum(d["totals"]["distracted"] for d in ov["days"])
    away = sum(d["totals"]["away"] for d in ov["days"])
    alerts = ov["totals"]["alerts"]
    out: list[dict] = []

    def add(kind: str, ar: str, en: str, evidence: dict) -> None:
        out.append({"id": new_id("rec"), "kind": kind, "text_ar": ar, "text_en": en,
                    "evidence": evidence, "created_at": iso(datetime.now(timezone.utc))})

    if drowsy / tracked > 0.10:
        add("sleep", "النعاس واخد ١٠٪+ من وقتك. جرّب سيشنات ٢٥ دقيقة ونام بدري، أحسن من سيشن ساعتين نصه نوم.",
            "Drowsiness is over 10% of tracked time. Shorter 25-minute sessions and earlier sleep beat a two-hour half-asleep session.",
            {"drowsy_ratio": round(drowsy / tracked, 3), "alerts": alerts})
    if distracted / tracked > 0.20:
        add("distraction", "الشرود عالي. سيب الموبايل في أوضة تانية قبل ما تبدأ — اللمبة الصفراء هتفضل تنبهك.",
            "Distraction is high. Leave the phone in another room; the amber light will keep nudging you.",
            {"distracted_ratio": round(distracted / tracked, 3)})
    if away / tracked > 0.15:
        add("breaks", "بتقوم كتير في نص السيشن. خد بريك ٥ دقايق كل ٢٥ دقيقة بدل ما تقوم كل شوية.",
            "You leave mid-session often. Take a planned 5-minute break every 25 minutes instead.",
            {"away_ratio": round(away / tracked, 3)})
    if focused / tracked > 0.75 and tracked > 3600:
        add("streak", "تركيزك فوق ٧٥٪. ارفع مدة السيشن لـ٤٥ دقيقة، الجهاز هيفضل يتابع ويفكرك بالبريك.",
            "Focus is above 75%. Try 45-minute sessions; the device still reminds you to break.",
            {"focus_ratio": round(focused / tracked, 3)})
    best = max(ov["days"], key=lambda d: d["focus_ratio"] or 0)
    if best["focus_ratio"] and best["focus_ratio"] > 0.6:
        add("timing", f"أحسن تركيز عندك كان يوم {best['date']} (نسبة {round(best['focus_ratio']*100)}%). ذاكر في نفس التوقيت.",
            f"Your best focus day was {best['date']} ({round(best['focus_ratio']*100)}% focused). Study at that time again.",
            {"best_day": best["date"], "focus_ratio": best["focus_ratio"]})
    return out


def store_recommendations(store: Store, student_id: str, items: list[dict]) -> None:
    for it in items:
        exists = store.one(
            "SELECT id FROM recommendations WHERE student_id=? AND kind=? AND accepted IS NULL"
            " AND created_at>?", (student_id, it["kind"], iso(datetime.now(timezone.utc) - timedelta(days=2))))
        if exists:
            continue
        store.run(
            "INSERT INTO recommendations (id,student_id,session_id,created_at,kind,text_ar,text_en,"
            "evidence_json,accepted) VALUES (?,?,?,?,?,?,?,?,NULL)",
            (it["id"], student_id, it.get("session_id"), it["created_at"], it["kind"],
             it["text_ar"], it.get("text_en"), jdumps(it.get("evidence", {}))))
