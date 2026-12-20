"""End-to-end smoke test of the API (standard library only).

Usage:
  uv run python tests/smoke_api.py http://localhost:8787 prueba admin
  uv run python tests/smoke_api.py https://joaquin-cumple.<you>.workers.dev <code> <admin code> --no-rsvp

It creates its own "🧪" activities and deletes them at the end. --no-rsvp skips the RSVP
and party-text checks, which write to shared data (use it on the live site).
Not collected by pytest (file name does not start with test_).
"""

import json
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
BASE = ARGS[0].rstrip("/") if len(ARGS) > 0 else "http://localhost:8787"
CODE = ARGS[1] if len(ARGS) > 1 else "prueba"
ADMIN = ARGS[2] if len(ARGS) > 2 else "admin"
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
    d = expect(f"create {body['type']}", "POST", "/api/activities", body, code=ADMIN)
    created.append(d["id"])
    return d["id"]


def cleanup():
    for aid in created:
        call("DELETE", f"/api/activities/{aid}", code=ADMIN)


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
check("guest role", st["role"] == "guest" and st["admin_enabled"] is True, st.get("role"))
check("admin role", call("GET", "/api/state", code=ADMIN)[1]["role"] == "admin")
titles = {a["title"] for a in st["activities"]}
check("party activities seeded", {"Partido Padres e Hijos", "Búsqueda del tesoro", "Partido de Vóley mixto",
                                  "Campeonato de Futbolín", "Desafíos de Ping-pong"} <= titles, titles)

# ---------------------------------------------------------------- guests cannot manage
expect("guest create -> 403", "POST", "/api/activities", {"type": "lista", "title": "X"}, status=403)
some = st["activities"][0]["id"]
expect("guest delete activity -> 403", "DELETE", f"/api/activities/{some}", status=403)
expect("guest edit activity -> 403", "PUT", f"/api/activities/{some}", {"type": "lista", "title": "X"}, status=403)
expect("guest announcement -> 403", "POST", "/api/announcements", {"text": "x"}, status=403)
expect("guest settings -> 403", "PUT", "/api/settings", {"place": "x"}, status=403)

# ---------------------------------------------------------------- validation
expect("bad type -> 400", "POST", "/api/activities", {"type": "fiesta", "title": "X"}, status=400, code=ADMIN)
expect("long title -> 400", "POST", "/api/activities", {"type": "lista", "title": "x" * 200}, status=400, code=ADMIN)
expect("1 team -> 400", "POST", "/api/activities",
       {"type": "equipos", "title": "X", "options": [{"label": "A"}]}, status=400, code=ADMIN)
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
torneo = create({"type": "torneo", "title": "🧪 Torneo", "options": [{"label": "Niños"}, {"label": "Mayores", "max_people": 2}]})
retos = create({"type": "retos", "title": "🧪 Retos"})
mixto = create({"type": "equipos", "title": "🧪 Mixto", "groups": "Jóvenes, Mayores",
                "options": [{"label": "Sol"}, {"label": "Luna"}]})
st = state()
check("all 7 types listed", {a["type"] for a in st["activities"] if a["id"] in created} ==
      {"lista", "equipos", "votacion", "turnos", "traer", "torneo", "retos"})
expect("old tesoro type -> 400", "POST", "/api/activities", {"type": "tesoro", "title": "X"}, status=400, code=ADMIN)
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
expect("guest balance -> 403", "POST", f"/api/activities/{equipos}/balance", status=403)
expect("balance teams", "POST", f"/api/activities/{equipos}/balance", code=ADMIN)
sizes = sorted(len(o["signups"]) for o in activity(equipos)["options"])
check("balanced sizes", sizes == [2, 2], sizes)
names = sorted(s["name"].lower() for s in activity(equipos)["signups"])
check("balance keeps everyone once", names == ["ana", "bea", "carlos", "dani"], names)
expect("balance on non-team -> 400", "POST", f"/api/activities/{votacion}/balance", status=400, code=ADMIN)

