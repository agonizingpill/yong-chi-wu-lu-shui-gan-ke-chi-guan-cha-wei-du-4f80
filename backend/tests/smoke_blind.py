"""不依赖 PostgreSQL/Redis 的整链冒烟：起 TestClient，走一遍两阶段封存与盲测。

运行：DATABASE_URL=sqlite+pysqlite:///:memory: python3 tests/smoke_blind.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("JWT_SECRET", "smoke")
os.environ.setdefault("SEED_DEMO", "false")

from hashlib import sha256

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import pool.app as app_module
import pool.database as database
import pool.report_control as report_control
import pool.auth as auth
from pool.cohort_models import Cohort, Wave
from pool.constants import FormState, WaveState
from pool.database import Base
from pool.form_models import EditionRegister, FormItem, Item, ObservationForm
from pool.identity_models import Operator


class FakeRedis:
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


ITEMS = (("CW-01", True), ("CW-02", False), ("CW-03", True), ("CW-04", False),
         ("CW-05", False), ("CW-06", True))


def main():
    engine = create_engine("sqlite+pysqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    database.engine, database.open_session = engine, Session
    report_control.Redis = FakeRedis
    app_module.Redis = FakeRedis
    app_module.initialize = lambda: None

    with Session() as db:
        for name, role in (("shu", "technician"), ("fang", "supervisor"), ("cheng", "viewer")):
            db.add(Operator(username=name, display_name=name, role=role,
                            password_digest=auth.hash_password("Waterline2026!")))
        items = []
        for code, padded in ITEMS:
            item = Item(code=code, prompt=code, domain="x", reversed=padded is not None and False,
                        pinned=code == "CW-01")
            db.add(item)
            items.append(item)
        db.flush()
        form = ObservationForm(edition="LW-01", title="基线", state=FormState.ACTIVE, signed_by="fang",
                               sections=[FormItem(item_id=i.id, position=n) for n, i in enumerate(items, 1)])
        db.add(form)
        db.flush()
        db.add(EditionRegister(id=1, current_form_id=form.id))
        wave = Wave(code="POND-9", title="新课池", form_id=form.id, state=WaveState.COLLECTING)
        db.add(wave)
        db.flush()
        for code in ("C1", "C2", "C3", "C4"):
            db.add(Cohort(wave_id=wave.id, code=code, label=code, planned=16))
        db.commit()

    c = TestClient(app_module.app)
    with c:
        def tok(name):
            r = c.post("/auth/login", json={"username": name, "password": "Waterline2026!"})
            return {"Authorization": "Bearer " + r.json()["access_token"]}

        tech, sup, viewer = tok("shu"), tok("fang"), tok("cheng")
        wave = c.get("/waves", headers=tech).json()[0]
        by_code = {row["code"]: row["id"] for row in wave["cohorts"]}

        plan = {"assignments": [{"cohort_id": by_code["C1"], "side": "fit"},
                                {"cohort_id": by_code["C2"], "side": "fit"},
                                {"cohort_id": by_code["C3"], "side": "holdout"},
                                {"cohort_id": by_code["C4"], "side": "holdout"}]}
        assert c.put(f"/waves/{wave['id']}/split", headers=tech, json=plan).status_code == 200

        def sheet(cohort, key, offset):
            answers = {str(i + 1): ((i + offset + key) % 5) + 1 for i in range(6)}
            return c.post("/surveys", headers=tech, json={
                "wave_id": wave["id"], "cohort_id": by_code[cohort],
                "ticket": sha256(f"{cohort}-{key}".encode()).hexdigest()[:16],
                "consent": True, "answers": answers})

        k = 0
        for group in ("C1", "C2"):
            for _ in range(12):
                assert sheet(group, k, k).status_code == 201, sheet(group, k, k).text
                k += 1
        fit = c.post("/factors", headers=tech, json={"wave_id": wave["id"]}).json()
        with Session() as db:
            report_control.do_pending(db)

        # 拟合期间留验课照常收卷，拟合课被拒
        assert sheet("C3", 900, 3).status_code == 201
        assert sheet("C1", 901, 3).status_code == 409
        assert c.post(f"/factors/{fit['id']}/approve", headers=sup,
                      json={"note": "两因子与反向条目已核校"}).status_code == 200

        for group in ("C3", "C4"):
            for _ in range(12):
                assert sheet(group, k, k + 2).status_code == 201, sheet(group, k, k + 2).text
                k += 1
        hold = c.post("/factors/holdout", headers=tech, json={"wave_id": wave["id"]}).json()
        with Session() as db:
            report_control.do_pending(db)
        result = c.get(f"/factors/{hold['id']}", headers=sup).json()
        assert result["state"] == "ready", result
        findings = result["findings"]
        print(f"fit={fit['code']} holdout={hold['code']} count={findings['count']} "
              f"mean_ll={findings['mean_log_likelihood']}")
        assert findings["count"] == 25
        visible = c.get("/factors", headers=viewer).json()
        assert [row["kind"] for row in visible] == ["fit"]  # 未核校盲测对查阅岗不可见
        c.post(f"/factors/{hold['id']}/approve", headers=sup, json={"note": "盲测结果可接受"})
        assert len(c.get("/factors", headers=viewer).json()) == 2
    print("SMOKE OK")


if __name__ == "__main__":
    main()
