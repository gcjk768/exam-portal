"""python test_web.py — recorder streaming, answer grading, home/study, no Claude calls.

Runs against copies of the sibling bot folders so the real state.json is never touched.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
tmp = Path(tempfile.mkdtemp(prefix="portal-test-"))
specs = []
for key, src in (("ccarp", ROOT.parent / "CCAR-P"), ("sapc03", ROOT.parent / "AWS Certified Solutions Architect - Professional"), ("aipc01", ROOT.parent / "AWS Certified Generative AI Developer - Professional AIP-01"), ("cka", ROOT.parent / "CKA")):
    dst = tmp / key
    (dst / "data").mkdir(parents=True)
    for f in ("bot.py", "scrape.py", "online_parsers.py"):
        if (src / f).exists():
            shutil.copy(src / f, dst / f)
    shutil.copytree(src / "assets", dst / "assets")
    for f in ("questions.csv", "study_notes.csv", "domains.json"):
        if (src / "data" / f).exists():
            shutil.copy(src / "data" / f, dst / "data" / f)
    specs.append(f"{key}:{dst}:{tmp / 'vault' / key}")
os.environ["EXAMS"] = ",".join(specs)

import web  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(web.app)
c.__enter__()        # runs the lifespan (loads EXAMS from the env) and keeps one event loop for the whole file, so background tasks (decoder prefetch) finish

# no real Claude anywhere: every question shown prefetches the decoder through the bot's run_claude
dec_calls = []


async def fake_decoder(system, prompt, schema=None):
    dec_calls.append(prompt)
    return {"structured_output": {"clues": ["two seconds"], "options": [{"letter": "A", "why": "fast first"}], "principle": "Route by confidence.", "source": None}}


for _e in web.EXAMS.values():
    _e.mod.run_claude = fake_decoder


def events(resp):
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


# public (Tailscale Funnel) link: no report or bank refresh; Explain more within a daily Claude budget
pub = {"Tailscale-Funnel-Request": "?1"}
assert c.get("/api/access").json()["public"] is False and c.get("/api/access", headers=pub).json()["public"] is True
for d in ("report", "refresh"):
    ev = events(c.post("/api/ccarp/act", json={"data": d}, headers=pub))
    assert ev[0]["op"] == "error" and "public" in ev[0]["html"], (d, ev)
_explained = []
async def _fake_explain(rec, q, picked):
    _explained.append(q["id"]); await rec.send_message("explained")
mod0, _real_explain = web.EXAMS["ccarp"].mod, web.EXAMS["ccarp"].mod.explain
mod0.explain = _fake_explain
free0 = next(i for i, q in mod0.QUESTIONS.items() if not web.hidden_source(q.get("source")))
assert events(c.post("/api/ccarp/act", json={"data": f"e|{free0}|A"}, headers=pub))[0]["html"] == "explained" and _explained == [free0]
web.RATE["claude"] = (0, 86400)                                                            # budget used up
ev = events(c.post("/api/ccarp/act", json={"data": f"e|{free0}|A"}, headers=pub))
assert ev[0]["op"] == "error" and "used up" in ev[0]["html"] and len(_explained) == 1, ev
web.RATE["claude"] = (30, 86400); web.HITS.clear(); mod0.explain = _real_explain

# owner bank refresh: CCAR-P's scrape.py imports `online_parsers` lazily, and CKA (loaded last) has one too
_seen = {}
async def _fake_refresh(update, rec):
    import online_parsers
    _seen["file"] = online_parsers.__file__
_rb, web.EXAMS["ccarp"].mod.refresh_bank = web.EXAMS["ccarp"].mod.refresh_bank, _fake_refresh
events(c.post("/api/ccarp/act", json={"data": "refresh"}))
web.EXAMS["ccarp"].mod.refresh_bank = _rb
assert Path(_seen["file"]).parent.name == "ccarp", _seen                    # was CKA's online_parsers.py

assert 'data-public="1"' in c.get("/", headers=pub).text and 'data-public="1"' not in c.get("/").text
assert 'data-shared="1"' in c.get("/", headers=pub).text and 'data-shared' not in c.get("/").text   # public visitors without the tracker see no personal numbers
assert c.get("/api/access", headers=pub).json() == {"public": True, "shared": True, "track": False} and c.get("/api/access").json() == {"public": False, "shared": False, "track": False}
assert c.get("/static/app.css").headers["cache-control"] == "no-cache"
assert c.get("/api/access", headers={"Host": "owner-cck-nas.tailc4f63b.ts.net:10000"}).json()["public"] is True   # tailnet device opening the public name
qq = c.get(f"/api/ccarp/question/{web.EXAMS['ccarp'].mod.QUESTIONS and next(iter(web.EXAMS['ccarp'].mod.QUESTIONS))}").json()
assert qq["correct"] and qq["options"] and "explanation" in qq, qq
hid = [i for i, q in web.EXAMS["ccarp"].mod.QUESTIONS.items() if web.hidden_source(q.get("source"))]   # paid sources: TD + the Udemy mock sets
if tdq := [i for i, q in web.EXAMS["ccarp"].mod.QUESTIONS.items() if q.get("source") == "Tutorials Dojo"]:
    assert c.get(f"/api/ccarp/question/{tdq[0]}", headers=pub).status_code == 404 and c.get(f"/api/ccarp/question/{tdq[0]}").status_code == 200
hp = c.get("/api/ccarp/home", headers=pub).json()
assert hp["score"] == 0 and hp["verdict"] == "" and hp["week"] == {"n": 0, "ok": 0}, hp

# public visitors are graded but nothing is recorded: the owner's state.json, schedule and vault are untouched
mod = web.EXAMS["ccarp"].mod
owner_before = json.dumps(mod.load_state(), sort_keys=True)
pc = {"Cookie": "pid=" + "ab" * 16}
for _ in range(3):
    ev = events(c.post("/api/ccarp/act", json={"data": "next"}, headers={**pub, **pc}))
    qv = ev[0]["question"]
    ev = events(c.post("/api/ccarp/answer", json={"id": qv["id"], "picked": ["A"]}, headers={**pub, **pc}))
    assert ev[0]["graded"]["correct"] and "back in" not in ev[1]["html"].split("\n")[0], ev[1]["html"]   # graded, not scheduled (the verdict line; explanations can say "back into")
assert json.dumps(mod.load_state(), sort_keys=True) == owner_before                      # owner untouched
pst = c.get("/api/ccarp/home", headers={**pub, **pc}).json()
assert pst["coverage"]["seen"] == 0 and pst["plan"]["due"] == 0, pst["coverage"]           # nothing kept for the visitor
assert not (Path(mod.STATE_PATH).parent / "public").exists()
assert c.get("/api/ccarp/home").json()["coverage"]["seen"] == json.loads(owner_before).get("ok", {}).__len__() + len(json.loads(owner_before).get("bad", {}))
assert events(c.post("/api/ccarp/act", json={"data": "reset"}, headers={**pub, **pc}))[0]["html"].startswith("🔄")   # public reset = own progress only
assert json.dumps(mod.load_state(), sort_keys=True) == owner_before
ev = events(c.post("/api/ccarp/act", json={"data": "weak"}))                                # weak-topic quiz: header message then a question
assert "Weak topic" in ev[0]["html"] and ev[1]["question"], ev
events(c.post("/api/ccarp/act", json={"data": "reset"}))
# tracker: a public visitor who opts in gets their own progress, score and readiness; nobody else is touched
web.TRACK_DIR = tmp / "track"
tc = {**pub, "Cookie": "pid=" + "12" * 16}
assert c.get("/api/access", headers=tc).json() == {"public": True, "shared": True, "track": False}
assert c.get("/api/ccarp/home", headers=tc).json()["verdict"] == ""
assert c.post("/api/track/on").status_code == 403                                         # the owner already keeps their own
owner_snap = json.dumps(mod.load_state(), sort_keys=True)
assert c.post("/api/track/on", headers=tc).json() == {"track": True}
assert c.get("/api/access", headers=tc).json() == {"public": True, "shared": False, "track": True}
for _ in range(3):
    qv = events(c.post("/api/ccarp/act", json={"data": "next"}, headers=tc))[0]["question"]
    events(c.post("/api/ccarp/answer", json={"id": qv["id"], "picked": sorted(mod.QUESTIONS[qv["id"]]["answer"])}, headers=tc))
th = c.get("/api/ccarp/home", headers=tc).json()
assert th["coverage"]["seen"] == 3 and th["verdict"].startswith("⚪"), th["verdict"]        # own numbers; too early to tell
assert th["coverage"]["right"] == 3 and th["plan"]["today"]["done"] == 3, th["plan"]
assert c.get("/api/ccarp/home", headers={**pub, "Cookie": "pid=" + "34" * 16}).json()["coverage"]["seen"] == 0   # another visitor: nothing
assert json.dumps(mod.load_state(), sort_keys=True) == owner_snap                        # the owner's state untouched
assert (web.TRACK_DIR / ("12" * 16) / "ccarp.json").exists()
assert 'data-shared="1"' in c.get("/", headers=pub).text and "data-shared" not in c.get("/", headers=tc).text
assert c.post("/api/track/off", headers=tc).json() == {"track": False} and not (web.TRACK_DIR / ("12" * 16)).exists()
assert c.get("/api/ccarp/home", headers=tc).json()["coverage"]["seen"] == 0
# leaderboard: opt-in; nothing kept before joining; only a question's first answer counts; leaving deletes everything
web.LB_DIR = tmp / "lb"; web.BOARD_CACHE["t"] = 0.0; web.LB_MIN_GAP = 0.0   # pacing is tested on its own below
lbc = {**pub, "Cookie": "pid=" + "ef" * 16}
for bad_name in ("a", "x" * 25, "see http://x.io", "me@mail", "<b>hi</b>"):
    assert c.post("/api/board/join", json={"name": bad_name}, headers=lbc).status_code == 400, bad_name
def lb_answer(ok: bool):
    qv = events(c.post("/api/ccarp/act", json={"data": "next"}, headers=lbc))[0]["question"]
    q = web.EXAMS["ccarp"].mod.QUESTIONS[qv["id"]]
    return qv["id"], events(c.post("/api/ccarp/answer", json={"id": qv["id"], "picked": sorted(q["answer"]) if ok else ["Z"]}, headers=lbc))
lb_answer(True)
assert not web.LB_DIR.exists() or not list(web.LB_DIR.glob("*.json"))                      # not joined: nothing kept
assert c.get("/api/board", headers=lbc).json()["me"]["joined"] is False
assert c.post("/api/board/join", json={"name": "  Ann   Lee "}, headers=lbc).json() == {"joined": True, "name": "Ann Lee"}
qid, _ = lb_answer(True)
events(c.post("/api/ccarp/answer", json={"id": qid, "picked": ["A"]}, headers=lbc))        # same question again: not counted twice
b = c.get("/api/board?exam=ccarp&period=all", headers=lbc).json()
assert b["rows"][0]["name"] == "Ann Lee" and b["rows"][0]["done"] == 1 and b["rows"][0]["me"] and b["me"]["rank"] == 1, b
assert b["rows"][0]["strong"] is None and b["rows"][0]["weak"] is None                     # too few answers for a topic verdict
_seen = {"ccarp": {f"q{i}": [int(i < 3), "2026-W01"] for i in range(6)}}
web.EXAMS["ccarp"].mod.QUESTIONS.update({f"q{i}": {"domain": "Good" if i < 3 else "Bad"} for i in range(6)})
assert web.lb_topics(_seen, {"ccarp"}) == ("Good", "Bad") and web.lb_topics(_seen, set()) == (None, None)
for i in range(6): del web.EXAMS["ccarp"].mod.QUESTIONS[f"q{i}"]
assert c.get("/api/board?exam=nope", headers=lbc).status_code == 404
assert c.get("/api/board?period=week", headers=lbc).json()["rows"][0]["done"] == 1
assert c.post("/api/board/join", json={"name": "ann lee"}, headers={**pub, "Cookie": "pid=" + "56" * 16}).status_code == 409   # names are unique, ignoring case
web.LB_MIN_GAP = 3.0                                                                         # two answers in a row: only the first counts
_p = web.lb_load("ef" * 16); _p["last"] = 0; web.lb_save("ef" * 16, _p)
done0 = c.get("/api/board?exam=ccarp&period=all", headers=lbc).json()["rows"][0]["done"]
lb_answer(True); lb_answer(True)
assert c.get("/api/board?exam=ccarp&period=all", headers=lbc).json()["rows"][0]["done"] == done0 + 1
web.LB_MIN_GAP = 0.0
# mock-exam board: its own ranking under the same name; 20+ questions, best score first
assert c.get("/api/board/mock", headers=lbc).json()["rows"] == []
def lb_mock(n: int, right: bool):
    ex = c.post("/api/ccarp/exam/start", json={"n": n}, headers=lbc).json()["questions"]
    Qm = web.EXAMS["ccarp"].mod.QUESTIONS
    return c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: sorted(Qm[q["id"]]["answer"]) if right else ["Z"] for q in ex}, "minutes_used": 30}, headers=lbc).json()
lb_mock(5, True)                                                                             # too short: left off
assert c.get("/api/board/mock", headers=lbc).json()["rows"] == []
lb_mock(20, False); lb_mock(20, True)
mb = c.get("/api/board/mock?exam=ccarp", headers=lbc).json()
assert [(r["name"], r["score"], r["passed"], r["n"], r["exam"]) for r in mb["rows"]] == [("Ann Lee", 1000, True, 20, "CCAR-P"), ("Ann Lee", 0, False, 20, "CCAR-P")], mb   # one row per mock
assert mb["rows"][0]["ready"].startswith("🟡 Nearly: 800+ once") and mb["rows"][1]["ready"].startswith("🔴 Not yet"), mb   # as of each attempt
assert mb["me"]["rank"] == 1 and mb["total"] == 2, mb
_ccarp = web.EXAMS["ccarp"]
assert web.mock_ready(_ccarp, [810, 850]).startswith("🟢 Ready") and web.mock_ready(_ccarp, [900, 790]).startswith("🟡 Nearly: a pass")
assert web.mock_ready(_ccarp, [87]) == "🔴 Not yet: 633 below the 720 pass mark"
assert "best" not in c.get("/api/board?period=all", headers=lbc).json()["rows"][0]                # the practice board is unchanged
web.LB_MIN_GAP = 3.0                                                                         # a mock answered at once: counted per mock, not per answer
_d0 = c.get("/api/board?exam=ccarp&period=all", headers=lbc).json()["rows"][0]["done"]
_p = web.lb_load("ef" * 16); _p["seen"]["ccarp"] = {}; _p["last"] = 0; web.lb_save("ef" * 16, _p)
_ex = c.post("/api/ccarp/exam/start", json={"n": 20}, headers=lbc).json()["questions"]
_p = web.lb_load("ef" * 16); _p["mock_start"] -= 120; web.lb_save("ef" * 16, _p)            # 2 minutes ago: 6 s per answer
c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: ["A"] for q in _ex}, "minutes_used": 2}, headers=lbc)
_n = c.get("/api/board?exam=ccarp&period=all", headers=lbc).json()["rows"][0]["done"]
assert _n == len({q["id"] for q in _ex}), (_n, _d0)                                          # all 20 first answers count
_ex = c.post("/api/ccarp/exam/start", json={"n": 20}, headers=lbc).json()["questions"]   # blank answers: graded, not on the board
_p = web.lb_load("ef" * 16); _p["seen"]["ccarp"] = {}; _p["mock_start"] -= 120; web.lb_save("ef" * 16, _p)
c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: [] for q in _ex}, "minutes_used": 2}, headers=lbc)
assert web.lb_load("ef" * 16)["seen"]["ccarp"] == {}
_ex = c.post("/api/ccarp/exam/start", json={"n": 20}, headers=lbc).json()["questions"]   # submitted at once (a script): only one counts
_p = web.lb_load("ef" * 16); _p["seen"]["ccarp"] = {}; _p["last"] = 0; web.lb_save("ef" * 16, _p)
c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: ["A"] for q in _ex}, "minutes_used": 2}, headers=lbc)
assert c.get("/api/board?exam=ccarp&period=all", headers=lbc).json()["rows"][0]["done"] == 1
web.LB_MIN_GAP = 0.0
# mocks taken before the mock board: back-filled once from the visitor's own tracker log since joining
_bp = "cd" * 16
web.lb_save(_bp, {"name": "Old Mock", "joined": "2026-10-26T10:00+08:00", "seen": {"ccarp": {}}})
_free = [i for i, q in web.EXAMS["ccarp"].mod.QUESTIONS.items() if not web.hidden_source(q.get("source")) and q["letters"]][:25]
_log = [{"t": "2026-10-26T11:40+08:00", "id": i, "ok": True, "first": True, "exam": True} for i in _free[:21]]
_log += [{"t": "2026-10-26T12:00+08:00", "id": i, "ok": False, "first": False, "exam": True} for i in _free[:5]]       # a short mock: left off
_log += [{"t": "2026-10-26T09:00+08:00", "id": i, "ok": True, "first": True, "exam": True} for i in _free[21:25]]     # before joining: ignored
(web.TRACK_DIR / _bp).mkdir(parents=True, exist_ok=True); (web.TRACK_DIR / _bp / "ccarp.json").write_text(json.dumps({"log": _log}), encoding="utf-8")
web.lb_backfill_mocks()
_bf = web.lb_load(_bp)
assert _bf["mocks"]["ccarp"] == [[1000, 21, None, "2026-10-26T11:40+08:00"]] and _bf["seen"]["ccarp"] == {}, _bf   # practice board untouched
web.lb_backfill_mocks(); assert web.lb_load(_bp)["mocks"] == _bf["mocks"]                      # once only
web.lb_file(_bp).unlink(); shutil.rmtree(web.TRACK_DIR / _bp)
assert c.post("/api/board/leave", headers=lbc).json() == {"joined": False}
assert c.get("/api/board/mock", headers=lbc).json()["rows"] == []                             # leaving deletes the mock scores too
assert c.get("/api/board", headers=lbc).json()["rows"] == [] and not list(web.LB_DIR.glob("*.json"))
# the owner (any non-public link) can join too: every public exam by default (OWNER_BOARD_EXAMS narrows it), never paid questions
assert web.owner_board() == {k for k in web.EXAMS if web.visible(k, "public")}
web.OWNER_BOARD_ENV = {"ccarp"}                                                             # this block: CCAR-P only, via the env list
mq = web.EXAMS["ccarp"].mod.QUESTIONS
free = next(i for i, q in mq.items() if not web.hidden_source(q.get("source")) and q["letters"])
assert c.get("/api/board").json()["me"] == {"visitor": True, "owner": True, "joined": False, "name": None, "rank": None}
events(c.post("/api/ccarp/answer", json={"id": free, "picked": sorted(mq[free]["answer"])}))
assert c.get("/api/board?period=all").json()["rows"] == []                                  # before joining nothing is kept
events(c.post("/api/ccarp/answer", json={"id": free, "picked": ["Z"]}))                    # earlier history: a wrong first answer recorded in the owner's state
hist = c.get("/api/board?period=all").json()["rows"]
assert c.post("/api/board/join", json={"name": "the owner"}).json()["joined"]
ob0 = c.get("/api/board?period=all").json()["rows"][0]
assert ob0["done"] >= 1 and ob0["name"] == "the owner", ob0                                    # joining back-fills the owner's history
other = next(i for i, q in mq.items() if i != free and not web.hidden_source(q.get("source")) and q["letters"])
events(c.post("/api/ccarp/answer", json={"id": other, "picked": sorted(mq[other]["answer"])}))
sq = web.EXAMS["sapc03"].mod.QUESTIONS; sid = next(iter(sq))
events(c.post("/api/sapc03/answer", json={"id": sid, "picked": sorted(sq[sid]["answer"])}))   # not a CCAR-P question: not counted
if tdq:
    events(c.post("/api/ccarp/answer", json={"id": tdq[0], "picked": ["A"]}))                  # paid question: not counted
ob = c.get("/api/board?period=all").json()
assert ob["rows"][0]["name"] == "the owner" and ob["rows"][0]["done"] == ob0["done"] + 1 and ob["me"]["owner"], (ob, ob0)   # +1: only the new free CCAR-P answer counted
assert c.post("/api/board/leave").json() == {"joined": False} and c.get("/api/board?period=all").json()["rows"] == []
web.OWNER_BOARD_ENV = set()
# rate limit: one visitor over its budget gets 429
web.HITS.clear()
codes = [c.get("/api/exams", headers={**pub, "Cookie": "pid=" + "cd" * 16}).status_code for _ in range(95)]
assert codes[0] == 200 and codes[-1] == 429, codes[-3:]
web.HITS.clear()

# paid Tutorials Dojo questions (ids TD-*) are served on LAN/tailnet only, never on the public link
tdq = [i for i, q in web.EXAMS["ccarp"].mod.QUESTIONS.items() if q.get("source") == "Tutorials Dojo"]
if tdq:
    import random
    random.seed(3)
    for _ in range(25):
        ev = events(c.post("/api/ccarp/act", json={"data": "next"}, headers=pub))
        assert not ev[0]["question"]["id"].startswith("TD-"), ev[0]["question"]["id"]
    assert not any(x["id"].startswith("TD-") for x in c.post("/api/ccarp/exam/start", json={"n": 63}, headers=pub).json()["questions"])
    assert events(c.post("/api/ccarp/answer", json={"id": tdq[0], "picked": ["A"]}, headers=pub))[-1]["op"] == "error"
    assert c.get("/api/exams", headers=pub).json()[0]["total"] == c.get("/api/exams").json()[0]["total"] - len(hid)
    assert any(x["id"].startswith("TD-") for x in c.post("/api/ccarp/exam/start", json={"n": 1900}).json()["questions"])   # private sees them
    events(c.post("/api/ccarp/act", json={"data": "reset"}))      # the checks above touched the pending question
    # owner unlock: right key (query or cookie) shows the paid bank on the public link, a wrong key does not
    web.OWNER_KEY = "k3y-for-test"
    assert c.get("/api/exams", headers=pub).json()[0]["total"] == c.get("/api/exams").json()[0]["total"] - len(hid)
    assert c.get("/api/exams?td=wrong", headers=pub).json()[0]["total"] == c.get("/api/exams").json()[0]["total"] - len(hid)
    assert c.get("/api/exams?td=k3y-for-test", headers=pub).json()[0]["total"] == c.get("/api/exams").json()[0]["total"]
    assert c.get("/api/access?td=k3y-for-test", headers=pub).json()["public"] is False   # key holder = owner: Claude/reset allowed
    assert c.get("/api/access?td=wrong", headers=pub).json()["public"] is True
    assert c.get(f"/api/ccarp/question/{tdq[0]}").json()["tag"] == "TD" and c.get("/api/ccarp/question/" + next(i for i, q in web.EXAMS["ccarp"].mod.QUESTIONS.items() if q.get("source") != "Tutorials Dojo" and not q.get("examlike"))).json()["tag"] == ""
    web.OWNER_KEY = ""

# per-audience exam lists: EXAM_LISTS (env PUBLIC_EXAMS / PRIVATE_EXAMS / PERSONAL_EXAMS) filter /api/exams and every /api/{exam} route
web.EXAM_LISTS.update(public={"ccarp"}, private={"ccarp", "sapc03", "aipc01", "cka"})
assert [e["key"] for e in c.get("/api/exams", headers=pub).json()] == ["ccarp"]
assert c.get("/api/sapc03/home", headers=pub).status_code == 404 and c.get("/api/sapc03/home").status_code == 200
assert c.get("/api/ccarp/home", headers=pub).status_code == 200
web.EXAM_LISTS["private"] = {"ccarp"}
assert c.get("/api/sapc03/home").status_code == 404
web.OWNER_KEY = "k3y-for-test"                                     # the owner key on the public name gets the personal list
web.EXAM_LISTS.update(public={"ccarp", "sapc03"}, personal={"ccarp"})
assert {e["key"] for e in c.get("/api/exams", headers=pub).json()} == {"ccarp", "sapc03"}
assert [e["key"] for e in c.get("/api/exams?td=k3y-for-test", headers=pub).json()] == ["ccarp"]
assert c.get("/api/sapc03/home?td=k3y-for-test", headers=pub).status_code == 404
assert c.get("/api/access?td=k3y-for-test", headers=pub).json()["public"] is False
web.OWNER_KEY = ""
web.EXAM_LISTS.update(public=set(), private=set(), personal=set())

# exams + home
ex = c.get("/api/exams").json()
assert {"ccarp", "sapc03", "aipc01", "cka"} <= {e["key"] for e in ex}, ex
assert all(e["total"] > 50 for e in ex) and next(e for e in ex if e["key"] == "cka")["tasks"] is True
home = c.get("/api/ccarp/home").json()
assert home["pending"]["question"]["id"] and home["coverage"]["seen"] == 0 and home["pass"] == 720   # the reset above asked question 1
assert c.get("/api/sapc03/home").json()["has_study"] is True
assert c.get("/api/nope/home").status_code == 404

# next -> one question event with full options + buttons; state.pending set
ev = events(c.post("/api/ccarp/act", json={"data": "next"}))
assert len(ev) == 1 and ev[0]["op"] == "add" and ev[0]["question"]["options"], ev
qid = ev[0]["question"]["id"]
assert ev[0]["buttons"][0][0]["data"] == f"a|{qid}|{ev[0]['question']['options'][0]['l']}"
assert c.get("/api/ccarp/home").json()["pending"]["question"]["id"] == qid

# tutor monkeypatched (no real Claude calls)
mod = web.EXAMS["ccarp"].mod


async def fake_tutor(q, picked):
    return {"teach": "Because X.", "kind": "mermaid", "code": "flowchart LR\nA-->B"}


mod.ask_claude = fake_tutor
mod.render = lambda kind, code: b"\x89PNG fake"

# answer correctly -> verdict + Explain more button, no diagram and no Claude call
q = mod.QUESTIONS[qid]
calls = []
mod.ask_claude = lambda q, p: calls.append(1) or fake_tutor(q, p)
ev = events(c.post("/api/ccarp/answer", json={"id": qid, "picked": sorted(q["answer"])}))
assert ev[0]["op"] == "meta" and ev[0]["graded"]["right"] is True
ev = ev[1:]
assert len(ev) == 1 and ev[0]["html"].startswith("🟢") and ev[0]["buttons"][0][0]["data"].startswith("e|"), ev
st = mod.load_state()
assert st["ok"][qid] == 1 and st["pending"] is None and st["log"][-1]["first"] is True

# wrong answer: verdict + Explain more only, still no diagram and no Claude call
wrong = next(l for l in q["letters"] if l not in q["answer"])
nxt = events(c.post("/api/ccarp/act", json={"data": "next"}))[0]["question"]["id"]   # skip ahead, then answer the older one from History
ev = events(c.post("/api/ccarp/answer", json={"id": qid, "picked": [wrong]}))[1:]
assert mod.load_state()["pending"] == nxt, "answering an older question must not clear the one on screen"
assert len(ev) == 1 and ev[0]["html"].startswith("🔴") and ev[0]["buttons"][0][0]["data"] == f"e|{qid}|{wrong}", ev
assert mod.load_state()["bad"][qid] == 1 and not calls
# the button is the only thing that draws: text, then the diagram
ev = events(c.post("/api/ccarp/act", json={"data": f"e|{qid}|{wrong}"}))
assert calls and any("Because X." in e.get("html", "") for e in ev) and any(e.get("kind") == "photo" for e in ev), ev

# stats, bad input, reset
assert "PROGRESS" in events(c.post("/api/ccarp/act", json={"data": "stats"}))[0]["html"]
assert events(c.post("/api/ccarp/answer", json={"id": qid, "picked": ["Z"]}))[0]["op"] == "error"
assert events(c.post("/api/ccarp/act", json={"data": "bogus"}))[0]["op"] == "error"
ev = events(c.post("/api/ccarp/act", json={"data": "reset"}))
assert ev[0]["html"].startswith("🔄") and ev[1].get("question"), ev          # reset goes straight into question 1
st = mod.load_state()
assert st["ok"] == {} and st["bad"] == {} and st["pending"] == ev[1]["question"]["id"], st

# scheduler: every graded path writes srs; a guessed right answer comes back in 10 min; the next question is the due one
ev = events(c.post("/api/ccarp/act", json={"data": "next"}))
qid = ev[0]["question"]["id"]; q = mod.QUESTIONS[qid]
ev = events(c.post("/api/ccarp/answer", json={"id": qid, "picked": sorted(q["answer"]), "guess": True}))
assert ev[0]["graded"]["right"] is True and ev[0]["graded"]["due_min"] == 10 and ev[0]["graded"]["guess"] is True, ev[0]
st = mod.load_state(); assert st["srs"][qid][1] == 0 and st["log"][-1]["guess"] is True and st["ok"][qid] == 1
st["srs"][qid][0] = "2000-01-01T00:00"; mod.save_state(st)                                  # make it overdue
assert events(c.post("/api/ccarp/act", json={"data": "next"}))[0]["question"]["id"] == qid    # due beats unseen
ev = events(c.post("/api/ccarp/answer", json={"id": qid, "picked": sorted(q["answer"])}))
assert ev[0]["graded"]["due_min"] == 1440 and ev[1]["html"].startswith("🟢") and "1 day" in ev[1]["html"], ev[1]["html"]
# plan endpoint
p = c.get("/api/ccarp/plan").json(); assert p["due"] == 0 and p["today"]["done"] >= 2 and p["days_left"] is None and p["focus"], p
assert c.post("/api/ccarp/plan", json={"exam_date": "2099-01-01", "pace": 30}).json()["today"]["pace"] == 30
assert c.get("/api/ccarp/plan").json()["days_left"] > 1000 and mod.load_state()["exam_date"] == "2099-01-01"
assert c.post("/api/ccarp/plan", json={"exam_date": "not a date"}).status_code == 400
assert c.post("/api/ccarp/plan", json={"exam_date": None}).json()["days_left"] is None
assert c.get("/api/ccarp/home").json()["plan"]["new_left"] > 0

# decoder: prefetched when a question is shown, cached as a file, served to everyone; the public link starts one within its budget
dec_dir = Path(mod.STATE_PATH).parent / "decode"
for f in dec_dir.glob("*.json"):
    f.unlink()
dec_calls.clear()
ev = events(c.post("/api/ccarp/act", json={"data": "next"}))
qid = ev[0]["question"]["id"]
import time as _t  # noqa: E402
for _ in range(50):
    r = c.get(f"/api/ccarp/decode/{qid}")
    if r.status_code == 200:
        break
    _t.sleep(0.1)
assert r.status_code == 200 and r.json()["clues"] == ["two seconds"] and (dec_dir / f"{qid}.json").exists(), r.text
assert len(dec_calls) == 1 and qid in dec_calls[0], len(dec_calls)
assert c.get(f"/api/ccarp/decode/{qid}", headers=pub).status_code == 200                     # cached: public may read it
other = next(i for i in mod.QUESTIONS if i != qid and not web.hidden_source(mod.QUESTIONS[i].get("source")) and not (dec_dir / f"{i}.json").exists())
assert c.get(f"/api/ccarp/decode/{other}?cached=1").status_code == 404 and len(dec_calls) == 1       # review cards: cached only
web.RATE["claude-all"] = (0, 86400)
assert c.get(f"/api/ccarp/decode/{other}", headers=pub).status_code == 404 and len(dec_calls) == 1   # public over the day's budget: none
web.RATE["claude-all"] = (300, 86400); web.HITS.clear()
r = c.get(f"/api/ccarp/decode/{other}", headers=pub); assert r.status_code in (200, 202)             # public within budget: starts it
for _ in range(50):
    if (dec_dir / f"{other}.json").exists():
        break
    _t.sleep(0.1)
assert len(dec_calls) == 2 and c.get(f"/api/ccarp/decode/{other}").status_code == 200, len(dec_calls)
assert c.get("/api/ccarp/decode/nope").status_code == 404
bad = next(i for i in mod.QUESTIONS if i not in (qid, other) and mod.QUESTIONS[i]["letters"] and not (dec_dir / f"{i}.json").exists())
async def failing_decoder(system, prompt, schema=None):
    dec_calls.append(prompt); raise RuntimeError("claude down")
mod.run_claude, n0 = failing_decoder, len(dec_calls)
for _ in range(20):                                                                                  # the page polls every 2 s
    if c.get(f"/api/ccarp/decode/{bad}").status_code == 404:
        break
    _t.sleep(0.1)
assert c.get(f"/api/ccarp/decode/{bad}").status_code == 404 and len(dec_calls) == n0 + 1, len(dec_calls) - n0   # one failed call, then 404, no retries
mod.run_claude = fake_decoder

# free questions that read like the exam get the "≈ exam" badge on every link
eid = next(i for i, q in web.EXAMS["ccarp"].mod.QUESTIONS.items() if q.get("examlike")); assert c.get(f"/api/ccarp/question/{eid}", headers=pub).json()["tag"] == "≈ exam"
# paid mock sets (Udemy via Microsoft Forms, rows MF*) are hidden on the public link and tagged on the card
if mfq := [i for i, q in mod.QUESTIONS.items() if q.get("source", "").startswith("Microsoft Forms mock")]:
    assert web.hidden_source(mod.QUESTIONS[mfq[0]]["source"]) and c.get(f"/api/ccarp/question/{mfq[0]}", headers=pub).status_code == 404
    assert c.get(f"/api/ccarp/question/{mfq[0]}").json()["tag"] == "UD"
# CC BY-NC sources are public and credited on the card
if mpq := [i for i in mod.QUESTIONS if i.startswith("MP2-")]:
    assert c.get(f"/api/ccarp/question/{mpq[0]}", headers=pub).json()["tag"] == "Purcell v2 · CC BY-NC"
assert web.tag_of("Matthew Purcell CCDV-P Practice Questions (CC BY-NC 4.0)") == "Purcell · CC BY-NC"      # his other sets carry the credit too
assert web.tag_of("Matthew Purcell CCDV-F Practice Questions v2 (CC BY-NC 4.0)") == "Purcell v2 · CC BY-NC" and web.tag_of("Matthew Purcell notes") == ""
assert web.META["ccdvp"][2:] == (70, 120)

# flashcards: keys are served with the study JSON; Again / Got it schedule them like questions
cd = c.get("/api/ccarp/study").json()["reading"]["domains"][0]["cards"][0]
assert cd["key"].startswith("c:") and len(cd["key"]) == 10, cd
assert c.post("/api/ccarp/card", json={"key": cd["key"], "ok": False}).json()["due_min"] == 10
assert c.post("/api/ccarp/card", json={"key": cd["key"], "ok": True}).json()["due_min"] == 1440
assert c.post("/api/ccarp/card", json={"key": "c:nope", "ok": True}).status_code == 404
assert cd["key"] in c.get("/api/ccarp/plan").json()["cards"]["seen"]
events(c.post("/api/ccarp/act", json={"data": "reset"}))

# a full mock draws each domain's blueprint share (CCAR-P guide 1.1: Integration 21% of 70 = 15, Stakeholder 7% = 5)
_mock = c.post("/api/ccarp/exam/start", json={}).json()["questions"]
_dom = {x["id"]: web.EXAMS["ccarp"].mod.QUESTIONS[x["id"]]["domain"] for x in _mock}
assert len(_mock) == 70 and len(_dom) == 70, len(_mock)
assert sum(d == "Integration" for d in _dom.values()) == 15, _dom
assert sum(d == "Stakeholder Communication and Lifecycle Management" for d in _dom.values()) == 5, _dom

# study JSON + vault line
study = c.get("/api/ccarp/study").json()
assert study["reading"]["domains"][0]["links"][0]["url"].startswith("http") and study["reading"]["start"]
assert c.get("/api/sapc03/study").json()["has_cards"] is True

# "Quiz me on this topic": a question from that domain only; an unknown domain is a clean error
ev = events(c.post("/api/ccarp/act", json={"data": "d|Integration"}))
assert ev[0].get("question", {}).get("domain") == "Integration", ev[:2]
assert events(c.post("/api/ccarp/act", json={"data": "d|No such domain"}))[0]["op"] == "error"
assert web.EXAMS["ccarp"].mod.PREFER_MERMAID is True          # the portal asks the tutor for Mermaid (icons added in the browser)

# weekly video check: a video YouTube reports gone is hidden from the Study JSON
vid = web.EXAMS["ccarp"].study["domains"][0]["video"]["id"]
assert vid in web.video_ids(web.EXAMS["ccarp"].study)
web.DEAD_VIDEOS.add(vid)
assert c.get("/api/ccarp/study").json()["reading"]["domains"][0]["video"] is None
assert web.EXAMS["ccarp"].study["domains"][0]["video"]["id"] == vid       # the source JSON is untouched
web.DEAD_VIDEOS.clear()

# tutor Mermaid goes to the browser as source (drawn in the portal's style + icons); `diagrams` scripts stay PNG
assert web.EXAMS["sapc03"].mod.render("mermaid", "flowchart LR\nA-->B").startswith(web.MERMAID_SRC)
rq: asyncio.Queue = asyncio.Queue()
asyncio.run(web.Recorder(web.EXAMS["sapc03"], rq).send_photo(web.MERMAID_SRC + b"flowchart LR\nA-->B", caption="map"))
mev = rq.get_nowait()
assert mev["kind"] == "mermaid" and mev["src"] == "flowchart LR\nA-->B" and "png" not in mev, mev

# topic media: every study domain of every exam has a YouTube id + a Mermaid diagram; a question finds its
# domain by name, else by keywords (the same rule as topicFor() in app.js)
import re  # noqa: E402
for sj in (ROOT / "study").glob("*.json"):
    for d in json.loads(sj.read_text(encoding="utf-8"))["domains"]:
        assert re.fullmatch(r"[\w-]{11}", d["video"]["id"]) and d["video"]["title"], (sj.name, d["domain"])
        assert d["diagram"].startswith("flowchart"), (sj.name, d["domain"])
        assert d.get("notes"), (sj.name, d["domain"], "no study notes")
        sm = d.get("summary") or {}
        assert sm.get("tests") and 4 <= len(sm.get("must_know", [])) <= 8 and sm.get("traps"), (sj.name, d["domain"], "summary")
        for n in d["notes"]:                     # study notes: short text, one diagram, optional video, a source
            assert n["title"] and n["gist"] and 2 <= len(n["points"]) <= 6 and n["tip"], (sj.name, n.get("title"))
            assert n["diagram"].startswith("flowchart") and n["source"]["url"].startswith("http"), (sj.name, n["title"])
            assert n.get("video") is None or re.fullmatch(r"[\w-]{11}", n["video"]["id"]), (sj.name, n["title"])
        cards = d.get("cards") or []                 # flashcards: 8-20 short recall prompts per domain
        assert 8 <= len(cards) <= 20, (sj.name, d["domain"], "cards", len(cards))
        for cd in cards:
            assert cd["q"] and cd["a"] and len(cd["q"].split()) <= 25 and len(cd["a"].split()) <= 30, (sj.name, cd)
for key, e in web.EXAMS.items():
    if not e.study:                              # an exam whose study JSON is not written yet
        continue
    ds = e.study["domains"]
    found = sum(any(d["domain"] == q["domain"] for d in ds)
                or any(k in (q["question"] + " " + q["options"]).lower() for d in ds for k in d.get("keys", ()))
                for q in e.mod.QUESTIONS.values())
    assert found / len(e.mod.QUESTIONS) > 0.9, (key, found, len(e.mod.QUESTIONS))

# every official icon the diagram renderer can pick exists in static/icons (tools/build_icons.py builds them)
icons_used = set(re.findall(r'"([\w-]+\.(?:svg|png))"', (ROOT / "static" / "app.js").read_text(encoding="utf-8")))
assert len(icons_used) > 60 and not [f for f in icons_used if not (ROOT / "static" / "icons" / f).exists()], icons_used

vault_lines = list((tmp / "vault" / "ccarp" / "Activity").rglob("*.md"))
assert vault_lines and "🌐 web" in vault_lines[0].read_text(encoding="utf-8")

# report meta event carries metrics + verdict
ev = events(c.post("/api/sapc03/act", json={"data": "report"}))
assert ev[0]["op"] == "meta" and "score" in ev[0]["metrics"] and ev[1]["html"].startswith("📊")

# exam mode: start picks unseen first, submit grades everything, writes state and returns a result sheet
ex = c.post("/api/sapc03/exam/start", json={"n": 10}).json()
assert len(ex["questions"]) == 10 and ex["minutes"] == 24 and ex["questions"][0]["options"]
assert all(q["pick"] == len(web.EXAMS["sapc03"].mod.QUESTIONS[q["id"]]["answer"]) for q in ex["questions"])   # "Select 2" on screen
answers = {q["id"]: [q["options"][0]["l"]] for q in ex["questions"]}
res = c.post("/api/sapc03/exam/submit", json={"answers": answers, "minutes_used": 3.5}).json()
assert res["n"] == 10 and 0 <= res["score"] <= 1000 and res["pass"] == 750 and len(res["results"]) == 10
assert all("explanation" in r and r["correct"] for r in res["results"])
st = web.EXAMS["sapc03"].mod.load_state()
assert sum(st["ok"].values()) + sum(st["bad"].values()) >= 10 and st["log"][-1]["exam"] is True
assert c.get("/api/sapc03/home").json()["exam_answers"] == 10

# task exam (CKA): next task streams the task + a task meta event; Claude grading is monkeypatched; self-mark path is free
# summary: strengths, weaknesses and the steps that close the gap to the pass mark (same numbers as the predicted score)
for k in web.EXAMS:
    s = c.get(f"/api/{k}/summary").json()
    assert s["gap"] == max(0, s["pass"] - s["score"]) and all(x["acc"] >= .75 for x in s["strong"]) and all(x["acc"] < .72 for x in s["weak"]), (k, s)
    assert s["gap"] == 0 or s["score"] + sum(x["points"] for x in s["steps"]) >= s["pass"] - len(s["steps"]), (k, s)   # the listed steps reach the pass mark (rounding)
fake = {"ok": {}, "bad": {}, "log": [{"t": "2026-10-26T10:00", "id": i, "ok": n < 4, "first": True}
        for d in ("Integration", "Solution Design and Architecture") for n, i in enumerate([q for q, v in mod.QUESTIONS.items() if v["domain"] == d][:5])]}
s = web.summary(web.EXAMS["ccarp"], fake)                                  # 80% on both: strong, never weak; the untried heavy domains lead the steps
assert [x["domain"] for x in s["strong"]] == ["Solution Design and Architecture", "Integration"] or len(s["strong"]) == 2, s
assert not s["weak"] and s["steps"][0]["acc"] is None and s["steps"][0]["weight"] >= s["steps"][-1]["weight"], s
assert c.get("/api/ccarp/summary", headers=pub).status_code == 404                           # shared link: no personal numbers

cka = web.EXAMS["cka"]
home = c.get("/api/cka/home").json()
assert home["tasks"] is True and home["mode"] == "mcq" and home["progress"]["mcq"]["total"] >= 50   # MCQ phase first
ev = events(c.post("/api/cka/act", json={"data": "next"}))
assert ev[0]["op"] == "add" and ev[0]["question"]["options"] and not ev[0]["question"]["task"], ev[0]   # an MCQ while in MCQ mode
assert c.post("/api/cka/exam/start", json={"n": 5}).json()["tasks"] is False
ck = next(e for e in c.get("/api/exams").json() if e["key"] == "cka")
assert ck["exam_n"] == 60 and home["exam_n"] == 60, ck                                              # MCQ mock: 60 in 120 min, as /exam/start paces it (was the 17-task count)
assert c.post("/api/cka/exam/start", json={"n": 10}).json()["minutes"] == round(120 * 10 / 60)
assert c.post("/api/cka/mode", json={"mode": "tasks"}).json()["mode"] == "tasks"                      # manual switch
assert next(e for e in c.get("/api/exams").json() if e["key"] == "cka")["exam_n"] == 17             # task mock: the 17 tasks
ev = events(c.post("/api/cka/act", json={"data": "next"}))
assert ev[0]["html"].startswith("🛠") and ev[1]["op"] == "meta" and ev[1]["task"]["task"] is True, ev
tid = ev[1]["task"]["id"]
assert cka.mod.load_state()["pending"] == tid


async def fake_grade(exam, q, answer):
    return {"score": 85, "verdict": "Good", "feedback": "Fine.", "commands": "kubectl get pods"}


web.grade_one = fake_grade
ev = events(c.post("/api/cka/task", json={"id": tid, "answer": "kubectl get pods -A"}))
kinds = [e.get("html", "")[:2] for e in ev if e["op"] == "add"]
assert any(e["op"] == "meta" and e.get("graded_task", {}).get("right") for e in ev), ev
assert any("COMMAND GUIDELINE" in e.get("html", "") for e in ev) and any("REFERENCE SOLUTION" in e.get("html", "") for e in ev)
st = cka.mod.load_state(); assert st["ok"][tid] == 1 and st["pending"] is None and st["log"][-1]["score"] == 85
ev = events(c.post("/api/cka/task", json={"id": tid, "result": "reveal"}))
assert any(e["op"] == "meta" and e.get("revealed") == tid for e in ev)
ev = events(c.post("/api/cka/task", json={"id": tid, "result": "bad"}))
assert cka.mod.load_state()["bad"][tid] == 1
ex = c.post("/api/cka/exam/start", json={"n": 3}).json()
assert ex["tasks"] is True and ex["minutes"] == 21 and all(q["task"] for q in ex["questions"])
res = c.post("/api/cka/exam/submit", json={"answers": {ex["questions"][0]["id"]: ["kubectl apply -f x.yaml"], ex["questions"][1]["id"]: [""]}, "minutes_used": 5}).json()
assert res["tasks"] is True and res["n"] == 2 and res["results"][0]["score"] == 85 and res["results"][1]["verdict"] == "blank"
_g, t3 = web.grade_one, ex["questions"][2]["id"]
async def _down(*a, **k): raise RuntimeError("claude down")
web.grade_one = _down
before = (dict(cka.mod.load_state()["ok"]), dict(cka.mod.load_state()["bad"]))
res = c.post("/api/cka/exam/submit", json={"answers": {t3: ["kubectl get pods"]}, "minutes_used": 1}).json()
web.grade_one = _g
assert res["results"][0]["verdict"] == "grader unavailable" and (cka.mod.load_state()["ok"], cka.mod.load_state()["bad"]) == before   # an outage is not a failed attempt
assert c.post("/api/ccarp/task", json={"id": "x", "answer": "y"}).status_code == 400

c.__exit__(None, None, None)
shutil.rmtree(tmp, ignore_errors=True)
# Claude features on every link: Explain more cached, mock debrief, flags, the coach for visitors who save progress
_e = web.EXAMS["ccarp"]; _m = _e.mod
_calls = []
async def _tutor(system, prompt, schema=None):
    _calls.append(system[:20])
    if "coach for the" in system:
        dom = next(iter(_m.WEIGHTS)); note = next(d for d in _e.study["domains"] if d["domain"] == dom)["notes"][0]["title"]
        return {"structured_output": {"headline": "Close, but Integration lets you down.", "next": "Take a 25-question Sprint.",
                                      "focus": [{"domain": dom, "why": "missed tool routing", "notes": [note, "Made-up note"]},
                                                {"domain": "Invented domain", "why": "x", "notes": []}]}}
    if "You review exam practice" in system:
        return {"structured_output": {"verdict": "key_wrong", "answer": "C", "reason": "C matches the docs."}}
    return {"result": "unexpected call"}
_m.run_claude = _tutor
async def _inner_tutor(q, picked):
    _calls.append("tutor"); return {"teach": "Because the router decides.", "kind": "mermaid", "code": "graph TD; A-->B"}
_m.ask_claude = _inner_tutor; _m.ask_claude = web.cached_tutor(_e)          # an earlier test stubbed ask_claude: wrap the stub
_free = next(i for i, q in _m.QUESTIONS.items() if not web.hidden_source(q.get("source")) and q["letters"])
for f in (Path(_m.STATE_PATH).parent / "explain").glob("*.json"):
    f.unlink()
ev = events(c.post("/api/ccarp/act", json={"data": f"e|{_free}|A,Z"}))
assert any("router decides" in str(x.get("html", "")) for x in ev) and len(_calls) == 1, (ev, _calls)
assert (Path(_m.STATE_PATH).parent / "explain" / f"{web.safe_id(_free)}-A.json").exists()           # Z is not an option: dropped
web.RATE["claude"] = (0, 86400)                                                                      # public budget gone...
ev = events(c.post("/api/ccarp/act", json={"data": f"e|{_free}|A"}, headers=pub))
assert any("router decides" in str(x.get("html", "")) for x in ev) and len(_calls) == 1, ev           # ...but the cached one is free
assert "used up" in events(c.post("/api/ccarp/act", json={"data": f"e|{_free}|B"}, headers=pub))[0]["html"]
web.RATE["claude"] = (30, 86400); web.HITS.clear()
# debrief: invented domains and note titles are dropped; public over budget gets 429
_dom = next(iter(_m.WEIGHTS))
d = c.post("/api/ccarp/exam/debrief", json={"domains": [{"name": _dom, "right": 2, "n": 10}, {"name": "<script>", "right": 1, "n": 1}], "missed": [_free, "nope"]}).json()
assert d["headline"].startswith("Close") and [f["domain"] for f in d["focus"]] == [_dom] and len(d["focus"][0]["notes"]) == 1, d
assert d["score"] == 200 and d["next"], d
assert c.post("/api/ccarp/exam/debrief", json={"domains": [{"name": "nope", "n": 1}]}).status_code == 400
web.RATE["claude-all"] = (0, 86400)
assert c.post("/api/ccarp/exam/debrief", json={"domains": [{"name": _dom, "right": 1, "n": 2}]}, headers=pub).status_code == 429
web.RATE["claude-all"] = (300, 86400); web.HITS.clear()
# flags: one per person per question, Claude checks the key once, a review note lands in the exam's vault
_vault0 = _e.vault; _e.vault = str(tmp / "vault-ccarp")
_fp = web.flag_path(_e, _free); _fp.unlink(missing_ok=True)
assert c.post("/api/ccarp/flag", json={"id": _free, "note": "  B   also right "}).json() == {"flagged": True, "again": False}
assert c.post("/api/ccarp/flag", json={"id": _free}).json()["again"] is True
for _ in range(50):
    if json.loads(_fp.read_text(encoding="utf-8")).get("check"):
        break
    _t.sleep(0.05)
_rec = json.loads(_fp.read_text(encoding="utf-8"))
assert _rec["check"]["verdict"] == "key_wrong" and _rec["flags"][0]["note"] == "B also right" and len(_rec["flags"]) == 1, _rec
assert "key_wrong" in (Path(_e.vault) / "Reviews" / f"{web.safe_id(_free)}.md").read_text(encoding="utf-8")
assert c.post("/api/ccarp/flag", json={"id": _free}, headers={**pub, "Cookie": "pid=" + "61" * 16}).json()["again"] is False   # another person
if tdq:
    assert c.post("/api/ccarp/flag", json={"id": tdq[0]}, headers=pub).status_code == 404     # paid questions stay hidden
_e.vault = _vault0
# the weekly coach: refused for a visitor who saves nothing, once a day (then replayed) for one who does
_coach = []
async def _weekly(ctx, dest=None):
    _coach.append(1); await dest.send_message("🎓 <b>COACH</b>\n\nDrill Integration.")
_wr0, _m.weekly_report = _m.weekly_report, _weekly
assert "Admin actions" in events(c.post("/api/ccarp/act", json={"data": "report"}, headers=pub))[0]["html"]
_vc = {**pub, "Cookie": "pid=" + "77" * 16}
assert c.post("/api/track/on", headers=_vc).json() == {"track": True}
for _ in range(2):
    ev = events(c.post("/api/ccarp/act", json={"data": "report"}, headers=_vc))
    assert any("COACH" in str(x.get("html", "")) for x in ev), ev
assert len(_coach) == 1, _coach                                                              # the second one came from the day's cache
c.post("/api/track/off", headers=_vc); _m.weekly_report = _wr0; _m.run_claude = fake_decoder

# friendly competition: peers in your summary (fixed quips), the commentator for everyone, your own mocks on Stats
_e = web.EXAMS["ccarp"]; _m = _e.mod
_Qf = [i for i, q in _m.QUESTIONS.items() if not web.hidden_source(q.get("source")) and q["letters"]][:12]
for _n, (_name, _ok) in enumerate((("Peer One", 1), ("Peer Two", 0)), 1):
    web.lb_save(f"{_n}" * 32, {"name": _name, "joined": "2026-10-01T00:00+08:00", "seen": {"ccarp": {q: [_ok, "2026-W40"] for q in _Qf}},
                               "mocks": {"ccarp": [[700 + 100 * _ok, 63, 90, "2026-10-20T10:00+08:00"]]}})
_sm = c.get("/api/ccarp/summary").json()
assert _sm["peers"] and _sm["peers"]["n"] == 2 and _sm["peers"]["lines"], _sm
assert all(l["mark"] in "🟢🔴⚪" and l["text"] for l in _sm["peers"]["lines"]), _sm["peers"]
assert web.quip("acc_ahead", "x", you="80%", them="50%") == web.quip("acc_ahead", "x", you="80%", them="50%")   # same quip all day
web.lb_save("3" * 32, {"name": "Solo", "joined": "2026-10-01T00:00+08:00", "seen": {}, "mocks": {}})
assert web.peers(_e, {}, 0.5, None)["n"] == 2                                               # people with no answers don't count
async def _banter(system, prompt, schema=None):
    assert "Peer One" in prompt and "kind and playful" in system
    return {"result": "**Peer One** leads the pack, Peer Two is warming up."}
_rc0, _m.run_claude = _m.run_claude, _banter
for f in (web.LB_DIR / "banter").glob("*.json"):
    f.unlink()
_b = c.get("/api/board/banter?exam=ccarp&board=practice").json()
assert _b == {"text": "", "pending": True}, _b
for _ in range(50):
    _b = c.get("/api/board/banter?exam=ccarp&board=practice").json()
    if _b["text"]:
        break
    _t.sleep(0.05)
assert _b["text"] == "Peer One leads the pack, Peer Two is warming up." and _b["pending"] is False, _b   # markdown stripped, cached
assert c.get("/api/board/banter?exam=nope").status_code == 404 and c.get("/api/board/banter?board=x").status_code == 404
_m.run_claude = _rc0
for _n in "123":
    web.lb_file(_n * 32).unlink()
# your own mocks (Stats): rebuilt from your log, 20+ questions, newest first, readiness as of each
_log = [{"t": "2026-10-20T10:00+08:00", "id": i, "ok": True, "exam": True} for i in _Qf[:12]] * 2   # 24 answers in one submit
_got = web.mocks_from_log(_e, _log)
assert len(_got) == 1 and _got[0][0] == 1000 and _got[0][1] == 24, _got
assert set(c.get("/api/ccarp/mocks").json()) == {"exam", "pass", "rows"}
assert c.get("/api/ccarp/mocks", headers=pub).status_code == 404                           # nothing kept for the shared link

# letters on screen: the page sends the order it showed, the reply names those letters; the card never changes
_q4 = {"letters": ["A", "B", "C", "D"]}
_f = web.relabeler(["C", "A", "B", "D"], _q4)                     # screen A = bank C, screen B = bank A, screen C = bank B
assert _f("Option C is right. A model would fail, so (A) and B are wrong; C++ and A/B testing stay.") == \
    "Option A is right. A model would fail, so (B) and C are wrong; C++ and A/B testing stay.", _f("Option C is right.")
assert _f("A ignores the cost, D is fine. A process helps. Control A works.") == "B ignores the cost, D is fine. A process helps. Control B works."
assert web.relabeler(["A", "B", "C", "D"], _q4) is None and web.relabeler(["A", "B"], _q4) is None and web.relabeler(["A", "A", "B", "C"], _q4) is None
_qid = next(i for i, q in _m.QUESTIONS.items() if not web.hidden_source(q.get("source")) and len(q["letters"]) >= 4 and len(q["answer"]) == 1)
_qq = _m.QUESTIONS[_qid]
_ord = _qq["letters"][::-1]                                         # shown upside down
_shown = chr(65 + _ord.index(next(iter(_qq["answer"]))))            # the right answer's letter on screen
ev = events(c.post("/api/ccarp/answer", json={"id": _qid, "picked": sorted(_qq["answer"]), "order": _ord}))
_head = next(x["html"] for x in ev if x.get("op") == "add")
assert _head.split("\n")[0].split("·")[1].strip().startswith(_shown), (_head[:120], _shown)
assert next(x for x in ev if x.get("graded"))["graded"]["correct"] == sorted(_qq["answer"])   # grading stays in bank letters
web.write_json(web.decode_path(_e, _qid), {"clues": [], "options": [{"letter": _ord[0], "why": f"Option {_ord[0]} wins."}], "principle": f"Pick {_ord[0]}.", "source": None})
_d = c.get(f"/api/ccarp/decode/{_qid}?order={','.join(_ord)}").json()
assert _d["options"][0] == {"letter": _ord[0], "why": "Option A wins."} and _d["principle"] == "Pick A.", _d
assert c.get(f"/api/ccarp/decode/{_qid}").json()["principle"] == f"Pick {_ord[0]}."           # no order: bank letters
assert web.explain_order(f"e|{_qid}|A|{','.join(_ord)}") == _ord and web.explain_order(f"e|{_qid}|A") == []

# Claude credentials: the API key at its spend limit hands over to the subscription token until the reset time, then back
import asyncio as _aio  # noqa: E402
_env0 = {k: os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "CLAUDE_FALLBACK_OAUTH_TOKEN")}
os.environ.update(ANTHROPIC_API_KEY="sk-test", CLAUDE_FALLBACK_OAUTH_TOKEN="oat-test")
_creds, _once = [], web.claude_once
async def _limited(mod, key, system, prompt, schema, env):
    _creds.append((env.get("ANTHROPIC_API_KEY"), env.get("CLAUDE_CODE_OAUTH_TOKEN")))
    if env.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("claude exit 1: API Error: 400 You have reached your specified API usage limits. You will regain access on 2099-11-01 at 00:00 UTC.")
    return {"result": "ok"}
web.claude_once = _limited
_run = web.claude_runner(web.EXAMS["ccarp"].mod, "ccarp")
assert _aio.run(_run("s", "p")) == {"result": "ok"} and _creds == [("sk-test", None), (None, "oat-test")], _creds
assert _aio.run(_run("s", "p")) == {"result": "ok"} and _creds[2] == (None, "oat-test")      # stays on the token: no wasted call on the key
assert os.environ["ANTHROPIC_API_KEY"] == "sk-test"                                           # per call: the process env is never changed
web.KEY_BACK["at"] = 0                                                                        # reset time passed: the key is tried again
_aio.run(_run("s", "p"))
assert _creds[3] == ("sk-test", None) and _creds[4] == (None, "oat-test"), _creds
async def _other_error(*a):
    raise RuntimeError("claude exit 1: boom")
web.claude_once, _ = _other_error, web.KEY_BACK.clear()
try:
    _aio.run(_run("s", "p")); raise AssertionError("other errors must not switch credentials")
except RuntimeError as exc:
    assert "boom" in str(exc) and not web.KEY_BACK
web.claude_once = _once
# the CCAR-P bot copies plan.py's scheduler for Telegram answers (same state.json): both must give the same next review
import plan  # noqa: E402
from datetime import datetime as _dtm  # noqa: E402
_now, _bm = _dtm(2026, 11, 10, 12, 0, tzinfo=web.SGT), web.EXAMS["ccarp"].mod
assert _bm.LADDER_MIN == plan.LADDER_MIN and _bm.FIRST_SURE == plan.FIRST_SURE
_sb, _sp = {"srs": {}}, {"srs": {}}
for _right in (True, False, True, True, True, True, True, True, True):
    _bm.schedule(_sb, "x", _right, _now); plan.schedule(_sp, "x", _right, _now)
    assert _sb == _sp, (_sb, _sp)
_st = {"ok": {"a": 1}, "bad": {"b": 2}, "srs": {"x": ["2026-11-09T09:00+08:00", 1], "y": ["2026-12-01T00:00+08:00", 2], "c:12345678": ["2026-11-01T00:00+08:00", 0]}}
assert _bm.due_ids(_st, "2026-11-10T12:00+08:00") == plan.due_keys(_st, "2026-11-10T12:00+08:00") == ["x", "b"]
for _k, _v in _env0.items():
    os.environ.pop(_k, None) if _v is None else os.environ.__setitem__(_k, _v)

# PATH_EXAMS: one URL per exam. /s/... shows only sapc03 (the page gets <base href="/s/">), the root still shows everything
web.PATH_EXAMS.update({"s": "sapc03"})
pc = TestClient(web.by_path(web.app))
assert [e["key"] for e in pc.get("/s/api/exams").json()] == ["sapc03"], pc.get("/s/api/exams").json()
assert pc.get("/s/api/ccarp/summary").status_code == 404 and pc.get("/s/api/sapc03/summary").status_code == 200
assert '<base href="/s/">' in pc.get("/s").text and '<base href="/s/">' in pc.get("/s/").text and pc.get("/s/static/app.js").status_code == 200
assert len(pc.get("/api/exams").json()) > 1 and "<base" not in pc.get("/").text
# real-format forms (study/forms/ccarp.json): scenario sets for the full mock, graded but never recorded, so they stay unseen
_e = web.EXAMS["ccarp"]
assert len(_e.forms) == 2 and len(_e.form_q) == 140 and not set(_e.form_q) & set(_e.mod.QUESTIONS)
assert c.get("/api/exams").json()[0]["forms"] == 2
_seen0 = dict(_e.mod.load_state()["ok"]), dict(_e.mod.load_state()["bad"])
_f = c.post("/api/ccarp/exam/start", json={"form": True}).json()
assert _f["n"] == 70 and _f["real"] and _f["scored"] == 60 and len(_f["scenarios"]) == 14 and _f["minutes"] == 120
assert all(len({q["scenario"] for q in _f["questions"][i:i + 5]}) == 1 for i in range(0, 70, 5))        # five in a row share a scenario
assert all(q["tag"] == "" and "correct" not in q and "explanation" not in q for q in _f["questions"])
_dom = [_e.form_q[q["id"]]["domain"] for q in _f["questions"]]
assert sum(d == "Integration" for d in _dom) == 15 and sum(d.startswith("Stakeholder") for d in _dom) == 5   # the blueprint shares
_r = c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: sorted(_e.form_q[q["id"]]["answer"]) for q in _f["questions"]}, "minutes_used": 100}).json()
assert _r["real"] and _r["score"] == 1000 and _r["passed"] and _r["scored"] == 60 and _r["scored_right"] == 60 and _r["form"] == _f["form"]
assert sum(bool(x.get("unscored")) for x in _r["results"]) == 10 and all(x["scenario"] in _r["scenarios"] for x in _r["results"])
_st = _e.mod.load_state()
assert (_st["ok"], _st["bad"]) == _seen0 and _st["forms"][_f["form"]][1] == 1000                      # nothing recorded, the sitting is noted
assert c.post("/api/ccarp/exam/start", json={"form": True}).json()["form"] != _f["form"]                # next time: the other form
_r = c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: [] for q in _f["questions"]}, "minutes_used": 5}).json()
assert _r["score"] == 100 and not _r["passed"]                                                          # the scale starts at 100
_b = c.post("/api/ccarp/exam/start", json={}).json()                                                    # a full mock from the bank: exam conditions too
assert _b["real"] and "scenarios" not in _b and not c.post("/api/ccarp/exam/start", json={"n": 10}).json()["real"]
_r = c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: [] for q in _b["questions"]}, "minutes_used": 5}).json()
assert _r["real"] and _r["scored"] == 60 and sum(bool(x.get("unscored")) for x in _r["results"]) == 10
assert not c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: [] for q in _b["questions"][:10]}, "minutes_used": 5}).json()["real"]
# an exam without pretest items (CCAR-F: all 60 count): a form sitting still gets the real report, with nothing left out
_n = web.SCORED.pop("ccarp")
_r = c.post("/api/ccarp/exam/submit", json={"answers": {q["id"]: sorted(_e.form_q[q["id"]]["answer"]) for q in _f["questions"]}, "minutes_used": 100}).json()
assert _r["real"] and _r["scored"] == 70 and _r["score"] == 1000 and not any(x.get("unscored") for x in _r["results"])
web.SCORED["ccarp"] = _n
# every forms file has full-length forms of whole scenarios, unique ids and keys among the options
for _fj in sorted((ROOT / "study" / "forms").glob("*.json")):
    for _fid, _scs in json.loads(_fj.read_text(encoding="utf-8"))["forms"].items():
        _qs = [q for sc in _scs for q in sc["questions"]]
        assert len(_qs) == web.META[_fj.stem][2] and len({q["id"] for q in _qs}) == len(_qs), (_fj.name, _fid, len(_qs))
        assert all(q["correct"] and set(q["correct"]) <= set("ABCDE"[:len(q["options"])]) and q["explanation"] for q in _qs), (_fj.name, _fid)
# the review uses the letters the exam showed: the page sends each question's shown order (bank letters, top to bottom)
_q = next(q for q in _e.form_q.values() if q["answer"] == {"C"} and len(q["letters"]) == 4 and q["explanation"].startswith("Option C is correct"))
_r = c.post("/api/ccarp/exam/submit", json={"answers": {_q["id"]: ["C"]}, "orders": {_q["id"]: ["C", "A", "D", "B"]}, "minutes_used": 1}).json()["results"][0]
assert _r["right"] and _r["correct"] == ["A"] and _r["picked"] == ["A"] and _r["picked_bank"] == ["C"], _r   # bank C was shown first, as A
assert [o["l"] for o in _r["options"]] == ["A", "B", "C", "D"] and _r["options"][0]["t"] == web.options_of(_q)[2]["t"]
assert _r["explanation"].startswith("Option A is correct"), _r["explanation"][:60]
_r = c.post("/api/ccarp/exam/submit", json={"answers": {_q["id"]: ["C"]}, "orders": {_q["id"]: ["C", "A"]}, "minutes_used": 1}).json()["results"][0]
assert _r["correct"] == ["C"] and _r["explanation"].startswith("Option C is correct")                                # a bad order: bank letters as before
web.PATH_EXAMS.clear()
print("ok: all web tests passed")