# ---------------------------------------------------------------- equipos mixtos
sol, luna = [o["id"] for o in activity(mixto)["options"]]
s, d = join(mixto, "Ana", sol)
check("mixed team needs a group -> 400", s == 400, d)
check("Ana (Jóvenes) -> Sol", join(mixto, "Ana", sol, group="jóvenes")[0] == 200)
check("Bea (Jóvenes) auto", join(mixto, "Bea", auto=True, group="Jóvenes")[0] == 200)
check("Carlos (Mayores) -> Sol", join(mixto, "Carlos", sol, group="Mayores")[0] == 200)
check("Dani (Mayores) -> Sol", join(mixto, "Dani", sol, group="Mayores")[0] == 200)
a = activity(mixto)
check("auto put the 2nd young player in Luna", [s["option_id"] for s in a["signups"] if s["name"] == "Bea"] == [luna])
check("group stored", {s["name"]: s["group"] for s in a["signups"]}["Ana"] == "Jóvenes")
expect("balance mixed", "POST", f"/api/activities/{mixto}/balance", code=ADMIN)
a = activity(mixto)
mix = sorted((o["label"], sorted(s["group"] for s in o["signups"])) for o in a["options"])
check("each team gets 1 young + 1 older", all(g == ["Jóvenes", "Mayores"] for _, g in mix), mix)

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
expect("guest cannot release someone else's -> 403", "DELETE", f"/api/signups/{sid}", {"name": "Bea"}, status=403)
expect("release own Tarta", "DELETE", f"/api/signups/{sid}", {"name": "ana"})
check("Bea claims Tarta after release", join(traer, "Bea", tarta)[0] == 200)
check("Ana claims Fruta too", join(traer, "Ana", fruta)[0] == 200)
sid = activity(traer)["options"][0]["signups"][0]["id"]
expect("admin removes anyone", "DELETE", f"/api/signups/{sid}", code=ADMIN)

# ---------------------------------------------------------------- admin adds and edits people
d = call("POST", f"/api/activities/{lista}/join", {"name": "Zoe"}, code=ADMIN)
check("admin adds to full list -> 409", d[0] == 409, d)
sid = activity(lista)["signups"][0]["id"]
expect("guest cannot edit a person -> 403", "PUT", f"/api/signups/{sid}", {"name": "X"}, status=403)
expect("admin renames in list", "PUT", f"/api/signups/{sid}", {"name": "Ana María"}, code=ADMIN)
check("renamed", activity(lista)["signups"][0]["name"] == "Ana María")
other = activity(lista)["signups"][1]["id"]
expect("rename to someone already there -> 409", "PUT", f"/api/signups/{other}", {"name": "ana maría"},
       status=409, code=ADMIN)

a = activity(equipos)
azul_ids = next(o for o in a["options"] if o["id"] == azul)
rojo_ids = next(o for o in a["options"] if o["id"] == rojo)
mover = azul_ids["signups"][0]
expect("move into full team -> 409", "PUT", f"/api/signups/{mover['id']}", {"option_id": rojo}, status=409, code=ADMIN)
expect("admin removes one from Rojo", "DELETE", f"/api/signups/{rojo_ids['signups'][0]['id']}", code=ADMIN)
expect("admin moves player to Rojo", "PUT", f"/api/signups/{mover['id']}", {"option_id": rojo}, code=ADMIN)
check("moved", any(s["id"] == mover["id"] and s["option_id"] == rojo for s in activity(equipos)["signups"]))
expect("move to other activity's option -> 400", "PUT", f"/api/signups/{mover['id']}", {"option_id": tarta},
       status=400, code=ADMIN)
expect("admin adds Zoe to Azul", "POST", f"/api/activities/{equipos}/join", {"name": "Zoe", "option_id": azul}, code=ADMIN)

slot_person = activity(turnos)["options"][1]["signups"][0]
expect("move into taken slot -> 409", "PUT", f"/api/signups/{slot_person['id']}", {"option_id": slot1},
       status=409, code=ADMIN)

# ---------------------------------------------------------------- torneo
ninos, mayores = [o["id"] for o in activity(torneo)["options"]]
for n in ("Ana", "Bea", "Carlos"):
    check(f"{n} -> Niños", join(torneo, n, ninos)[0] == 200)
