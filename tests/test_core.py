import io, json
from datetime import date, timedelta
import pytest
from PIL import Image, ImageDraw
from app import config, db, evidence, fnol, llm, policy_rag, rules


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path); monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    db.init_db()
    with db.connect() as c:
        for n, reg, ph, ty, end in [("P1", "UP-32-XX-1001", "90000 04321", "COMPREHENSIVE", "2099-01-01"), ("P2", "UP-32-XX-1002", "90000 05678", "COMPREHENSIVE", "2021-01-01")]:
            c.execute("INSERT INTO policies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (n, "Ramesh Kumar", ph, reg, "Hero", 97, "2020-01-01", ty, "2020-01-01", end, 60000, 0, "TWO_WHEELER"))


FACTS = dict(loss_date=date.today().isoformat(), loss_time="18:00", location="Malihabad", description="takkar", damaged_areas=["headlamp"], licence_status="valid", vehicle_use="personal")


def ready(reg="up32xx1001", last4="4321"):
    i = fnol.start(); fnol.record_safety(i, False); assert fnol.lookup_policy(i, reg, last4)["matched"]
    assert fnol.save_draft(i, FACTS)["saved"]; return i


def n_claims():
    with db.connect() as c: return c.execute("select count(*) from claims").fetchone()[0]


def test_no_write_without_readback():
    i = ready(); fnol.user_turn(i, "haan"); assert fnol.register_claim(i)["reason"] == "read_back_needed"; assert n_claims() == 0


def test_yes_before_readback_does_not_count():
    i = ready(); fnol.user_turn(i, "haan"); fnol.read_back(i); assert fnol.register_claim(i)["reason"] == "read_back_not_heard"


@pytest.mark.parametrize("words", ["nahi", "haan lekin time galat hai", "नहीं", "hmm", "theek nahi hai", "pata nahi"])
def test_unclear_or_no(words):
    i = ready(); fnol.read_back(i); fnol.agent_turn_done(i); fnol.user_turn(i, words); assert not fnol.register_claim(i)["registered"]; assert n_claims() == 0


@pytest.mark.parametrize("words", ["haan", "haan ji sahi hai", "हाँ", "ठीक है", "yes"])
def test_clear_yes(words):
    i = ready(); fnol.read_back(i); fnol.agent_turn_done(i); fnol.user_turn(i, words); assert fnol.register_claim(i)["registered"]


def test_edit_invalidates():
    i = ready(); fnol.read_back(i); fnol.save_draft(i, {"location": "Kakori"}); fnol.user_turn(i, "haan")
    assert fnol.register_claim(i)["reason"] == "read_back_needed"


def test_button_and_idempotent():
    i = ready(); fnol.read_back(i); fnol.confirm_button(i); a = fnol.register_claim(i); b = fnol.register_claim(i)
    assert a["claim_id"] == b["claim_id"] and n_claims() == 1


def test_duplicate_loss():
    for k in range(2):
        i = ready(); fnol.read_back(i); fnol.agent_turn_done(i); fnol.user_turn(i, "haan"); r = fnol.register_claim(i)
    assert r["reason"] == "duplicate" and n_claims() == 1


def test_lapsed_goes_to_human_never_rejected():
    i = ready("UP32XX1002", "5678"); fnol.read_back(i); fnol.agent_turn_done(i); fnol.user_turn(i, "haan"); r = fnol.register_claim(i); c = db.get_claim(r["claim_id"])
    assert c["status"] == "PENDING_ADJUSTER" and c["final_decision"] is None and "POLICY_NOT_ACTIVE" in r["needs_human_check"]


def test_identity_lockout_and_privacy():
    i = fnol.start()
    for _ in range(5): assert not fnol.lookup_policy(i, "UP32XX1001", "0000")["matched"]
    assert fnol.lookup_policy(i, "UP32XX1001", "4321").get("locked")
    assert not fnol.lookup_policy(fnol.start(), "UP32XX1001", "1")["matched"]
    assert "90000" not in json.dumps(fnol.mask({"a": "call 90000 04321", "phone_last4": "4321"}))


def test_other_customers_claim_hidden():
    i = ready(); fnol.read_back(i); fnol.agent_turn_done(i); fnol.user_turn(i, "haan"); cid = fnol.register_claim(i)["claim_id"]
    j = ready("UP32XX1002", "5678"); assert "error" in fnol.explain_decision(j, cid)


def test_injury_hands_off():
    i = fnol.start(); assert fnol.record_safety(i, True)["handed_off"]
    with db.connect() as c: assert c.execute("select priority from handoffs").fetchone()[0] == "URGENT"


def test_bad_values():
    i = fnol.start(); r = fnol.save_draft(i, {"loss_date": (date.today() + timedelta(1)).isoformat(), "loss_time": "6 pm"}); assert len(r["errors"]) == 2


def test_human_decision_rules_then_explain_and_review():
    i = ready(); fnol.read_back(i); fnol.agent_turn_done(i); fnol.user_turn(i, "haan"); cid = fnol.register_claim(i)["claim_id"]
    for a in [("REJECT", "Asha", "x", ""), ("REJECT", "Asha", "x", "FAKE-1"), ("APPROVE", "", "x", "OD-1"), ("APPROVE", "Asha", "x", "OD-1", 9e9)]:
        with pytest.raises(ValueError): fnol.decide(cid, *a)
    assert not fnol.request_review(i, cid, "x")["created"]
    fnol.decide(cid, "APPROVE", "Asha", "plastic depreciation", "DEP-1", 4000)
    e = fnol.explain_decision(i, cid); assert e["clause"] == "DEP-1" and "50%" in e["clause_text"]
    assert fnol.request_review(i, cid, "kam hai")["created"]


def img(kind):
    im = Image.new("RGB", (640, 640), {"dark": "black"}.get(kind, "grey"))
    if kind == "ok":
        d = ImageDraw.Draw(im); [d.rectangle((x, y, x + 8, y + 8), fill="white") for x in range(0, 640, 20) for y in range(0, 640, 20)]
    b = io.BytesIO(); im.save(b, "JPEG"); return b.getvalue()


def test_photo_local_checks_and_no_fake_success(monkeypatch):
    def boom(*a, **k): raise RuntimeError
    monkeypatch.setattr(llm, "parse", boom); i = fnol.start()
    assert evidence.check(i, "plate", img("dark"))["problem"] == "dark"; assert evidence.check(i, "plate", img("flat"))["problem"] == "blurry"
    r = evidence.check(i, "plate", img("ok")); assert r["problem"] == "unchecked" and not r["usable"]
    with pytest.raises(Exception): evidence.check(i, "plate", b"not an image")


def test_search_fallback_says_so(monkeypatch):
    def boom(*a, **k): raise RuntimeError
    monkeypatch.setattr(policy_rag, "retrieve", boom); monkeypatch.setattr(policy_rag, "_retry_after", 0); r = policy_rag.search("plastic depreciation parts"); assert r["mode"] == "keyword" and r["clauses"][0]["id"] == "DEP-1"


def test_two_wheeler_deductible():
    p = {"registration_date": "2025-01-01", "zero_dep": 0, "engine_cc": 97, "idv": 60000, "vehicle_class": "TWO_WHEELER"}
    assert rules.assess_amount([{"category": "labour", "amount": 1000}], p, "2026-01-01")["payable"] == 900


def test_yes_before_hearing_readback_does_not_count():
    i = ready(); fnol.read_back(i); fnol.user_turn(i, "haan"); assert fnol.register_claim(i)["reason"] == "read_back_not_heard"


def test_late_transcript_is_not_a_new_answer():
    i = ready(); fnol.user_turn(i, "haan"); fnol.read_back(i); fnol.agent_turn_done(i); fnol.user_turn(i, "haan ji", new=False)
    assert fnol.register_claim(i)["reason"] == "no_clear_yes"


def test_slow_search_never_becomes_dead_air(monkeypatch):
    import time
    monkeypatch.setattr(policy_rag, "SEARCH_SECONDS", .1); monkeypatch.setattr(policy_rag, "_retry_after", 0)
    monkeypatch.setattr(policy_rag, "retrieve", lambda *a: time.sleep(1)); t = time.time()
    assert policy_rag.search("drunk driving liquor")["clauses"][0]["id"] == "EXC-4" and time.time() - t < .6


READ = "gaadi UP32 kal shaam chhe baje Malihabad road par takkar headlamp toota licence valid sahi hai"


def gate():
    from app import voice
    i = ready(); fnol.read_back(i); g = voice.SpeechGate(i); g.read_back(); return i, g


def yes(i): fnol.user_turn(i, "haan sahi hai"); return fnol.register_claim(i)["registered"]


def test_gate_full_readback_counts():
    i, g = gate(); g.said(READ); g.turn_complete(); g.played(); assert yes(i)


def test_gate_cut_readback_does_not_count():
    """Found on the first live call: turn_complete also arrives after an interruption."""
    i, g = gate(); g.said(READ); g.interrupted(); g.turn_complete(); g.played(); assert not yes(i)


def test_gate_yes_during_playback_does_not_count():
    i, g = gate(); g.said(READ); g.turn_complete(); g.user_spoke(); ok = yes(i); g.played(); assert not ok and n_claims() == 0


def test_gate_tiny_reply_is_not_a_readback():
    i, g = gate(); g.said("Theek hai"); g.turn_complete(); g.played(); assert not yes(i)


def test_gate_repeat_after_cut_counts():
    i, g = gate(); g.said(READ); g.interrupted(); g.turn_complete(); g.said(READ); g.turn_complete(); g.played(); assert yes(i)


def test_noise_gate_silences_steady_noise_and_keeps_speech():
    import numpy as np
    from app.noise import NoiseGate
    rng = np.random.default_rng(0); g = NoiseGate()
    noise = lambda s: rng.normal(0, 800, int(16000 * s)).astype(np.int16).tobytes()
    g.feed(noise(3)); quiet = np.frombuffer(g.feed(noise(2)), np.int16); assert np.abs(quiet).max() == 0
    t = np.arange(16000) / 16000
    loud = (3500 * np.sin(2 * np.pi * 200 * t) + rng.normal(0, 800, 16000)).astype(np.int16).tobytes()
    assert (np.frombuffer(g.feed(loud), np.int16) != 0).sum() > .95 * 16000
    after = np.frombuffer(g.feed(noise(2)), np.int16); assert np.abs(after[16000:]).max() == 0
