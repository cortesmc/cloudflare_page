"""End-to-end smoke test of the API (standard library only).

Usage:
  uv run python tests/smoke_api.py http://localhost:8787 prueba
  uv run python tests/smoke_api.py https://joaquin-cumple.<you>.workers.dev <code> --no-rsvp

It creates its own "🧪" activities and deletes them at the end. --no-rsvp skips the
RSVP checks (RSVPs cannot be deleted through the API, so skip them on the live site).
Not collected by pytest (file name does not start with test_).
"""

import json
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://localhost:8787"
CODE = sys.argv[2] if len(sys.argv) > 2 else "prueba"
DO_RSVP = "--no-rsvp" not in sys.argv

passed = 0
created = []


def call(method, path, body=None, code=CODE):
    headers = {"content-type": "application/json", "user-agent": "smoke-test"}
    if code is not None:
        headers["x-party-code"] = quote(code)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def check(label, cond, detail=""):
    global passed
    if not cond:
        print(f"FAIL  {label}  {detail}")
        cleanup()
        sys.exit(1)
    passed += 1
    print(f"ok    {label}")


def expect(label, method, path, body=None, status=200, error=None, **kw):
    s, d = call(method, path, body, **kw)
    ok = s == status and (error is None or d.get("error") == error)
    check(label, ok, f"-> {s} {d}")
    return d


def state():
    s, d = call("GET", "/api/state")
    assert s == 200, d
    return d


def activity(aid):
    return next(a for a in state()["activities"] if a["id"] == aid)


def create(body):
    d = expect(f"create {body['type']}", "POST", "/api/activities", body)
    created.append(d["id"])
    return d["id"]


def cleanup():
    for aid in created:
        call("DELETE", f"/api/activities/{aid}")


def join(aid, name, option_id=None, **extra):
    body = {"name": name, **extra}
    if option_id is not None:
        body["option_id"] = option_id
    return call("POST", f"/api/activities/{aid}/join", body)


# ---------------------------------------------------------------- access
expect("no code -> 401", "GET", "/api/state", status=401, code=None)
expect("wrong code -> 401", "GET", "/api/state", status=401, code="nope")
st = expect("right code -> 200", "GET", "/api/state")
check("info comes from API", "address" in st["info"] and "date_text" in st["info"])
check("seed present", len(st["activities"]) >= 1)

# ---------------------------------------------------------------- validation
expect("bad type -> 400", "POST", "/api/activities", {"type": "fiesta", "title": "X"}, status=400)
expect("long title -> 400", "POST", "/api/activities", {"type": "lista", "title": "x" * 200}, status=400)
expect("1 team -> 400", "POST", "/api/activities",
       {"type": "equipos", "title": "X", "options": [{"label": "A"}]}, status=400)
expect("unknown route -> 404", "GET", "/api/nada", status=404)

# ---------------------------------------------------------------- create each type
lista = create({"type": "lista", "title": "🧪 Lista", "emoji": "🧪", "max_people": 2,
                "time_text": "17:30", "location": "Jardín", "created_by": "Smoke"})
equipos = create({"type": "equipos", "title": "🧪 Equipos", "options": [
    {"label": "Equipo Azul", "color": "#7cb8f2", "max_people": 2},
    {"label": "Equipo Rojo", "color": "#f28b8b", "max_people": 2}]})
votacion = create({"type": "votacion", "title": "🧪 Votación",
                   "options": [{"label": "Mamá"}, {"label": "Papá"}]})
turnos = create({"type": "turnos", "title": "🧪 Turnos",
                 "options": [{"label": "17:00–17:15", "max_people": 1}, {"label": "17:15–17:30", "max_people": 2}]})
traer = create({"type": "traer", "title": "🧪 Traer", "options": [{"label": "Tarta"}, {"label": "Fruta"}]})
st = state()
check("all 5 types listed", {a["type"] for a in st["activities"] if a["id"] in created} ==
      {"lista", "equipos", "votacion", "turnos", "traer"})
check("accents round-trip", activity(votacion)["options"][0]["label"] == "Mamá")

# ---------------------------------------------------------------- lista
check("lista Ana", join(lista, "Ana")[0] == 200)
s, d = join(lista, "  ANA ")
check("lista same name (case-insensitive) -> 409", s == 409, d)
check("lista Bea", join(lista, "Bea")[0] == 200)
s, d = join(lista, "Carlos")
check("lista full -> 409", s == 409 and d["error"] == "Esta actividad está completa", d)

