"""Two weeks of statements with a known answer key."""
from cashapp import evaluate


def test_no_wrong_green_flag_and_every_cent_accounted_for(con, data):
    r = evaluate.replay(data, con=con)
    assert r["wrong"] == [] and r["stuck"] == 0
    assert r["total"]["auto"] / r["total"]["n"] > 0.55
    for c in r["control"]:
        assert c["unexplained"] == c["waiting"] == 0 and c["received"] == c["applied"] + c["not_customer"]


def test_matcher_never_reads_the_answer_key():
    from pathlib import Path
    src = Path(evaluate.__file__).parent
    users = {p.name for p in src.rglob("*.py") if "answer_key" in p.read_text(encoding="utf-8")}
    assert users == {"evaluate.py", "synth.py"}
