import logging
from uuid import uuid4

from fastapi import HTTPException
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, func, select

from .audit import record
from .cohort_models import WaveSeal
from .cohorts import (count_cohorts, get_seal, load_wave, require_side_gate, side_gate,
                      snapshot_surveys)
from .constants import (MIN_COHORT, MIN_TOTAL, ReportKind, ReportState, SplitSide, WaveState)
from .factor_math import UnfitObservation, identify_factors, score_holdout
from .form_models import FormItem, Item
from .report_models import FactorReport
from .settings import QUEUE_KEY, REDIS_URL
from .survey_models import Survey

logger = logging.getLogger("pool.reports")


def get_report(db, report_id, *, lock=False):
    query = select(FactorReport).where(FactorReport.id == report_id)
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "找不到因子核校单。")
    return row


def display_report(row):
    return {"id": row.id, "wave_id": row.wave_id, "code": row.code, "kind": row.kind,
            "state": row.state, "reviewed_by": row.reviewed_by, "review_note": row.review_note,
            "findings": row.findings}


def latest_fit_report(db, wave_id, *, ready_only=False):
    query = (select(FactorReport)
             .where(FactorReport.wave_id == wave_id, FactorReport.kind == ReportKind.FIT)
             .order_by(FactorReport.id.desc()).limit(1))
    if ready_only:
        query = query.where(FactorReport.state.in_([ReportState.READY, ReportState.APPROVED]))
    return db.scalar(query)


def _max_survey_id(db, wave_id):
    return db.scalar(select(func.max(Survey.id)).where(Survey.wave_id == wave_id)) or 0


def _enqueue(report):
    try:
        Redis.from_url(REDIS_URL, socket_timeout=3, socket_connect_timeout=2).lpush(QUEUE_KEY, report.id)
    except RedisError:
        logger.warning("Database request retained: %s", report.code)


def queue_report(db, wave_id, actor):
    wave = load_wave(db, wave_id, lock=True)
    if wave.state != WaveState.COLLECTING:
        raise HTTPException(409, "本轮已冻结，不能重复提报。")
    counts = count_cohorts(db, wave.id)
    if wave.split_planned:
        if any(cohort.split is None for cohort, _ in counts):
            raise HTTPException(409, "请先为本轮每个班组指定拟合或留验，再封存拟合侧。")
        require_side_gate(counts, SplitSide.FIT, "拟合")
        if get_seal(db, wave.id, SplitSide.FIT) is not None:
            raise HTTPException(409, "拟合侧已经封存。")
        seal = WaveSeal(wave_id=wave.id, side=SplitSide.FIT, max_survey_id=_max_survey_id(db, wave.id),
                        survey_count=side_gate(counts, SplitSide.FIT)["total"], sealed_by=actor)
        db.add(seal)
        record(db, actor, "seal_fit_collection", wave.code)
    else:
        missing = [item.code for item, size in counts if size < MIN_COHORT]
        if missing:
            raise HTTPException(409, f"教练组 {'、'.join(missing)} 未达到 {MIN_COHORT} 份匿名门槛，禁止合并。")
        if sum(size for _, size in counts) < MIN_TOTAL:
            raise HTTPException(409, f"合并建模需要至少 {MIN_TOTAL} 份完整观察。")
        # 未分组的旧轮次也留一份快照，计算中断重跑时仍用封存时收下的答卷。
        db.add(WaveSeal(wave_id=wave.id, side=SplitSide.FIT, max_survey_id=_max_survey_id(db, wave.id),
                        survey_count=sum(size for _, size in counts), sealed_by=actor))
        record(db, actor, "seal_fit_collection", wave.code)
    report = FactorReport(wave_id=wave.id, code="FA-" + uuid4().hex[:10].upper(), kind=ReportKind.FIT,
                          state=ReportState.QUEUED, requested_by=actor)
    wave.state = WaveState.ANALYZING
    db.add(report)
    record(db, actor, "freeze_for_fit", wave.code)
    db.commit()
    _enqueue(report)
    return report


