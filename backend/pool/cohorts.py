from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .audit import record
from .auth import Current, Db, Technician
from .cohort_models import Cohort, Wave, WaveSeal
from .constants import MIN_COHORT, MIN_TOTAL, Role, SplitSide
from .survey_models import Survey

router = APIRouter(prefix="/waves", tags=["批次与匿名门槛"])


def load_wave(db, key, *, lock=False):
    query = select(Wave).where(Wave.id == key)
    wave = db.scalar(query.with_for_update() if lock else query)
    if wave is None:
        raise HTTPException(404, "找不到观察批次。")
    return wave


def count_cohorts(db, wave_id):
    tally = select(Survey.cohort_id, func.count(Survey.id)).where(Survey.wave_id == wave_id)
    counts = dict(db.execute(tally.group_by(Survey.cohort_id)).all())
    cohort_rows = db.scalars(select(Cohort).where(Cohort.wave_id == wave_id).order_by(Cohort.code))
    return [(cohort, counts.get(cohort.id, 0)) for cohort in cohort_rows]


def get_seal(db, wave_id, side):
    return db.scalar(select(WaveSeal).where(WaveSeal.wave_id == wave_id, WaveSeal.side == side))


def snapshot_surveys(db, wave_id, side, max_survey_id):
    """只取封存瞬间已经收下的答卷，封存后才到的记录不进入计算。"""
    query = (select(Survey).where(Survey.wave_id == wave_id, Survey.id <= max_survey_id)
             .order_by(Survey.id))
    if side is not None:
        query = query.join(Cohort, Cohort.id == Survey.cohort_id).where(Cohort.split == side)
    return db.scalars(query).all()


def side_counts(counts, side):
    return [(cohort, size) for cohort, size in counts if cohort.split == side]


def side_gate(counts, side):
    rows = side_counts(counts, side)
    missing = [cohort.code for cohort, size in rows if size < MIN_COHORT]
    total = sum(size for _, size in rows)
    return {"cohorts": len(rows), "total": total, "missing": missing,
            "eligible": bool(rows) and not missing and total >= MIN_TOTAL}


def require_side_gate(counts, side, label):
    gate = side_gate(counts, side)
    if gate["missing"]:
        raise HTTPException(409, f"{label}侧教练组 {'、'.join(gate['missing'])} 未达到 {MIN_COHORT} 份匿名门槛，"
                                 "禁止封存。")
    if gate["cohorts"] == 0:
        raise HTTPException(409, f"{label}侧还没有分配班组。")
    if gate["total"] < MIN_TOTAL:
        raise HTTPException(409, f"{label}侧需要至少 {MIN_TOTAL} 份完整观察才能封存。")


def _seal_display(seal):
    return None if seal is None else {"id": seal.id, "side": seal.side, "count": seal.survey_count,
                                      "max_survey_id": seal.max_survey_id,
                                      "sealed_by": seal.sealed_by,
                                      "sealed_at": seal.sealed_at.isoformat() if seal.sealed_at else None}


def describe_wave(db, wave, actor):
    counts = count_cohorts(db, wave.id)
    seals = {seal.side: seal for seal in
             db.scalars(select(WaveSeal).where(WaveSeal.wave_id == wave.id))}
    payload = {
        "id": wave.id, "code": wave.code, "title": wave.title, "form_id": wave.form_id,
        "state": wave.state, "next_wave_id": wave.next_wave_id,
        "split_planned": bool(wave.split_planned),
        "cohorts": [{"id": item.id, "code": item.code, "label": item.label, "planned": item.planned,
                     "split": item.split,
                     "collected": size if size >= MIN_COHORT or actor.role != Role.VIEWER else None,
                     "eligible": size >= MIN_COHORT} for item, size in counts],
        "seals": {side: _seal_display(seals.get(side)) for side in
                  (SplitSide.FIT, SplitSide.HOLDOUT)},
    }
    if actor.role != Role.VIEWER:
        payload["gate"] = {side: side_gate(counts, side) for side in (SplitSide.FIT, SplitSide.HOLDOUT)}
    return payload


class SplitAssignment(BaseModel):
    cohort_id: int = Field(gt=0)
    side: SplitSide


class SplitPlan(BaseModel):
    assignments: list[SplitAssignment] = Field(min_length=2, max_length=200)


@router.get("")
def waves(db: Db, actor: Current):
    rows = db.scalars(select(Wave).order_by(Wave.id.desc())).all()
    return [describe_wave(db, wave, actor) for wave in rows]


@router.put("/{wave_id}/split")
def plan_split(wave_id: int, plan: SplitPlan, db: Db, actor: Technician):
    wave = load_wave(db, wave_id, lock=True)
    if db.scalar(select(func.count(Survey.id)).where(Survey.wave_id == wave.id)):
        raise HTTPException(409, "本轮已经开始收卷，不能再调整拟合与留验的课组。")
    if get_seal(db, wave.id, SplitSide.FIT) or get_seal(db, wave.id, SplitSide.HOLDOUT):
        raise HTTPException(409, "本轮已有封存记录，不能再调整分组。")
    cohorts = list(db.scalars(select(Cohort).where(Cohort.wave_id == wave.id)))
    by_id = {cohort.id: cohort for cohort in cohorts}
    chosen = [entry.cohort_id for entry in plan.assignments]
    if len(chosen) != len(set(chosen)) or set(chosen) != set(by_id):
        raise HTTPException(409, "须为本轮每个班组各指定一次拟合或留验。")
    sides = {entry.side for entry in plan.assignments}
    if sides != {SplitSide.FIT, SplitSide.HOLDOUT}:
        raise HTTPException(409, "拟合侧和留验侧都必须至少保留一个班组。")
    for entry in plan.assignments:
        by_id[entry.cohort_id].split = entry.side
    wave.split_planned = True
    record(db, actor.username, "plan_fit_holdout_split", wave.code)
    db.commit()
    return describe_wave(db, wave, actor)
