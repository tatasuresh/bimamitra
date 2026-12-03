"""
First notice of loss: the claim draft, what is missing, and the confirm-before-write gate.
No LLM here. The voice agent can only change a claim through these functions.
"""
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta

from app import db, rules

FACTS = {"loss_date": "Accident date", "loss_time": "Accident time", "location": "Accident place",
         "description": "What happened", "damaged_areas": "Damaged parts", "licence_status": "Driver licence",
         "vehicle_use": "Purpose of the trip"}
PHOTOS = {"front": "Front photo", "damage": "Close damage photo", "plate": "Number plate photo"}
NEW_STATE = {"safety_checked": False, "injured": None, "policy_number": None, "user_turn": 0, "last_user_text": "",
             "readback_hash": None, "readback_turn": None, "spoken_turn": None, "button_turn": None, "failed_lookups": 0}
YES = re.compile(r"\b(haa?n|haanji|yes|sahi|theek|thik|correct|bilkul|pakka)\b|हाँ|हां|सही|ठीक|बिल्कुल|पक्का", re.I)
NO = re.compile(r"\b(nahi|nahin|nai|no|not|galat|wrong|ruko|badal\w*|lekin|but)\b|नहीं|नही|गलत|ग़लत|रुक|बदल|लेकिन", re.I)


# ---- storage -------------------------------------------------------------
def start(call_id: str | None = None) -> str:
    call_id = call_id or uuid.uuid4().hex
    with db.connect() as c:
        c.execute("INSERT OR IGNORE INTO calls VALUES (?,?,?,?,?,?)",
                  (call_id, "{}", json.dumps(NEW_STATE), None, db.now(), db.now()))
    return call_id


def load(call_id: str) -> dict | None:
    with db.connect() as c:
        r = c.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
    return None if r is None else {**dict(r), "draft": json.loads(r["draft_json"]),
                                   "state": {**NEW_STATE, **json.loads(r["state_json"])}}


def _save(call: dict) -> None:
    with db.connect() as c:
        c.execute("UPDATE calls SET draft_json=?, state_json=?, claim_id=?, updated_at=? WHERE call_id=?",
                  (json.dumps(call["draft"]), json.dumps(call["state"]), call["claim_id"], db.now(), call["call_id"]))


def event(call_id: str, kind: str, payload: dict) -> None:
    with db.connect() as c:
        c.execute("INSERT INTO events (call_id, ts, kind, payload) VALUES (?,?,?,?)",
                  (call_id, datetime.now().isoformat(timespec="milliseconds"), kind, json.dumps(mask(payload), default=str)))


def events(call_id: str) -> list[dict]:
    with db.connect() as c:
        rows = c.execute("SELECT * FROM events WHERE call_id=? ORDER BY id", (call_id,)).fetchall()
    return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]


