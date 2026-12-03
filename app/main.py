"""Web server: PWA, live voice WebSocket, photo upload and the adjuster console."""
import asyncio
import os
import re
import secrets
import time
from collections import deque
from statistics import quantiles

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import config, db, evidence, fnol, policy_rag, voice

STATIC = config.ROOT_DIR / "static"
CONSOLE_KEY = os.getenv("CONSOLE_KEY", "")
if not CONSOLE_KEY:
    if os.getenv("K_SERVICE"):
        raise RuntimeError("Set CONSOLE_KEY before running on Cloud Run")
    CONSOLE_KEY = secrets.token_urlsafe(12)
    print(f"Console key for this run: {CONSOLE_KEY}")
app = FastAPI(title=config.APP_NAME, docs_url=None, redoc_url=None, openapi_url=None)
db.init_db()
if config.PROJECT:   # build the clause index before the first caller needs it
    policy_rag._pool.submit(policy_rag.get_index)
_starts: deque = deque()


def call_or_404(call_id: str) -> dict:
    call = fnol.load(call_id) if re.fullmatch(r"[0-9a-f]{32}", call_id) else None
    if not call:
        raise HTTPException(404, "Unknown call")
    return call


def staff(x_console_key: str = Header("")) -> None:
    if not secrets.compare_digest(x_console_key.encode(), CONSOLE_KEY.encode()):
        raise HTTPException(401, "Wrong console key")


@app.get("/health")
def health():
    return {"ok": True, "voice_configured": bool(config.PROJECT), "live_model": config.LIVE_MODEL}


@app.post("/api/calls")
def new_call():
    now = time.time()
    while _starts and now - _starts[0] > 60:
        _starts.popleft()
    if len(_starts) >= 30:
        raise HTTPException(429, "Busy, try again")
    _starts.append(now)
    return {"call_id": fnol.start()}


@app.get("/api/calls/{call_id}")
def get_call(call_id: str):
    call = call_or_404(call_id)
    return {"draft": call["draft"], "claim_id": call["claim_id"], "readiness": fnol.readiness(call_id),
            "photos": {k: v["result"] for k, v in fnol.photos(call_id).items()}}


@app.post("/api/calls/{call_id}/photos")
async def photo(call_id: str, kind: str = Form(...), file: UploadFile = File(...)):
    call_or_404(call_id)
    if kind not in fnol.PHOTOS:
        raise HTTPException(400, "Unknown photo type")
    if len([e for e in fnol.events(call_id) if e["kind"] == "photo"]) >= 20:
        raise HTTPException(429, "Too many photos")
    data = await file.read(evidence.MAX_BYTES + 1)
    if len(data) > evidence.MAX_BYTES:
        raise HTTPException(413, "Photo too large")
    try:
        result = await asyncio.to_thread(evidence.check, call_id, kind, data)
    except Exception:
        raise HTTPException(400, "Not a readable photo")
    fnol.event(call_id, "photo", {"kind": kind, **result})
    ready = fnol.readiness(call_id)
    voice.push_text(call_id, f"PHOTO_RESULT view={kind} usable={result['usable']} problem={result['problem']} "
                             f"coach={result['coach_hinglish']} still_missing={ready['missing']}")
    return {**result, "readiness": ready}


@app.websocket("/ws/{call_id}")
async def ws(websocket: WebSocket, call_id: str):
    origin, host = websocket.headers.get("origin", ""), websocket.headers.get("host", "")
    if not re.fullmatch(r"[0-9a-f]{32}", call_id) or not fnol.load(call_id) or (origin and origin.split("://")[-1] != host):
        return await websocket.close(code=4404)
    await voice.live(websocket, call_id)


# ---- adjuster console --------------------------------------------------------
class Decision(BaseModel):
    decision: str
    reviewer: str
    reason: str
    clause: str = ""
    amount: float = 0


def latency(evs: list[dict]) -> dict:
    ms = sorted(e["payload"]["ms"] for e in evs if e["kind"] == "latency")
    if not ms:
        return {"n": 0}
    q = quantiles(ms, n=20, method="inclusive") if len(ms) > 1 else [ms[0]] * 19
    return {"n": len(ms), "last": next(e["payload"]["ms"] for e in reversed(evs) if e["kind"] == "latency"),
            "p50": round(q[9]), "p95": round(q[18])}


@app.get("/api/console", dependencies=[Depends(staff)])
def console_list():
    with db.connect() as c:
        calls = [dict(r) for r in c.execute("SELECT call_id, claim_id, updated_at FROM calls ORDER BY updated_at DESC LIMIT 30")]
        hand = [dict(r) for r in c.execute("SELECT * FROM handoffs WHERE status='OPEN' ORDER BY priority DESC, id DESC")]
        rev = [dict(r) for r in c.execute("SELECT * FROM reviews WHERE status='OPEN' ORDER BY id DESC")]
        why = [dict(r) for r in c.execute("SELECT json_extract(result_json,'$.problem') problem, COUNT(*) n FROM evidence "
                                          "WHERE usable=0 GROUP BY 1 ORDER BY 2 DESC")]
    for x in calls:
        x["live"] = x["call_id"] in voice.QUEUES
        x["status"] = (db.get_claim(x["claim_id"]) or {}).get("status") if x["claim_id"] else None
    return {"calls": calls, "handoffs": hand, "reviews": rev, "photo_problems": why}


@app.get("/api/console/{call_id}", dependencies=[Depends(staff)])
def console_call(call_id: str):
    call, evs = call_or_404(call_id), fnol.events(call_id)
    claim = db.get_claim(call["claim_id"]) if call["claim_id"] else None
    return {"draft": call["draft"], "readiness": fnol.readiness(call_id), "events": evs, "latency": latency(evs), "claim": claim,
            "photos": {k: {"id": v["id"], **v["result"]} for k, v in fnol.photos(call_id).items()},
            "audit": db.get_audit(call["claim_id"]) if claim else [], "clauses": [c["id"] for c in policy_rag.load_clauses()]}


@app.get("/api/console/photo/{photo_id}", dependencies=[Depends(staff)])
def console_photo(photo_id: int):
    with db.connect() as c:
        r = c.execute("SELECT path FROM evidence WHERE id=?", (photo_id,)).fetchone()
    if not r:
        raise HTTPException(404)
    return FileResponse(r["path"], media_type="image/jpeg")


@app.post("/api/console/claims/{claim_id}/decide", dependencies=[Depends(staff)])
def console_decide(claim_id: str, d: Decision):
    try:
        return fnol.decide(claim_id, d.decision, d.reviewer, d.reason, d.clause, d.amount)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/console/handoffs/{hid}/close", dependencies=[Depends(staff)])
def close_handoff(hid: int):
    with db.connect() as c:
        c.execute("UPDATE handoffs SET status='DONE' WHERE id=?", (hid,))
    return {"ok": True}


@app.get("/console")
def console_page():
    return FileResponse(STATIC / "console.html")


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
