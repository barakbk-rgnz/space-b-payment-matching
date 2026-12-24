import pytest
from conftest import ME, THEM
from fastapi.testclient import TestClient

from cashapp import db, engine
from cashapp.api import app

DANA, OLI = {"Authorization": "Bearer dana-key"}, {"Authorization": "Bearer oli-key"}


@pytest.fixture
def http(con, monkeypatch):
    monkeypatch.setenv("API_KEYS", "dana-key:Dana Weiss,oli-key:Oli Stern")
    monkeypatch.delenv("SAP_URL", raising=False)
    with TestClient(app) as c:
        yield c


def test_every_data_endpoint_needs_a_key(http):
    paths = http.get("/openapi.json").json()["paths"]
    for path, methods in paths.items():
        if path.startswith("/api"):
            for m in methods:
                r = http.request(m, path.replace("{flag}", "red").replace("{line_id}", "x").replace("{customer}", "x"))
                assert r.status_code == 401, (m, path)


def test_api_docs_offer_a_place_for_the_key(http):
    spec = http.get("/openapi.json").json()
    assert spec["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    assert all(op.get("security") for path, ops in spec["paths"].items() if path.startswith("/api") for op in ops.values())


def test_strangers_never_reach_the_database(http, monkeypatch):
    monkeypatch.setattr(db, "connect", lambda *a: pytest.fail("opened a connection"))
    assert http.get("/api/summary").status_code == 401


def test_from_red_to_green_and_back(http, small):
    i = small.invoice(ME, "90000001", 100_00)
    line = small.pay(100_00, "", "UNKNOWN GMBH", "XX1").id
    engine.run(small.con)
    assert http.get("/api/summary", headers=DANA).json()["flags"]["red"]["count"] == 1
    p = http.get(f"/api/payments/{line}", headers=DANA).json()
    row = p["proposals"][0]["rows"][0]
    # A wrong owner sent by the client is ignored: the ledger knows whose invoice it is.
    body = {"rows": [{"item": row["item"], "customer": THEM, "cash": row["cash"]}]}
    assert http.post(f"/api/payments/{line}/confirm", json=body, headers=DANA).json()["learned_payer_for"] == [ME]
    assert http.post(f"/api/payments/{line}/confirm", json=body, headers=OLI).status_code == 409
    p = http.get(f"/api/payments/{line}", headers=DANA).json()
    assert p["flag"] == "green" and p["matched_by"] == "PERSON" and p["history"][-1]["actor"] == "Dana Weiss" and row["item"] == i
    assert http.post(f"/api/payments/{line}/reverse", json={"reason": "mistake"}, headers=OLI).json() == {"flag": "red"}


def test_tile_speaks_the_launchpad_format(http):
    d = http.get("/api/tile/red", headers=DANA).json()["d"]
    assert {"number", "numberUnit", "numberState", "info", "infoState", "title", "icon"} <= set(d)


def test_statement_upload_matches_and_is_idempotent(http, con, data):
    db.load_masters(con, data)
    raw = db.statement_files(data)[0].read_bytes()
    first = http.post("/api/statements", content=raw, headers=DANA).json()
    assert first["result"]["AUTO_MATCHED"] > 0
    assert http.post("/api/statements", content=raw, headers=DANA).json()["duplicate"]
    assert http.post("/api/statements", content=b"junk", headers=DANA).status_code == 409
    assert all(r["unexplained"] == 0 for r in http.get("/api/control-totals", headers=DANA).json())


@pytest.mark.parametrize("path", ["/api/payments/' OR 1=1 --", "/api/payments?month=2026-13", "/api/payments?flag=blue"])
def test_nonsense_is_refused(http, path):
    assert http.get(path, headers=DANA).status_code in (404, 422)


def test_example_settings_work_when_a_shell_reads_them():
    """`make demo` sources this file. An unquoted space once stopped the server from starting."""
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run(["sh", "-ec", "set -a; . ./.env.example; printf %s \"$API_KEYS\""], cwd=root, capture_output=True, text=True)
    assert (r.returncode, r.stdout, r.stderr) == (0, "demo:Dana Weiss", "")