def mask(v):
    if isinstance(v, dict):
        return {k: ("****" if k in ("phone", "phone_last4") else mask(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [mask(x) for x in v]
    return re.sub(r"\b(?:\+?91[\s-]?)?\d{5}[\s-]?\d{5}\b", "**********", v) if isinstance(v, str) else v


def photos(call_id: str) -> dict:
    """Latest result per photo kind."""
    with db.connect() as c:
        rows = c.execute("SELECT * FROM evidence WHERE call_id=? ORDER BY id", (call_id,)).fetchall()
    return {r["kind"]: {**dict(r), "result": json.loads(r["result_json"])} for r in rows}


# ---- conversation ----------------------------------------------------------
def user_turn(call_id: str, text: str, new: bool = True) -> None:
    """new=False extends the utterance already being heard, so late transcript pieces are not a new answer."""
    call = load(call_id)
    call["state"]["user_turn"] += int(new)
    call["state"]["last_user_text"] = text.strip()
    _save(call)


def agent_turn_done(call_id: str) -> None:
    """The agent finished speaking. If a read-back was pending, the customer has now heard it."""
    call = load(call_id)
    if call["state"]["readback_hash"] and call["state"]["spoken_turn"] is None:
        call["state"]["spoken_turn"] = call["state"]["user_turn"]
        _save(call)


def confirm_button(call_id: str) -> None:
    call = load(call_id)
    call["state"]["user_turn"] += 1
    call["state"]["button_turn"] = call["state"]["user_turn"]
    call["state"]["last_user_text"] = "(haan button)"
    _save(call)


def record_safety(call_id: str, injured: bool) -> dict:
    call = load(call_id)
    call["state"].update(safety_checked=True, injured=bool(injured))
    _save(call)
    if injured:
        return {**handoff(call_id, "Injury reported", "URGENT"),
                "say": "Tell the customer to call 112 or 108 now. A person has been alerted in the console."}
    return {"ok": True}


def lookup_policy(call_id: str, vehicle_reg: str, phone_last4: str) -> dict:
    call = load(call_id)
    if call["state"]["failed_lookups"] >= 5:
        return {"matched": False, "locked": True, "say": "Too many tries. Offer a human."}
    digits = re.sub(r"\D", "", phone_last4)
    with db.connect() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM policies")]
    for r in rows:
        if len(digits) == 4 and rules.normalise_reg(r["vehicle_reg"]) == rules.normalise_reg(vehicle_reg) \
                and re.sub(r"\D", "", r["phone"]).endswith(digits):
            if call["state"]["policy_number"] != r["policy_number"]:
                call["state"]["readback_hash"] = None
            call["state"].update(policy_number=r["policy_number"], failed_lookups=0)
            _save(call)
            return {"matched": True, "first_name": r["holder_name"].split()[0], "vehicle": r["make_model"],
                    "policy_type": r["policy_type"], "valid_till": r["end_date"],
                    "active_today": r["start_date"] <= date.today().isoformat() <= r["end_date"],
                    "next": "Continue taking the claim, even if the policy is not active. A person checks that later."}
    call["state"]["failed_lookups"] += 1
    _save(call)
    return {"matched": False, "say": "Ask again for vehicle number and last 4 phone digits. Offer a human after 2 tries."}


def save_draft(call_id: str, fields: dict) -> dict:
    call, errors = load(call_id), []
    if call["claim_id"]:
        return {"saved": False, "errors": ["Claim is already registered. Use handoff for changes."]}
    for k, v in fields.items():
        if k not in FACTS or v in (None, "", []):
            continue
        if k == "loss_date":
            try:
                if date.fromisoformat(v) > date.today():
                    errors.append("loss_date is in the future")
                    continue
            except ValueError:
                errors.append("loss_date must be YYYY-MM-DD")
                continue
        if k == "loss_time" and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            errors.append("loss_time must be 24h HH:MM")
            continue
        if k == "licence_status" and v not in ("valid", "expired", "none", "unknown"):
            errors.append("licence_status must be valid, expired, none or unknown")
            continue
        call["draft"][k] = v
    _save(call)
    return {"saved": not errors, "errors": errors, **readiness(call_id)}


def readiness(call_id: str) -> dict:
    call, shots = load(call_id), photos(call_id)
    s, d = call["state"], call["draft"]
    checks = [("Safety check", s["safety_checked"]), ("Policy verified", bool(s["policy_number"]))]
    checks += [(label, bool(d.get(k))) for k, label in FACTS.items()]
    checks += [(label, bool(shots.get(k, {}).get("usable"))) for k, label in PHOTOS.items()]
    missing = [label for label, ok in checks if not ok]
    core = [m for m in missing if m not in PHOTOS.values()]
    return {"percent": round(100 * (len(checks) - len(missing)) / len(checks)), "missing": missing,
            "can_register": not core}


def _hash(call: dict) -> str:
    ev = {k: p["id"] for k, p in photos(call["call_id"]).items()}
    return hashlib.sha256(json.dumps([call["draft"], call["state"]["policy_number"], ev], sort_keys=True).encode()).hexdigest()


def read_back(call_id: str) -> dict:
    call, r = load(call_id), readiness(call_id)
    if not r["can_register"]:
        need = [k for k in FACTS if not call["draft"].get(k)]
        return {"ready": False, **r, "next": f"Call save_draft with {need} from what the customer already said. Ask only if truly unknown."}
    call["state"].update(readback_hash=_hash(call), readback_turn=call["state"]["user_turn"], spoken_turn=None, button_turn=None)
    _save(call)
    return {"ready": True, "read_this_aloud": call["draft"], **r, "then_ask": "Kya yeh sab sahi hai? Haan ya nahi boliye."}


def register_claim(call_id: str) -> dict:
    """The gate: same draft that was read back, a LATER customer turn, and that turn must be a clear yes."""
    call = load(call_id)
    s, d = call["state"], call["draft"]
    if call["claim_id"]:
        return {"registered": True, "claim_id": call["claim_id"], "note": "already registered"}
    if not readiness(call_id)["can_register"]:
        return {"registered": False, "reason": "facts_missing", **readiness(call_id)}
    if s["readback_hash"] is None or s["readback_hash"] != _hash(call):
        return {"registered": False, "reason": "read_back_needed", "say": "Read the current details back first."}
    by_button = s["button_turn"] is not None and s["button_turn"] == s["user_turn"] and s["button_turn"] > s["readback_turn"]
    text = s["last_user_text"]
    by_voice = s["spoken_turn"] is not None and s["user_turn"] > s["spoken_turn"] and bool(YES.search(text)) and not NO.search(text)
    if s["spoken_turn"] is None and not by_button:
        return {"registered": False, "reason": "read_back_not_heard",
                "say": "The customer did not hear it all. Say the WHOLE read-back again in one turn, then ask haan ya nahi.", "facts": d}
    if not (by_button or by_voice):
        return {"registered": False, "reason": "no_clear_yes", "say": "Ask: haan ya nahi? Wait for the answer."}

    policy = db.get_policy(s["policy_number"])
    licence_till = {"valid": "9999-12-31", "unknown": "9999-12-31"}.get(d["licence_status"], "1900-01-01")
    form = {**d, "policy_number": s["policy_number"], "vehicle_reg": policy["vehicle_reg"],
            "licence_valid_till": licence_till, "intimation_date": date.today().isoformat(), "garage_estimate": 0,
            "fir_filed": False, "witness_available": False}
    issues = rules.check_policy(policy, form)
    for i in issues:
        if i["code"] == "LICENCE_EXPIRED":
            i["detail"] = f"Customer said the driver licence is: {d['licence_status']}"
    # Witness and FIR are not asked on the call, so the night rule is neutralised rather than held against the customer.
    fraud = rules.fraud_score(policy, {**form, "witness_available": True},
                              {"cause_consistent_with_claim": True, "items": []}, None,
                              db.count_prior_claims(s["policy_number"], d["loss_date"]), None, [])
    route = rules.decide_route(issues, None, None, fraud)
    # A phone report has no survey yet, so it is never auto-approved.
    siu = route["route"] == "SIU_INVESTIGATION"
    reasons = [r for r in route["reasons"] if "auto-approve" not in r] + ["Reported by voice and photo; a person must assess"]
    if d["licence_status"] == "unknown":
        reasons.append("Driver licence to be verified")
    claim_id = "BM-" + uuid.uuid4().hex[:6].upper()
    key = f"{s['policy_number']}|{d['loss_date']}"
    try:
        db.save_claim_new(claim_id, dedupe_key=key, policy_number=s["policy_number"], thread_id=call_id,
                          status="PENDING_SIU" if siu else "PENDING_ADJUSTER",
                          route="SIU_INVESTIGATION" if siu else "ADJUSTER_REVIEW", recommendation="REVIEW",
                          fraud_score=fraud["score"],
                          details_json=json.dumps({"draft": d, "policy_issues": issues, "fraud": fraud, "reasons": reasons}))
    except sqlite3.IntegrityError:
        with db.connect() as c:
            old = c.execute("SELECT claim_id FROM claims WHERE dedupe_key=?", (key,)).fetchone()["claim_id"]
        return {"registered": False, "reason": "duplicate", "existing_claim_id": old,
                "say": "A claim for this policy and date exists. Give its reference and offer a human if this is a different accident."}
    call["claim_id"] = claim_id
    _save(call)
    db.add_audit(claim_id, "registered", "customer", {"confirmed_by": "button" if by_button else "voice", "words": text})
    return {"registered": True, "claim_id": claim_id, "needs_human_check": [i["code"] for i in issues]}


def book_survey(call_id: str) -> dict:
    call = load(call_id)
    if not call["claim_id"]:
        return {"booked": False, "reason": "register the claim first"}
    with db.connect() as c:
        slot = f"{(date.today() + timedelta(days=1)).isoformat()} 11:00"
        c.execute("INSERT OR IGNORE INTO appointments VALUES (?,?,?,?)", (call["claim_id"], slot, "Demo surveyor", db.now()))
        row = c.execute("SELECT * FROM appointments WHERE claim_id=?", (call["claim_id"],)).fetchone()
    db.add_audit(call["claim_id"], "survey_booked", "agent", {"slot": row["slot"]})
    return {"booked": True, "slot": row["slot"]}


def _own_claim(call: dict, claim_id: str) -> dict | None:
    claim = db.get_claim(claim_id.strip().upper())
    ok = claim and call["state"]["policy_number"] and claim["policy_number"] == call["state"]["policy_number"]
    return claim if ok else None


def get_status(call_id: str) -> dict:
    call = load(call_id)
    if not call["state"]["policy_number"]:
        return {"error": "verify the policy first"}
    with db.connect() as c:
        rows = c.execute("SELECT claim_id, status, created_at FROM claims WHERE policy_number=? ORDER BY created_at DESC LIMIT 3",
                         (call["state"]["policy_number"],)).fetchall()
    return {"claims": [dict(r) for r in rows]}


def explain_decision(call_id: str, claim_id: str) -> dict:
    claim = _own_claim(load(call_id), claim_id)
    if not claim:
        return {"error": "no such claim on the verified policy"}
    if not claim["final_decision"]:
        return {"decided": False, "status": claim["status"], "say": "A person is still checking. Do not guess the outcome."}
    d = claim["details"].get("decision", {})
    return {"decided": True, "decision": claim["final_decision"], "amount_inr": claim["final_amount"],
            "reason": d.get("reason"), "clause": d.get("clause"), "clause_text": d.get("clause_text")}


def request_review(call_id: str, claim_id: str, reason: str) -> dict:
    claim = _own_claim(load(call_id), claim_id)
    if not claim or not claim["final_decision"]:
        return {"created": False, "reason": "only a decided claim on the verified policy can be reviewed"}
    with db.connect() as c:
        if c.execute("SELECT 1 FROM reviews WHERE claim_id=? AND status='OPEN'", (claim["claim_id"],)).fetchone():
            return {"created": True, "note": "a review is already open"}
        c.execute("INSERT INTO reviews (claim_id, reason, created_at) VALUES (?,?,?)", (claim["claim_id"], reason, db.now()))
    db.add_audit(claim["claim_id"], "review_requested", "customer", {"reason": reason})
    return {"created": True}


def handoff(call_id: str, reason: str, priority: str = "NORMAL") -> dict:
    call = load(call_id)
    with db.connect() as c:
        if not c.execute("SELECT 1 FROM handoffs WHERE call_id=? AND reason=? AND status='OPEN'", (call_id, reason)).fetchone():
            c.execute("INSERT INTO handoffs (call_id, reason, priority, summary, created_at) VALUES (?,?,?,?,?)",
                      (call_id, reason, "URGENT" if priority == "URGENT" else "NORMAL",
                       json.dumps({"draft": call["draft"], "missing": readiness(call_id)["missing"]}), db.now()))
    return {"handed_off": True, "say_once": "Maine insaan ko bata diya hai.", "never_say": "when they will call or help", "next": "Keep helping with the claim."}


def decide(claim_id: str, decision: str, reviewer: str, reason: str, clause: str = "", amount: float = 0) -> dict:
    """Human only (console). A rejection needs a reason and a clause that exists."""
    from app import policy_rag
    claim = db.get_claim(claim_id)
    if not claim or claim["status"] not in ("PENDING_ADJUSTER", "PENDING_SIU"):
        raise ValueError("Claim is not waiting for a decision")
    if decision not in ("APPROVE", "REJECT") or not reviewer.strip() or not reason.strip():
        raise ValueError("Decision, reviewer name and reason are required")
    known = {c["id"]: c["text"] for c in policy_rag.load_clauses()}
    if (clause and clause not in known) or (decision == "REJECT" and not clause):
        raise ValueError("A valid policy clause is required")
    policy = db.get_policy(claim["policy_number"])
    if decision == "APPROVE" and not 0 < amount <= policy["idv"]:
        raise ValueError(f"Amount must be above 0 and not above the IDV of Rs {policy['idv']:,.0f}")
    details = {**claim["details"], "decision": {"reason": reason, "clause": clause, "clause_text": known.get(clause)}}
    db.save_claim(claim_id, status="APPROVED" if decision == "APPROVE" else "REJECTED", final_decision=decision,
                  final_amount=amount if decision == "APPROVE" else 0, reviewer=reviewer, details_json=json.dumps(details))
    db.add_audit(claim_id, "human_decision", reviewer, {"decision": decision, "reason": reason, "clause": clause})
    return db.get_claim(claim_id)