def seal_holdout(db, wave_id, actor):
    wave = load_wave(db, wave_id, lock=True)
    if not wave.split_planned:
        raise HTTPException(409, "本轮没有在收卷前划分拟合与留验课组。")
    if wave.state not in (WaveState.COLLECTING, WaveState.REVIEW):
        raise HTTPException(409, "拟合侧仍在计算或本轮已封存，暂不能封存留验侧。")
    fit = latest_fit_report(db, wave.id, ready_only=True)
    if fit is None or fit.findings is None or "model" not in fit.findings:
        raise HTTPException(409, "须先完成并产出拟合侧的标准化与模型，才能封存留验。")
    if fit.state != ReportState.APPROVED:
        raise HTTPException(409, "须先核校拟合侧的因子结果，留验只能沿用已定稿的模型。")
    if get_seal(db, wave.id, SplitSide.HOLDOUT) is not None:
        raise HTTPException(409, "留验侧已经封存。")
    counts = count_cohorts(db, wave.id)
    require_side_gate(counts, SplitSide.HOLDOUT, "留验")
    seal = WaveSeal(wave_id=wave.id, side=SplitSide.HOLDOUT, max_survey_id=_max_survey_id(db, wave.id),
                    survey_count=side_gate(counts, SplitSide.HOLDOUT)["total"], sealed_by=actor)
    db.add(seal)
    report = FactorReport(wave_id=wave.id, code="BL-" + uuid4().hex[:10].upper(), kind=ReportKind.HOLDOUT,
                          state=ReportState.QUEUED, requested_by=actor)
    wave.state = WaveState.VALIDATING
    db.add(report)
    record(db, actor, "seal_holdout_collection", wave.code)
    db.commit()
    _enqueue(report)
    return report


def _surveys_for(db, report, wave):
    """计算只认封存时收下的答卷；中断重跑沿用同一快照，不读封存后新到的记录。"""
    if report.kind == ReportKind.HOLDOUT:
        seal = get_seal(db, wave.id, SplitSide.HOLDOUT)
        if seal is None:
            raise UnfitObservation("留验封存记录缺失，不能重新计分。")
        return snapshot_surveys(db, wave.id, SplitSide.HOLDOUT, seal.max_survey_id)
    seal = get_seal(db, wave.id, SplitSide.FIT)
    if seal is None:
        raise UnfitObservation("拟合封存记录缺失，不能重新拟合。")
    side = SplitSide.FIT if wave.split_planned else None
    return snapshot_surveys(db, wave.id, side, seal.max_survey_id)


def _reopen(db, report, wave, error):
    report.state, report.review_note = ReportState.FAILED, str(error)
    if report.kind == ReportKind.HOLDOUT:
        db.execute(delete(WaveSeal).where(WaveSeal.wave_id == wave.id,
                                          WaveSeal.side == SplitSide.HOLDOUT))
        # 留验侧计分失败时退回收集，可补齐后重新封存，不影响已完成的拟合侧。
        wave.state = WaveState.COLLECTING
        record(db, "worker", "reopen_holdout_collection", wave.code)
        return
    db.execute(delete(WaveSeal).where(WaveSeal.wave_id == wave.id, WaveSeal.side == SplitSide.FIT))
    if wave.split_planned:
        record(db, "worker", "reopen_fit_collection", wave.code)
    wave.state = WaveState.COLLECTING


def do_pending(db):
    pending = db.scalar(select(FactorReport).where(FactorReport.state == ReportState.QUEUED)
                        .order_by(FactorReport.id).limit(1).with_for_update(skip_locked=True))
    if pending is None:
        return False
    wave = load_wave(db, pending.wave_id, lock=True)
    try:
        if pending.kind == ReportKind.HOLDOUT:
            fit = latest_fit_report(db, wave.id, ready_only=True)
            if fit is None or fit.findings is None:
                raise UnfitObservation("找不到可沿用的拟合模型。")
            pending.findings = {"kind": ReportKind.HOLDOUT, "fit_report": fit.code,
                                "fit_input_sha256": fit.findings.get("input_sha256"),
                                **score_holdout(fit.findings["model"], _surveys_for(db, pending, wave))}
        else:
            items = db.scalars(select(Item).join(FormItem, FormItem.item_id == Item.id)
                               .where(FormItem.form_id == wave.form_id)
                               .order_by(FormItem.position)).all()
            pending.findings = identify_factors(items, _surveys_for(db, pending, wave))
    except UnfitObservation as error:
        _reopen(db, pending, wave, error)
    else:
        pending.state = ReportState.READY
        # 划分了留验时，拟合算完仍要给留验侧继续收卷；全部封存后才进入等待版次。
        if pending.kind == ReportKind.FIT and wave.split_planned:
            wave.state = WaveState.COLLECTING
        else:
            wave.state = WaveState.REVIEW
    record(db, "worker", f"factor_{pending.state}", pending.code)
    db.commit()
    return True


def latest_holdout_report(db, wave_id):
    return db.scalar(select(FactorReport)
                     .where(FactorReport.wave_id == wave_id, FactorReport.kind == ReportKind.HOLDOUT)
                     .order_by(FactorReport.id.desc()).limit(1))


def approve(db, report_id, note, actor):
    report = get_report(db, report_id, lock=True)
    if report.state != ReportState.READY:
        raise HTTPException(409, "须先完成待核校的结果。")
    if actor == report.requested_by:
        raise HTTPException(409, "请交由不同岗位核校。")
    report.state, report.review_note, report.reviewed_by = ReportState.APPROVED, note, actor
    record(db, actor, "approve_factor_review", report.code)
    db.commit()
    return report