# ---------------------------------------------------------------- equipos
azul, rojo = [o["id"] for o in activity(equipos)["options"]]
check("Ana joins Azul", join(equipos, "Ana", azul)[0] == 200)
s, d = join(equipos, "ana", rojo)
check("switch asks confirmation", s == 200 and d.get("confirm", "").startswith("Ya estás en Equipo Azul"), d)
s, d = join(equipos, "ana", rojo, move=True)
check("switch with confirmation", s == 200 and d["ok"], d)
a = activity(equipos)
check("Ana only in Rojo", [len(o["signups"]) for o in a["options"]] == [0, 1])
s, d = join(equipos, "Ana", rojo)
check("same team again -> 409", s == 409, d)
check("Bea joins Azul", join(equipos, "Bea", azul)[0] == 200)
check("Carlos joins Azul", join(equipos, "Carlos", azul)[0] == 200)
s, d = join(equipos, "Dani", azul)
check("team full -> 'Este equipo está completo'", s == 409 and d["error"] == "Este equipo está completo", d)
s, d = join(equipos, "Ana", azul, move=True)
check("move into full team -> 409", s == 409 and d["error"] == "Este equipo está completo", d)
s, d = join(equipos, "Dani", auto=True)
check("auto-pick -> Rojo (fewest, Azul full)", s == 200 and "Equipo Rojo" in d["message"], d)
s, d = join(equipos, "Eva", auto=True)
check("auto-pick when all full -> 409", s == 409, d)
expect("balance teams", "POST", f"/api/activities/{equipos}/balance")
sizes = sorted(len(o["signups"]) for o in activity(equipos)["options"])
check("balanced sizes", sizes == [2, 2], sizes)
names = sorted(s["name"].lower() for s in activity(equipos)["signups"])
check("balance keeps everyone once", names == ["ana", "bea", "carlos", "dani"], names)
expect("balance on non-team -> 400", "POST", f"/api/activities/{votacion}/balance", status=400)

# ---------------------------------------------------------------- votación
mama, papa = [o["id"] for o in activity(votacion)["options"]]
check("vote Mamá", join(votacion, "Ana", mama)[0] == 200)
check("change vote to Papá", join(votacion, "ANA", papa)[0] == 200)
check("one vote per name", [len(o["signups"]) for o in activity(votacion)["options"]] == [0, 1])
s, d = join(votacion, "Ana", azul)
check("option of other activity -> 400", s == 400, d)

# ---------------------------------------------------------------- turnos
slot1, slot2 = [o["id"] for o in activity(turnos)["options"]]
check("take slot", join(turnos, "Ana", slot1)[0] == 200)
s, d = join(turnos, "Bea", slot1)
check("slot taken -> 'Este turno ya está ocupado'", s == 409 and d["error"] == "Este turno ya está ocupado", d)
check("slot2 #1", join(turnos, "Bea", slot2)[0] == 200)
check("slot2 #2", join(turnos, "Carlos", slot2)[0] == 200)
s, d = join(turnos, "Dani", slot2)
check("slot2 full -> 409", s == 409 and d["error"] == "Este turno está completo", d)

# ---------------------------------------------------------------- traer
tarta, fruta = [o["id"] for o in activity(traer)["options"]]
check("claim Tarta", join(traer, "Ana", tarta)[0] == 200)
s, d = join(traer, "Bea", tarta)
check("double claim -> 409", s == 409 and d["error"] == "Ya lo trae otra persona 🙂", d)
sid = activity(traer)["options"][0]["signups"][0]["id"]
expect("release Tarta", "DELETE", f"/api/signups/{sid}")
check("Bea claims Tarta after release", join(traer, "Bea", tarta)[0] == 200)
check("Ana claims Fruta too", join(traer, "Ana", fruta)[0] == 200)

# ---------------------------------------------------------------- edit
a = activity(votacion)
expect("edit: rename, drop Mamá, add Agua", "PUT", f"/api/activities/{votacion}", {
    "type": "votacion", "title": "🧪 Votación editada",
    "options": [{"id": papa, "label": "Papá"}, {"label": "Agua"}]})
a = activity(votacion)
check("edit applied", a["title"] == "🧪 Votación editada" and [o["label"] for o in a["options"]] == ["Papá", "Agua"])
check("vote kept on kept option", len(a["options"][0]["signups"]) == 1)
expect("edit with foreign option id -> 400", "PUT", f"/api/activities/{votacion}", {
    "type": "votacion", "title": "X", "options": [{"id": tarta, "label": "x"}, {"label": "y"}]}, status=400)
expect("change type with signups -> 400", "PUT", f"/api/activities/{votacion}", {
    "type": "lista", "title": "X"}, status=400)

# ---------------------------------------------------------------- RSVP
if DO_RSVP:
    who = f"Smoke Test {int(time.time())}"  # unique per run, so the test can be repeated
    before = state()["totals"]
    expect("rsvp create", "POST", "/api/rsvp",
           {"name": who, "adults": 2, "kids": 1, "status": "si", "message": "¡Feliz cumple!"})
    t = state()["totals"]
    check("totals +2 adults +1 kid", (t["adults"] - before["adults"], t["kids"] - before["kids"]) == (2, 1), t)
    d = expect("rsvp update same name (case-insensitive)", "POST", "/api/rsvp",
               {"name": who.upper(), "adults": 1, "kids": 0, "status": "tal_vez"})
    check("rsvp marked as update", d["updated"] is True)
    st = state()
    t = st["totals"]
    check("totals updated", (t["adults"] - before["adults"], t["kids"] - before["kids"]) == (1, 0), t)
    check("one row for the name", sum(1 for r in st["rsvps"] if r["name"].lower() == who.lower()) == 1)
    expect("rsvp bad status -> 400", "POST", "/api/rsvp", {"name": "X", "status": "quizás"}, status=400)

# ---------------------------------------------------------------- delete
for aid in list(created):
    expect(f"delete activity {aid}", "DELETE", f"/api/activities/{aid}")
    created.remove(aid)
check("test activities gone", not any(a["title"].startswith("🧪") for a in state()["activities"]))

print(f"\nTodo bien: {passed} comprobaciones ✔")