s, d = join(torneo, "Ana", mayores)
check("one category per person -> 409", s == 409, d)
check("Mayores #1", join(torneo, "Dani", mayores)[0] == 200)
check("Mayores #2", join(torneo, "Eva", mayores)[0] == 200)
s, d = join(torneo, "Fede", mayores)
check("category full -> 409", s == 409 and d["error"] == "Esta categoría está completa", d)
expect("guest draw -> 403", "POST", f"/api/activities/{torneo}/draw", {"option_id": ninos}, status=403)
expect("draw Niños", "POST", f"/api/activities/{torneo}/draw", {"option_id": ninos}, code=ADMIN)
ms = [m for m in activity(torneo)["matches"] if m["option_id"] == ninos]
check("3 players -> 2 semis + final", sorted(m["round"] for m in ms) == [1, 1, 2], ms)
bye = next(m for m in ms if m["round"] == 1 and not m["p2"])
real = next(m for m in ms if m["round"] == 1 and m["p2"])
final = next(m for m in ms if m["round"] == 2)
check("bye advanced to final", bye["winner"] == 1 and bye["p1"] in (final["p1"], final["p2"]), ms)
s, d = call("POST", f"/api/matches/{final['id']}/result", {"winner": 1})
check("final not ready -> 400", s == 400, d)
expect("semi result", "POST", f"/api/matches/{real['id']}/result", {"winner": 2})
expect("guest cannot change result -> 403", "POST", f"/api/matches/{real['id']}/result", {"winner": 1}, status=403)
final = next(m for m in activity(torneo)["matches"] if m["id"] == final["id"])
check("winner advanced", real["p2"] in (final["p1"], final["p2"]), final)
d = expect("final result", "POST", f"/api/matches/{final['id']}/result", {"winner": 1})
check("champion message", "campeonato" in d["message"], d)
expect("undo semi blocked by final", "POST", f"/api/matches/{real['id']}/result", {"winner": 0}, status=400, code=ADMIN)
expect("admin undoes final", "POST", f"/api/matches/{final['id']}/result", {"winner": 0}, code=ADMIN)
expect("admin undoes semi", "POST", f"/api/matches/{real['id']}/result", {"winner": 0}, code=ADMIN)
final = next(m for m in activity(torneo)["matches"] if m["id"] == final["id"])
check("undo clears the advanced player", real["p2"] not in (final["p1"], final["p2"]), final)
expect("redraw", "POST", f"/api/activities/{torneo}/draw", {"option_id": ninos}, code=ADMIN)
ana_sid = next(x["id"] for x in activity(torneo)["signups"] if x["name"] == "Ana")
expect("admin renames a player", "PUT", f"/api/signups/{ana_sid}", {"name": "Ana y Luis"}, code=ADMIN)
names_in_bracket = {p for m in activity(torneo)["matches"] for p in (m["p1"], m["p2"])}
check("bracket uses the new name", "Ana y Luis" in names_in_bracket and "Ana" not in names_in_bracket, names_in_bracket)
expect("admin moves player to Mayores (full) -> 409", "PUT", f"/api/signups/{ana_sid}", {"option_id": mayores},
       status=409, code=ADMIN)
check("redraw replaces matches", len([m for m in activity(torneo)["matches"] if m["option_id"] == ninos]) == 3)

# ---------------------------------------------------------------- retos
for n in ("Ana", "Bea", "Carlos"):
    check(f"{n} joins retos", join(retos, n)[0] == 200)
s, d = call("POST", f"/api/activities/{retos}/challenge", {"name": "Zoe", "opponent": "Ana"})
check("must be signed up to challenge -> 400", s == 400, d)
s, d = call("POST", f"/api/activities/{retos}/challenge", {"name": "Ana", "opponent": "ana"})
check("no self challenge -> 400", s == 400, d)
expect("Ana challenges Bea", "POST", f"/api/activities/{retos}/challenge", {"name": "Ana", "opponent": "Bea"})
s, d = call("POST", f"/api/activities/{retos}/challenge", {"name": "bea", "opponent": "ANA"})
check("pending duplicate -> 409", s == 409, d)
m1 = activity(retos)["matches"][0]
expect("Bea wins", "POST", f"/api/matches/{m1['id']}/result", {"winner": 2})
expect("Carlos challenges Bea", "POST", f"/api/activities/{retos}/challenge", {"name": "Carlos", "opponent": "Bea"})
m2 = next(m for m in activity(retos)["matches"] if not m["winner"])
expect("stranger cannot cancel -> 403", "DELETE", f"/api/matches/{m2['id']}", {"name": "Ana"}, status=403)
expect("Carlos cancels his challenge", "DELETE", f"/api/matches/{m2['id']}", {"name": "carlos"})
rank = activity(retos)["ranking"]
check("ranking: Bea first", [(r["name"], r["wins"], r["losses"]) for r in rank][0] == ("Bea", 1, 0), rank)

