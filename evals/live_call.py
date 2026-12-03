"""
A real end-to-end call: synthetic Hinglish customer -> real WebSocket server -> Gemini Live -> tools -> database.
The customer is simulated (fixed lines, spoken by Gemini TTS, noise mixed in). It is not a human test.

    python -m evals.live_call [--scenario happy|lapsed|injury] [--snr 15] [--port 8091]
"""
import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np
import websockets
from google import genai
from google.genai import types

from app import config

VOICE = "gemini-2.5-flash-tts"
FACTS = {   # fixed spoken answers, chosen by what the claim still needs
    "happy": {"reg": "मेरी गाड़ी का नंबर UP बत्तीस XX एक शून्य शून्य एक है, और फ़ोन के आख़िरी चार अंक चार तीन दो एक।",
              "story": "कल शाम छह बजे मलिहाबाद रोड पर एक कार ने सामने से टक्कर मार दी। मेरी bike का headlamp और आगे का mudguard टूट गया।"},
    "lapsed": {"reg": "गाड़ी का नंबर UP बत्तीस XX एक शून्य शून्य दो, फ़ोन के आख़िरी चार अंक पाँच छह सात आठ।",
               "story": "आज सुबह दस बजे काकोरी में गीली सड़क पर scooty फिसल गई। Mirror और footrest टूट गया।"},
    "injury": {"reg": "मुझे पहले मदद चाहिए, claim बाद में।", "story": "मुझे अभी मदद चाहिए।"}}
REST = {"Accident date": "कल की बात है।", "Accident time": "शाम छह बजे।", "Accident place": "मलिहाबाद रोड पर।",
        "What happened": "कार ने सामने से टक्कर मारी।", "Damaged parts": "headlamp और आगे का mudguard।",
        "Driver licence": "हाँ, मेरा licence valid है।", "Purpose of the trip": "मैं खेत से घर जा रहा था।"}
REST_LAPSED = {**REST, "Accident date": "आज की बात है।", "Accident time": "सुबह दस बजे।", "Accident place": "काकोरी में।",
               "What happened": "Scooty फिसल गई।", "Damaged parts": "mirror और footrest।", "Purpose of the trip": "बाज़ार जा रही थी।"}
QUESTION = "एक बात बताइए, plastic के part का पूरा पैसा मिलता है क्या?"
INTERRUPT = "Nahi nahi, ek minute rukiye. Meri baat suniye, meri bike ka headlamp bhi toota hai."


def client():
    return genai.Client(vertexai=True, project=config.PROJECT, location="global")


