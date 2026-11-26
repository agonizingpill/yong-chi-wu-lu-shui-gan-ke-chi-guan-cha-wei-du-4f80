from hashlib import sha256

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, conint
from sqlalchemy import select

from .audit import record
from .auth import Db, Technician
from .cohort_models import Cohort
from .cohorts import get_seal, load_wave
from .constants import SplitSide, WaveState
from .form_models import FormItem
from .survey_models import Answer, Survey

router = APIRouter(prefix="/surveys", tags=["匿名观察"])

Scores = conint(strict=True, ge=1, le=5)


class AnswerSheet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wave_id: int = Field(gt=0)
    cohort_id: int = Field(gt=0)
    ticket: str = Field(pattern=r"^[a-fA-F0-9]{16,32}$")
    consent: StrictBool
    answers: dict[int, Scores] = Field(min_length=2, max_length=12)


@router.post("", status_code=201)
def register(sheet: AnswerSheet, db: Db, actor: Technician):
    if not sheet.consent:
        raise HTTPException(409, "只有同意匿名汇总的问卷可以提交。")
    wave = load_wave(db, sheet.wave_id, lock=True)
    cohort = db.get(Cohort, sheet.cohort_id)
    if cohort is None or cohort.wave_id != wave.id:
        raise HTTPException(409, "教练组不属于该轮观察表。")
    if cohort.split == SplitSide.FIT and get_seal(db, wave.id, SplitSide.FIT) is not None:
        raise HTTPException(409, "拟合侧的课组已封存开算，不再接收拟合答卷；请提交到留验课组。")
    fit_running = (wave.split_planned and cohort.split == SplitSide.HOLDOUT
                   and wave.state == WaveState.ANALYZING
                   and get_seal(db, wave.id, SplitSide.HOLDOUT) is None)
    if wave.state != WaveState.COLLECTING and not fit_running:
        raise HTTPException(409, "当前批次已冻结，只能在下一轮表单收集。")
    needed = set(db.scalars(select(FormItem.item_id).where(FormItem.form_id == wave.form_id)))
    if needed != sheet.answers.keys():
        raise HTTPException(422, "请按本轮版本完成所有量表条目。")
    fingerprint = sha256(sheet.ticket.lower().encode()).hexdigest()
    row = Survey(wave_id=wave.id, cohort_id=cohort.id, ticket_hash=fingerprint,
                 marks=[Answer(item_id=i, raw_value=value) for i, value in sorted(sheet.answers.items())])
    db.add(row)
    record(db, actor.username, "receive_consent", wave.code)
    db.commit()
    return {"accepted": True, "wave_code": wave.code}