# ---------------------------------------------------------------- edit
a = activity(votacion)
expect("edit: rename, drop Mamá, add Agua", "PUT", f"/api/activities/{votacion}", {
    "type": "votacion", "title": "🧪 Votación editada",
    "options": [{"id": papa, "label": "Papá"}, {"label": "Agua"}]}, code=ADMIN)
a = activity(votacion)
check("edit applied", a["title"] == "🧪 Votación editada" and [o["label"] for o in a["options"]] == ["Papá", "Agua"])
check("vote kept on kept option", len(a["options"][0]["signups"]) == 1)
expect("edit with foreign option id -> 400", "PUT", f"/api/activities/{votacion}", {
    "type": "votacion", "title": "X", "options": [{"id": tarta, "label": "x"}, {"label": "y"}]}, status=400, code=ADMIN)
expect("change type with signups -> 400", "PUT", f"/api/activities/{votacion}", {
    "type": "lista", "title": "X"}, status=400, code=ADMIN)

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
    rid = next(r["id"] for r in st["rsvps"] if r["name"].lower() == who.lower())
    expect("guest cannot edit a message -> 403", "PUT", f"/api/rsvps/{rid}", {"message": "x"}, status=403)
    expect("admin edits message", "PUT", f"/api/rsvps/{rid}", {"message": "¡Felicidades, Joaquín!"}, code=ADMIN)
    check("message edited", any(m["id"] == rid and m["message"] == "¡Felicidades, Joaquín!" for m in state()["messages"]))
    expect("admin clears message", "PUT", f"/api/rsvps/{rid}", {"message": ""}, code=ADMIN)
    st = state()
    check("message gone, RSVP kept", not any(m["id"] == rid for m in st["messages"]) and any(r["id"] == rid for r in st["rsvps"]))
    expect("guest delete rsvp -> 403", "DELETE", f"/api/rsvps/{rid}", status=403)
    expect("admin deletes rsvp", "DELETE", f"/api/rsvps/{rid}", code=ADMIN)
    check("rsvp gone", not any(r["id"] == rid for r in state()["rsvps"]))

    # ------------------------------------------------------------ party texts and announcements
    old_place = state()["info"]["place"]
    expect("admin edits place", "PUT", "/api/settings", {"place": "🧪 Casa de prueba"}, code=ADMIN)
    check("place changed", state()["info"]["place"] == "🧪 Casa de prueba")
    expect("bad map url -> 400", "PUT", "/api/settings", {"map_url": "http://x"}, status=400, code=ADMIN)
    expect("clear place (back to default)", "PUT", "/api/settings", {"place": ""}, code=ADMIN)
    check("place back to default", state()["info"]["place"] == old_place)
    expect("admin posts announcement", "POST", "/api/announcements", {"text": "🧪 Traed bañador"}, code=ADMIN)
    nid = next(n["id"] for n in state()["announcements"] if n["text"] == "🧪 Traed bañador")
    expect("admin edits announcement", "PUT", f"/api/announcements/{nid}", {"text": "🧪 Traed toalla"}, code=ADMIN)
    check("announcement edited", any(n["text"] == "🧪 Traed toalla" for n in state()["announcements"]))
    expect("admin deletes announcement", "DELETE", f"/api/announcements/{nid}", code=ADMIN)

# ---------------------------------------------------------------- delete
for aid in list(created):
    expect(f"delete activity {aid}", "DELETE", f"/api/activities/{aid}", code=ADMIN)
    created.remove(aid)
check("test activities gone", not any(a["title"].startswith("🧪") for a in state()["activities"]))

print(f"\nTodo bien: {passed} comprobaciones ✔")
