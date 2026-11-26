"""拟合/留验盲测流程的端到端测试：使用临时 SQLite 与内存 Redis 替身。"""
import importlib
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["JWT_SECRET"] = "test-secret"
os.environ["SEED_DEMO"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import pool.database as database
import pool.settings as settings
import pool.report_control as report_control
import pool.auth as auth
from pool import app as app_module
from pool.database import Base
from pool.form_models import EditionRegister, FormItem, Item, ObservationForm
from pool.identity_models import Operator
from pool.constants import FormState, WaveState
from pool.cohort_models import Cohort, Wave
from pool.survey_models import Answer, Survey

PASSWORD = "Waterline2026!"

ITEMS = (
    ("CW-01", "开场登记", False, True),
    ("CW-02", "清楚轮次", False, False),
    ("CW-03", "等待不清", True, False),
    ("CW-04", "主动提问", False, False),
    ("CW-05", "互相描述", False, False),
    ("CW-06", "收课沉默", True, False),
)


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine("sqlite+pysqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "open_session", Session)
    monkeypatch.setattr(app_module, "initialize", lambda: None)
    monkeypatch.setattr(report_control, "Redis", _FakeRedis)
    monkeypatch.setattr(app_module, "SEED_DEMO", False)
    # redis ping in /health
    import pool.app
    monkeypatch.setattr(pool.app, "Redis", _FakeRedis)
    with Session() as db:
        for username, role in (("shu", "technician"), ("fang", "supervisor"), ("cheng", "viewer")):
            db.add(Operator(username=username, display_name=username, role=role,
                            password_digest=auth.hash_password(PASSWORD)))
        items = []
        for code, prompt, rev, pinned in ITEMS:
            item = Item(code=code, prompt=prompt, domain="x", reversed=rev, pinned=pinned)
            db.add(item)
            items.append(item)
        db.flush()
        form = ObservationForm(edition="LW-01", title="基线", state=FormState.ACTIVE, signed_by="fang",
                               sections=[FormItem(item_id=i.id, position=n) for n, i in enumerate(items, 1)])
        db.add(form)
        db.flush()
        db.add(EditionRegister(id=1, current_form_id=form.id))
        wave = Wave(code="POND-1", title="测试轮", form_id=form.id, state=WaveState.COLLECTING)
        db.add(wave)
        db.flush()
        for n, code in enumerate(("A", "B", "C", "D"), 1):
            db.add(Cohort(wave_id=wave.id, code=code, label=code, planned=16))
        db.commit()
    c = TestClient(app_module.app)
    with c:
        yield c, Session


class _FakeRedis:
    def __init__(self, *a, **k):
        pass
    @classmethod
    def from_url(cls, *a, **k):
        return cls()
    def lpush(self, *a):
        return 1
    def ping(self):
        return True
    def brpop(self, *a, **k):
        return None


def token(client, username):
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def submit(client, tok, wave_id, cohort_id, ticket, answers):
    return client.post("/surveys", headers=tok, json={
        "wave_id": wave_id, "cohort_id": cohort_id, "ticket": ticket,
        "consent": True, "answers": {str(k): v for k, v in answers.items()}})


def ids(Session):
    with Session() as db:
        wave = db.scalar(select(Wave))
        cohorts = {c.code: c.id for c in db.scalars(select(Cohort))}
        items = list(db.scalars(select(Item).order_by(Item.id)))
        return wave.id, cohorts, [i.id for i in items]


def tk(seed):
    from hashlib import sha256
    return sha256(seed.encode()).hexdigest()[:16]


def make_answers(values):
    return {i + 1: v for i, v in enumerate(values)}


def test_full_blind_flow(client):
    c, Session = client
    tech = token(c, "shu")
    sup = token(c, "fang")
    wave_id, cohorts, item_ids = ids(Session)

    # 收卷前分组：A/B 拟合，C/D 留验
    plan = {"assignments": [
        {"cohort_id": cohorts["A"], "side": "fit"},
        {"cohort_id": cohorts["B"], "side": "fit"},
        {"cohort_id": cohorts["C"], "side": "holdout"},
        {"cohort_id": cohorts["D"], "side": "holdout"}]}
    r = c.put(f"/waves/{wave_id}/split", headers=tech, json=plan)
    assert r.status_code == 200, r.text
    assert r.json()["split_planned"] is True

    # 收卷后不能改分组
    submit(c, tech, wave_id, cohorts["A"], tk("one"), make_answers([1, 2, 3, 4, 5, 1]))
    r = c.put(f"/waves/{wave_id}/split", headers=tech, json=plan)
    assert r.status_code == 409

    # 拟合侧未达门槛不能封存
    r = c.post("/factors", headers=tech, json={"wave_id": wave_id})
    assert r.status_code == 409

    patterns = [[1, 2, 3, 4, 5, 1], [5, 4, 2, 1, 2, 5], [2, 3, 4, 4, 3, 2], [4, 2, 1, 5, 4, 4]]
    n = 0
    for code in ("A", "B"):
        for k in range(12):
            ans = [((v + k + n) % 5) + 1 for v in patterns[n % 4]]
            assert submit(c, tech, wave_id, cohorts[code], tk(f"fit-{code}-{k}"), make_answers(ans)).status_code == 201
            n += 1

    r = c.post("/factors", headers=tech, json={"wave_id": wave_id})
    assert r.status_code == 202, r.text
    fit_report = r.json()
    assert fit_report["kind"] == "fit"

    # 手动跑 worker
    with Session() as db:
        assert report_control.do_pending(db) is True
    r = c.get(f"/factors/{fit_report['id']}", headers=sup)
    fit = r.json()
    assert fit["state"] == "ready", fit
    assert "model" in fit["findings"]

    # 拟合侧封存后不再收拟合卷
    r = submit(c, tech, wave_id, cohorts["A"], tk("late-fit"), make_answers([1, 1, 1, 1, 1, 1]))
    assert r.status_code == 409
    # 但留验课照常收卷
    r = submit(c, tech, wave_id, cohorts["C"], tk("early-holdout"), make_answers([2, 3, 4, 2, 3, 4]))
    assert r.status_code == 201, r.text

    # 拟合未核校不能封存留验
    r = c.post("/factors/holdout", headers=tech, json={"wave_id": wave_id})
    assert r.status_code == 409

    # 核校拟合结果
    r = c.post(f"/factors/{fit['id']}/approve", headers=sup, json={"note": "两因子正交，反向条目已校正"})
    assert r.status_code == 200, r.text

    # 留验侧门槛未达
    r = c.post("/factors/holdout", headers=tech, json={"wave_id": wave_id})
    assert r.status_code == 409

    m = 0
    for code in ("C", "D"):
        for k in range(12):
            ans = [((v + k + m + 2) % 5) + 1 for v in patterns[m % 4]]
            ticket = tk(f"hold-{code}-{k}")
            resp = submit(c, tech, wave_id, cohorts[code], ticket, make_answers(ans))
            assert resp.status_code == 201, resp.text
            m += 1

    r = c.post("/factors/holdout", headers=tech, json={"wave_id": wave_id})
    assert r.status_code == 202, r.text
    holdout_report = r.json()
    assert holdout_report["kind"] == "holdout"

    with Session() as db:
        assert report_control.do_pending(db) is True
    r = c.get(f"/factors/{holdout_report['id']}", headers=sup)
    hold = r.json()
    assert hold["state"] == "ready", hold
    assert hold["findings"]["kind"] == "holdout"
    assert hold["findings"]["fit_report"] == fit["code"]
    assert hold["findings"]["count"] == 25  # 24 份 + 拟合期间提前交来的 1 份留验卷
    assert isinstance(hold["findings"]["mean_log_likelihood"], float)

    # 留验未核校前不能封存本轮发新表
    publish = {"report_id": fit["id"], "edition": "LW-02", "title": "下一轮观察表",
               "next_code": "POND-2", "next_title": "下一轮课池复采",
               "item_ids": [item_ids[0], item_ids[1], item_ids[3], item_ids[4]]}
    assert c.post("/forms/publish", headers=sup, json=publish).status_code == 409
    # 核校留验结果后，本轮才封存并开放下一轮
    assert c.post(f"/factors/{hold['id']}/approve", headers=sup,
                  json={"note": "留验盲测平均对数似然可接受"}).status_code == 200
    published = c.post("/forms/publish", headers=sup, json=publish)
    assert published.status_code == 201, published.text


def test_sealed_snapshot_ignores_late_surveys(client):
    """封存后才到的答卷不进入计算，重跑也用同一快照。"""
    c, Session = client
    tech = token(c, "shu")
    sup = token(c, "fang")
    wave_id, cohorts, item_ids = ids(Session)
    plan = {"assignments": [
        {"cohort_id": cohorts["A"], "side": "fit"},
        {"cohort_id": cohorts["B"], "side": "fit"},
        {"cohort_id": cohorts["C"], "side": "holdout"},
        {"cohort_id": cohorts["D"], "side": "holdout"}]}
    assert c.put(f"/waves/{wave_id}/split", headers=tech, json=plan).status_code == 200

    patterns = [[1, 2, 3, 4, 5, 1], [5, 4, 2, 1, 2, 5], [2, 3, 4, 4, 3, 2], [4, 2, 1, 5, 4, 4]]
    n = 0
    for code in ("A", "B"):
        for k in range(12):
            ans = [((v + k + n) % 5) + 1 for v in patterns[n % 4]]
            assert submit(c, tech, wave_id, cohorts[code], tk(f"fit-{code}-{k}"), make_answers(ans)).status_code == 201
            n += 1
    r = c.post("/factors", headers=tech, json={"wave_id": wave_id})
    fit = r.json()
    with Session() as db:
        report_control.do_pending(db)
    c.post(f"/factors/{fit['id']}/approve", headers=sup, json={"note": "核校通过，保留两因子条目"})

    m = 0
    for code in ("C", "D"):
        for k in range(12):
            ans = [((v + k + m + 2) % 5) + 1 for v in patterns[m % 4]]
            assert submit(c, tech, wave_id, cohorts[code], tk(f"hold-{code}-{k}"), make_answers(ans)).status_code == 201
            m += 1

    r = c.post("/factors/holdout", headers=tech, json={"wave_id": wave_id})
    hold = r.json()

    # 封存后有人提交答卷：先收下的算，封存后到的退回
    late = submit(c, tech, wave_id, cohorts["C"], tk("late-holdout"), make_answers([3, 3, 3, 3, 3, 3]))
    assert late.status_code == 409

    with Session() as db:
        # 模拟封存后又混进一条本侧记录（绕过接口的时间差）
        wave = db.scalar(select(Wave))
        db.add(Survey(wave_id=wave.id, cohort_id=cohorts["D"], ticket_hash="f" * 64,
                      marks=[Answer(item_id=i, raw_value=3) for i in item_ids]))
        db.commit()

    with Session() as db:
        assert report_control.do_pending(db) is True
    got = c.get(f"/factors/{hold['id']}", headers=sup).json()
    assert got["findings"]["count"] == 24

    # 中断恢复：再次执行 queued 报告不会重新读卷
    with Session() as db:
        from pool.report_models import FactorReport
        row = db.get(FactorReport, hold["id"])
        row.state = "queued"
        db.commit()
        assert report_control.do_pending(db) is True
    again = c.get(f"/factors/{hold['id']}", headers=sup).json()
    assert again["findings"]["count"] == 24
    assert again["findings"]["mean_log_likelihood"] == got["findings"]["mean_log_likelihood"]


def test_viewer_cannot_see_unapproved_blind_result(client):
    c, _ = client
    viewer = token(c, "cheng")
    assert c.get("/factors", headers=viewer).json() == []


def test_legacy_wave_without_split_still_fits(client):
    """未分组的旧轮次仍按整轮合并拟合，并保留同一快照。"""
    c, Session = client
    tech = token(c, "shu")
    sup = token(c, "fang")
    wave_id, cohorts, item_ids = ids(Session)
    patterns = [[1, 2, 3, 4, 5, 1], [5, 4, 2, 1, 2, 5], [2, 3, 4, 4, 3, 2], [4, 2, 1, 5, 4, 4]]
    n = 0
    for code in ("A", "B", "C"):
        for k in range(8):
            ans = [((v + k + n) % 5) + 1 for v in patterns[n % 4]]
            assert submit(c, tech, wave_id, cohorts[code], tk(f"legacy-{code}-{k}"),
                          make_answers(ans)).status_code == 201
            n += 1
    # 未达 24 份：门槛拦下
    assert c.post("/factors", headers=tech, json={"wave_id": wave_id}).status_code == 409
    for k in range(8):
        ans = [((v + k + n) % 5) + 1 for v in patterns[n % 4]]
        assert submit(c, tech, wave_id, cohorts["D"], tk(f"legacy-D-{k}"), make_answers(ans)).status_code == 201
        n += 1
    r = c.post("/factors", headers=tech, json={"wave_id": wave_id})
    assert r.status_code == 202, r.text
    fit = r.json()
    assert fit["kind"] == "fit"

    # 封存后新到的卷不进入计算
    with Session() as db:
        wave = db.scalar(select(Wave))
        db.add(Survey(wave_id=wave.id, cohort_id=cohorts["A"], ticket_hash="9" * 64,
                      marks=[Answer(item_id=i, raw_value=2) for i in item_ids]))
        db.commit()
    with Session() as db:
        assert report_control.do_pending(db) is True
    got = c.get(f"/factors/{fit['id']}", headers=sup).json()
    assert got["findings"]["count"] == 32
    # 留验入口对未分组轮次应拒绝
    assert c.post("/factors/holdout", headers=tech, json={"wave_id": wave_id}).status_code == 409