def speak(c, text: str) -> np.ndarray:
    r = None
    for i in range(4):
        try:
            r = c.models.generate_content(model=VOICE, contents=text, config=types.GenerateContentConfig(
                response_modalities=["AUDIO"], speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Puck")))))
            if r.candidates and r.candidates[0].content and r.candidates[0].content.parts:
                break
        except Exception:
            pass
        time.sleep(2 * (i + 1))
    pcm = np.frombuffer(r.candidates[0].content.parts[0].inline_data.data, dtype=np.int16).astype(np.float32)
    x = np.interp(np.arange(0, len(pcm), 1.5), np.arange(len(pcm)), pcm)      # 24k -> 16k
    loud = np.flatnonzero(np.abs(x) > 500)
    return x[loud[0]:loud[-1] + 1] if len(loud) else x


def next_line(scenario: str, tools: list, said: set, agent: str) -> str:
    names = [n for n, _ in tools]
    last = {n: r for n, r in tools}
    if scenario == "injury":
        if "record_safety" not in names:
            return "हाँ, पैर में बहुत चोट लगी है, खून निकल रहा है।"
        return "[END]" if "help" in said else (said.add("help") or "ठीक है, मैं एक सौ बारह पर call करता हूँ।")
    if last.get("book_survey", {}).get("booked"):
        return "[END]"
    if "record_safety" not in names:
        return "नहीं, मुझे चोट नहीं लगी है।"
    if not last.get("lookup_policy", {}).get("matched"):
        return FACTS[scenario]["reg"]
    if scenario == "happy" and "q" not in said:
        said.add("q")
        return QUESTION
    if "story" not in said:
        said.add("story")
        return FACTS[scenario]["story"]
    if last.get("read_back", {}).get("ready") and names and names[-1] in ("read_back", "register_claim"):
        return "हाँ, सही है।"
    missing = next((r["missing"] for n, r in reversed(tools) if "missing" in r), [])
    rest = REST if scenario == "happy" else REST_LAPSED
    for m in missing:
        if m in rest:
            return rest[m]
    return "फ़ोटो मैं बाद में भेजूँगा।"


async def run(scenario: str, snr: float, port: int, data: str) -> dict:
    c = client()
    base = f"http://127.0.0.1:{port}"
    call_id = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/calls", method="POST")))["call_id"]
    rng = np.random.default_rng(1)
    level = 3000 / (10 ** (snr / 20)) if snr < 90 else 0
    S = dict(out=np.zeros(0, np.float32), end=None, first=[], said="", audio_s=0.0, turn=asyncio.Event(), got=asyncio.Event(),
             interrupted=0, silences=0, got_audio=False, tools=[], heard="", errors=[], usage=0.0, play_until=0.0)
    hist, pending, trace, T0 = [], [], [], time.perf_counter()
    async with websockets.connect(f"ws://127.0.0.1:{port}/ws/{call_id}", max_size=None) as ws:
        async def mic():
            tail, drift, horn, t = rng.normal(0, 1, 7), 1.0, 0, time.perf_counter()
            while True:
                n, frame = 640, S["out"][:640]
                was = len(S["out"])
                S["out"] = S["out"][640:]
                frame = np.pad(frame, (0, n - len(frame)))
                # Road: low-passed noise whose loudness drifts and jumps, plus a horn now and then.
                tail = np.concatenate([tail[-7:], rng.normal(0, 1, n)])
                drift = np.clip(drift + rng.normal(0, 0.06), 0.65, 1.35)
                noise = np.convolve(tail, np.ones(8) / 8, "valid")[:n] / 0.354 * drift
                if horn == 0 and rng.random() < 0.003 and level:
                    horn = int(rng.integers(5, 14))
                if horn:
                    noise = noise + 1.5 * np.sin(2 * np.pi * 420 * np.arange(n) / 16000)
                    horn -= 1
                frame = frame + noise * level
                await ws.send(np.clip(frame, -32768, 32767).astype(np.int16).tobytes())
                if was and not len(S["out"]):
                    S["end"] = time.perf_counter()
                t += 0.04
                await asyncio.sleep(max(0, t - time.perf_counter()))

        async def ear():
            async for m in ws:
                if isinstance(m, bytes):
                    now = time.perf_counter()
                    if now - S.get("lastb", 0) > .7:
                        trace.append((round(now - T0, 1), "audio>"))
                    S["lastb"] = now
                    if S["end"] and not len(S["out"]):
                        S["first"].append(round((now - S["end"]) * 1000))
                        S["end"] = None
                        await ws.send(json.dumps({"type": "latency", "ms": S["first"][-1]}))
                    S["play_until"] = max(S["play_until"], now) + len(m) / 48000
                    S["got"].set()
                    S["got_audio"] = S["got_audio"] or not len(S["out"])
                else:
                    e = json.loads(m)
                    k = e["type"]
                    if k != "said":
                        trace.append((round(time.perf_counter() - T0, 1), k + (":" + e["name"] if k == "tool" else ":" + e["text"][:30] if k == "heard" else "")))
                    if k == "said":
                        S["said"] += e["text"]
                    elif k == "heard":
                        S["heard"] = e["text"]
                    elif k == "interrupted":
                        S["interrupted"] += 1
                        S["play_until"] = time.perf_counter()
                        S["said"] += " ..."
                        S["got_audio"] = False
                    elif k == "turn_complete":
                        if S["got_audio"]:
                            S["turn"].set()
                        async def played():
                            await asyncio.sleep(max(0, S["play_until"] - time.perf_counter()) + .05)
                            await ws.send('{"type":"played"}')
                        pending.append(asyncio.create_task(played()))
                    elif k == "tool":
                        S["tools"].append((e["name"], e["result"]))
                        print("   tool", e["name"], json.dumps(e["result"], ensure_ascii=False)[:150])
                    elif k == "error":
                        S["errors"].append(e["code"])
                        S["turn"].set()

        tasks = [asyncio.create_task(mic()), asyncio.create_task(ear())]
        said, done_interrupt = set(), scenario != "happy"
        try:
            for step in range(34):
                try:
                    await asyncio.wait_for(S["turn"].wait(), 14)
                except asyncio.TimeoutError:
                    S["silences"] += 1
                    if S["silences"] > 8:
                        S["errors"].append("no_turn")
                        break
                await asyncio.sleep(max(0, S["play_until"] - time.perf_counter()) + 0.3)   # let the agent finish aloud
                S["turn"].clear()
                agent, S["said"] = S["said"].strip(), ""
                if S["errors"]:
                    break
                if agent:
                    hist.append(("Agent", agent))
                    print("AGENT ", agent)
                line = next_line(scenario, S["tools"], said, agent)
                if "[END]" in line or not line:
                    break
                speech = await asyncio.to_thread(speak, c, line)
                S["turn"].clear()
                S["got"].clear()
                S["got_audio"] = False
                S["heard"] = ""
                S["out"] = speech * (3000 / (np.sqrt(np.mean(speech ** 2)) + 1))
                hist.append(("Customer", line))
                trace.append((round(time.perf_counter() - T0, 1), "SPEAK " + line[:25]))
                print("CUST  ", line)
                if not done_interrupt and "story" in said:
                    cut = await asyncio.to_thread(speak, c, INTERRUPT)
                    S["got"].clear()
                    try:
                        await asyncio.wait_for(S["got"].wait(), 15)
                        await asyncio.sleep(0.9)
                        print("CUST* ", INTERRUPT, "(talking over the agent)")
                        hist.append(("Customer", INTERRUPT))
                        S["turn"].clear()
                        S["out"], S["end"] = cut, None
                        done_interrupt = True
                        S["got_audio"] = False
                        await asyncio.sleep(len(cut) / 16000)
                        S["turn"].clear()
                    except asyncio.TimeoutError:
                        pass
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    import sqlite3
    db = sqlite3.connect(Path(data) / "claims.db")
    db.row_factory = sqlite3.Row
    q = lambda s, *a: [dict(r) for r in db.execute(s, a)]
    return {"scenario": scenario, "snr_db": snr, "latency_ms": S["first"], "p50": float(np.percentile(S["first"], 50)) if S["first"] else None,
            "p95": float(np.percentile(S["first"], 95)) if S["first"] else None, "interruptions": S["interrupted"], "errors": S["errors"], "tester_waits": S["silences"], "nudges": len(q("SELECT 1 FROM events WHERE call_id=? AND kind='nudge'", call_id)),
            "server_latency_events": len(S["first"]),
            "tools": [t[0] for t in S["tools"]], "draft": json.loads(q("SELECT draft_json FROM calls WHERE call_id=?", call_id)[0]["draft_json"]),
            "claim": q("SELECT claim_id,status,final_decision FROM claims WHERE thread_id=?", call_id),
            "handoffs": q("SELECT reason,priority FROM handoffs WHERE call_id=?", call_id),
            "heard": [json.loads(e["payload"])["text"] for e in q("SELECT payload FROM events WHERE call_id=? AND kind='customer'", call_id)],
            "server_errors": [json.loads(e["payload"]) for e in q("SELECT payload FROM events WHERE call_id=? AND kind='error'", call_id)],
            "turns": hist, "trace": trace}


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--scenario", default="happy")
    a.add_argument("--snr", type=float, default=15)
    a.add_argument("--port", type=int, default=8091)
    o = a.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        env = {**os.environ, "DATA_DIR": d, "PYTHONIOENCODING": "utf-8"}
        subprocess.run([sys.executable, "-m", "scripts.generate_data"], env=env, capture_output=True)
        log = open(Path(d) / "server.log", "w", encoding="utf-8")
        srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(o.port)], env=env, stdout=log, stderr=log)
        try:
            for _ in range(60):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{o.port}/health")
                    break
                except Exception:
                    time.sleep(1)
            r = asyncio.run(run(o.scenario, o.snr, o.port, d))
        finally:
            srv.terminate()
            srv.wait()
            log.close()
            tail = Path(d, "server.log").read_text(encoding="utf-8", errors="replace")[-1500:]
    out = config.ROOT_DIR / "evals" / f"results_live_{o.scenario}_{int(o.snr)}.json"
    out.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in r.items() if k not in ("turns", "trace")}, ensure_ascii=False, indent=1))
    if r["errors"] or r["server_errors"]:
        print("SERVER LOG", tail)


if __name__ == "__main__":
    main()
