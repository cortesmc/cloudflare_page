"""HTTP API for Joaquín's birthday site (Cloudflare Python Worker + D1).

Only /api/* reaches this code (see run_worker_first in wrangler.jsonc); everything
else is served from public/ by Workers Static Assets.

Routes
  GET    /api/state                       everything the page needs (one D1 batch)
  POST   /api/rsvp                        create/update RSVP by name (case-insensitive)
  POST   /api/activities                  create activity (+ options)
  PUT    /api/activities/<id>             edit activity (+ options)
  DELETE /api/activities/<id>             delete activity
  POST   /api/activities/<id>/join        sign up / join team / vote / take slot / claim item
  POST   /api/activities/<id>/balance     reshuffle teams evenly
  DELETE /api/signups/<id>                leave / unvote / release item
"""

import hmac
import json
import random
import re
import traceback
from urllib.parse import unquote, urlparse

from workers import Response, WorkerEntrypoint

import logic
from logic import ValidationError

MAX_BODY = 20_000

ACTIVITY_COLS = ("id, type, title, emoji, description, time_text, location, max_people, "
                 "sort_order, created_by, updated_at")


# ---------------------------------------------------------------- helpers

def json_response(data, status=200):
    return Response(
        json.dumps(data, ensure_ascii=False),
        status=status,
        headers={
            "content-type": "application/json; charset=utf-8",
            "cache-control": "no-store",
            "x-content-type-options": "nosniff",
        },
    )


# The `workers` SDK wraps env.DB: it converts arguments (None -> null) and returns
# results as Python dicts/lists, so a D1 result looks like {"results": [...], "meta": {...}}.

def rows(result):
    """D1 result -> list of row dicts."""
    return list(result["results"] or [])


def changes(result):
    return int(result["meta"]["changes"])


def is_unique_error(exc):
    return "UNIQUE constraint failed" in str(exc)


def env_text(env, key, default=""):
    value = getattr(env, key, None)
    if value is None:
        return default
    value = str(value)
    return default if value in ("", "undefined", "null") else value


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        try:
            return await self.route(request)
        except ValidationError as e:
            return json_response({"error": e.message, "code": e.code}, e.status)
        except Exception as e:  # log for `wrangler tail`, friendly message for guests
            print("ERROR", type(e).__name__, str(e), traceback.format_exc())
            return json_response({"error": "Ups, algo ha fallado. Inténtalo de nuevo en un momento."}, 500)

    # ------------------------------------------------------------ routing

    async def route(self, request):
        method = request.method
        path = urlparse(str(request.url)).path.rstrip("/")

        if not self.authorized(request):
            return json_response({"error": "Código de la fiesta incorrecto.", "code": "bad_code"}, 401)

        if path == "/api/state" and method == "GET":
            return json_response(await self.state())
        if path == "/api/rsvp" and method == "POST":
            return json_response(await self.save_rsvp(await self.body(request)))
        if path == "/api/activities" and method == "POST":
            return json_response(await self.create_activity(await self.body(request)))

        m = re.fullmatch(r"/api/activities/(\d{1,12})", path)
        if m:
            aid = int(m.group(1))
            if method == "PUT":
                return json_response(await self.update_activity(aid, await self.body(request)))
            if method == "DELETE":
                return json_response(await self.delete_activity(aid))

        m = re.fullmatch(r"/api/activities/(\d{1,12})/(join|balance)", path)
        if m and method == "POST":
            aid = int(m.group(1))
            if m.group(2) == "join":
                return json_response(await self.join(aid, await self.body(request)))
            return json_response(await self.balance(aid))

        m = re.fullmatch(r"/api/signups/(\d{1,12})", path)
        if m and method == "DELETE":
            return json_response(await self.leave(int(m.group(1))))

        return json_response({"error": "No encontrado.", "code": "not_found"}, 404)

    def authorized(self, request):
        expected = env_text(self.env, "PARTY_CODE")
        if not expected:
            return True  # no secret set -> open site
        sent = request.headers.get("x-party-code") or ""
        sent = unquote(str(sent)).strip()
        return hmac.compare_digest(sent.casefold().encode(), expected.strip().casefold().encode())

    async def body(self, request):
        text = await request.text()
        if len(text) > MAX_BODY:
            raise ValidationError("Demasiados datos.")
        try:
            data = json.loads(text or "{}")
        except ValueError:
            raise ValidationError("Datos no válidos.")
        if not isinstance(data, dict):
            raise ValidationError("Datos no válidos.")
        return data

    @property
    def db(self):
        return self.env.DB

    def q(self, sql, *args):
        stmt = self.db.prepare(sql)
        return stmt.bind(*args) if args else stmt

    async def batch(self, stmts):
        return list(await self.db.batch(stmts))

    # ------------------------------------------------------------ state

    def party_info(self):
        map_url = env_text(self.env, "PARTY_MAP_URL")
        if not map_url.startswith("https://"):
            map_url = ""
        return {
            "date_text": env_text(self.env, "PARTY_DATE_TEXT", "Sábado XX de XXXX"),
            "time_text": env_text(self.env, "PARTY_TIME_TEXT", "17:00"),
            "start_iso": env_text(self.env, "PARTY_START_ISO"),
            "place": env_text(self.env, "PARTY_PLACE", "Lugar por confirmar"),
            "address": env_text(self.env, "PARTY_ADDRESS", "Dirección por confirmar"),
            "map_url": map_url,
            "welcome": env_text(self.env, "PARTY_WELCOME", "¡Te esperamos!"),
        }

    async def state(self):
        stmts = [
            self.q(f"SELECT {ACTIVITY_COLS} FROM activities ORDER BY sort_order, id"),
            self.q("SELECT id, activity_id, label, color, max_people, sort_order FROM options "
                   "ORDER BY activity_id, sort_order, id"),
            self.q("SELECT id, activity_id, option_id, name FROM signups ORDER BY id"),
            self.q("SELECT name, adults, kids, status, message, updated_at FROM rsvps ORDER BY updated_at DESC, id DESC"),
            self.q("SELECT value FROM meta WHERE key = 'seeded'"),
        ]
        res = await self.batch(stmts)
        activities = rows(res[0])
        if not rows(res[4]):
            await self.seed(empty=not activities)
            res = await self.batch(stmts)
            activities = rows(res[0])

        rsvps = rows(res[3])
        return {
            "info": self.party_info(),
            "activities": logic.build_state(activities, rows(res[1]), rows(res[2])),
            "rsvps": [{k: r[k] for k in ("name", "adults", "kids", "status")} for r in rsvps],
            "totals": logic.rsvp_totals(rsvps),
            "messages": [{"name": r["name"], "message": r["message"], "status": r["status"]}
                         for r in rsvps if r["message"]],
        }

    async def seed(self, empty):
        """Insert the example activities once, only if the database is empty.

        The meta row is inserted first in the same transaction: if two requests race,
        the second fails on the PRIMARY KEY and its whole batch is rolled back.
        """
        stmts = [self.q("INSERT INTO meta (key, value) VALUES ('seeded', datetime('now'))")]
        if empty:
            for i, act in enumerate(logic.seed_activities()):
                stmts += self.insert_activity_stmts(act, sort_order=i + 1)
        try:
            await self.batch(stmts)
        except Exception as e:
            if not is_unique_error(e):
                raise

    # ------------------------------------------------------------ RSVP

    async def save_rsvp(self, data):
        r = logic.validate_rsvp(data)
        existing = rows(await self.q("SELECT id FROM rsvps WHERE name_key = ?", r["name_key"]).run())
        await self.q(
            "INSERT INTO rsvps (name, name_key, adults, kids, status, message, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, datetime('now')) "
            "ON CONFLICT(name_key) DO UPDATE SET name = excluded.name, adults = excluded.adults, "
            "kids = excluded.kids, status = excluded.status, message = excluded.message, "
            "updated_at = excluded.updated_at",
            r["name"], r["name_key"], r["adults"], r["kids"], r["status"], r["message"],
        ).run()
        return {"ok": True, "updated": bool(existing)}

    # ------------------------------------------------------------ activities CRUD

    def insert_activity_stmts(self, a, sort_order=None):
        if sort_order is None:
            order_sql, order_args = "(SELECT COALESCE(MAX(sort_order), 0) + 1 FROM activities)", ()
        else:
            order_sql, order_args = "?", (sort_order,)
        stmts = [self.q(
            "INSERT INTO activities (type, title, emoji, description, time_text, location, max_people, "
            f"sort_order, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, {order_sql}, ?)",
            a["type"], a["title"], a["emoji"], a["description"], a["time_text"], a["location"],
            a["max_people"], *order_args, a["created_by"],
        )]
        # Inside one batch (= one transaction) the new activity is the one with the highest id.
        for o in a["options"]:
            stmts.append(self.q(
                "INSERT INTO options (activity_id, label, color, max_people, sort_order) "
                "VALUES ((SELECT MAX(id) FROM activities), ?, ?, ?, ?)",
                o["label"], o["color"], o["max_people"], o["sort_order"],
            ))
        return stmts

    async def create_activity(self, data):
        a = logic.validate_activity(data)
        res = await self.batch(self.insert_activity_stmts(a))
        return {"ok": True, "id": int(res[0]["meta"]["last_row_id"])}

    async def get_activity(self, aid):
        found = rows(await self.q(f"SELECT {ACTIVITY_COLS} FROM activities WHERE id = ?", aid).run())
        if not found:
            raise ValidationError("Esta actividad ya no existe.", 404, "not_found")
        return found[0]

    async def get_options(self, aid):
        return rows(await self.q(
            "SELECT id, label, color, max_people FROM options WHERE activity_id = ? ORDER BY sort_order, id",
            aid).run())

    async def update_activity(self, aid, data):
        current = await self.get_activity(aid)
        a = logic.validate_activity(data)
        old_options = await self.get_options(aid)
        logic.check_option_ids(a["options"], [o["id"] for o in old_options])

        if a["type"] != current["type"]:
            n = rows(await self.q("SELECT COUNT(*) AS n FROM signups WHERE activity_id = ?", aid).run())[0]["n"]
            if n:
                raise ValidationError("No se puede cambiar el tipo cuando ya hay gente apuntada.")

        stmts = [self.q(
            "UPDATE activities SET type = ?, title = ?, emoji = ?, description = ?, time_text = ?, "
            "location = ?, max_people = ?, updated_at = datetime('now') WHERE id = ?",
            a["type"], a["title"], a["emoji"], a["description"], a["time_text"], a["location"],
            a["max_people"], aid,
        )]
        kept = {o["id"] for o in a["options"] if "id" in o}
        for old in old_options:
            if old["id"] not in kept:
                stmts.append(self.q("DELETE FROM signups WHERE activity_id = ? AND option_id = ?", aid, old["id"]))
                stmts.append(self.q("DELETE FROM options WHERE id = ? AND activity_id = ?", old["id"], aid))
        for o in a["options"]:
            if "id" in o:
                stmts.append(self.q(
                    "UPDATE options SET label = ?, color = ?, max_people = ?, sort_order = ? "
                    "WHERE id = ? AND activity_id = ?",
                    o["label"], o["color"], o["max_people"], o["sort_order"], o["id"], aid))
            else:
                stmts.append(self.q(
                    "INSERT INTO options (activity_id, label, color, max_people, sort_order) VALUES (?, ?, ?, ?, ?)",
                    aid, o["label"], o["color"], o["max_people"], o["sort_order"]))
        await self.batch(stmts)
        return {"ok": True}

    async def delete_activity(self, aid):
        await self.batch([
            self.q("DELETE FROM signups WHERE activity_id = ?", aid),
            self.q("DELETE FROM options WHERE activity_id = ?", aid),
            self.q("DELETE FROM activities WHERE id = ?", aid),
        ])
        return {"ok": True}

    # ------------------------------------------------------------ sign-ups

    async def join(self, aid, data):
        act = await self.get_activity(aid)
        atype = act["type"]
        name = logic.clean_name(data.get("name"))
        key = logic.name_key(name)
        options = await self.get_options(aid)
        by_id = {o["id"]: o for o in options}

        if atype == "lista":
            return await self.insert_signup(act, 0, act["max_people"], name, key)

        if atype == "equipos" and data.get("auto"):
            return await self.auto_team(act, options, name, key)

        option_id = logic.clean_id(data.get("option_id"), "Opción")
        opt = by_id.get(option_id)
        if opt is None:
            raise ValidationError("Esa opción no pertenece a esta actividad.")

        if atype == "votacion":
            await self.q(
                "INSERT INTO signups (activity_id, option_id, name, name_key, uniq_key) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(uniq_key) DO UPDATE SET option_id = excluded.option_id, name = excluded.name",
                aid, option_id, name, key, logic.uniq_key(atype, aid, option_id, key)).run()
            return {"ok": True, "message": f"¡Voto guardado: {opt['label']}!"}

        if atype == "equipos":
            existing = rows(await self.q(
                "SELECT id, option_id FROM signups WHERE uniq_key = ?",
                logic.uniq_key(atype, aid, option_id, key)).run())
            if existing:
                return await self.move_team(act, existing[0], opt, by_id, name, bool(data.get("move")))
            return await self.insert_signup(act, option_id, opt["max_people"], name, key,
                                            ok_message=f"¡Estás en {opt['label']}!")

        if atype == "turnos":
            return await self.insert_signup(act, option_id, opt["max_people"], name, key,
                                            ok_message=f"Turno reservado: {opt['label']}")

        if atype == "traer":
            return await self.insert_signup(act, option_id, 1, name, key,
                                            ok_message=f"¡Gracias! Traes: {opt['label']}")

        raise ValidationError("Tipo de actividad no válido.")

    async def insert_signup(self, act, option_id, max_people, name, key, ok_message="¡Apuntado/a!"):
        """Insert only if there is room: the capacity check and the insert are one statement."""
        atype, aid = act["type"], act["id"]
        try:
            res = await self.q(
                "INSERT INTO signups (activity_id, option_id, name, name_key, uniq_key) "
                "SELECT ?, ?, ?, ?, ? WHERE ? = 0 OR "
                "(SELECT COUNT(*) FROM signups WHERE activity_id = ? AND option_id = ?) < ?",
                aid, option_id, name, key, logic.uniq_key(atype, aid, option_id, key),
                max_people, aid, option_id, max_people).run()
        except Exception as e:
            if not is_unique_error(e):
                raise
            messages = {
                "lista": "Ya estás apuntado/a 🙂",
                "equipos": "Ya estás en un equipo de esta actividad.",
                "turnos": "Ya tienes este turno 🙂",
                "traer": "Ya lo trae otra persona 🙂",
            }
            raise ValidationError(messages.get(atype, "Ya estás apuntado/a."), 409, "duplicate")
        if changes(res) == 0:
            raise ValidationError(logic.full_message(atype, max_people), 409, "full")
        return {"ok": True, "message": ok_message}

    async def move_team(self, act, existing, opt, by_id, name, confirmed):
        if existing["option_id"] == opt["id"]:
            raise ValidationError(f"Ya estás en {opt['label']} 🙂", 409, "already")
        current = by_id.get(existing["option_id"], {"label": "otro equipo"})
        if not confirmed:
            return {
                "ok": False,
                "confirm": f"Ya estás en {current['label']}. ¿Cambiar a {opt['label']}?",
                "option_id": opt["id"],
            }
        res = await self.q(
            "UPDATE signups SET option_id = ?, name = ? WHERE id = ? AND "
            "(? = 0 OR (SELECT COUNT(*) FROM signups WHERE activity_id = ? AND option_id = ?) < ?)",
            opt["id"], name, existing["id"], opt["max_people"], act["id"], opt["id"], opt["max_people"]).run()
        if changes(res) == 0:
            raise ValidationError(logic.full_message("equipos"), 409, "full")
        return {"ok": True, "message": f"¡Cambiado a {opt['label']}!"}

    async def auto_team(self, act, options, name, key):
        aid = act["id"]
        signups = rows(await self.q("SELECT id, option_id, name_key FROM signups WHERE activity_id = ?", aid).run())
        mine = next((s for s in signups if s["name_key"] == key), None)
        counts = {}
        for s in signups:
            if s is not mine:
                counts[s["option_id"]] = counts.get(s["option_id"], 0) + 1
        team_id = logic.pick_team(options, counts, rng=random.SystemRandom())
        if team_id is None:
            raise ValidationError("Todos los equipos están completos.", 409, "full")
        opt = next(o for o in options if o["id"] == team_id)
        if mine:
            if mine["option_id"] == team_id:
                return {"ok": True, "message": f"Te quedas en {opt['label']} 👍"}
            by_id = {o["id"]: o for o in options}
            return await self.move_team(act, mine, opt, by_id, name, confirmed=False)
        return await self.insert_signup(act, team_id, opt["max_people"], name, key,
                                        ok_message=f"🎲 ¡Te ha tocado {opt['label']}!")

    async def balance(self, aid):
        act = await self.get_activity(aid)
        if act["type"] != "equipos":
            raise ValidationError("Solo se pueden equilibrar actividades por equipos.")
        teams = await self.get_options(aid)
        players = [s["id"] for s in rows(await self.q(
            "SELECT id FROM signups WHERE activity_id = ?", aid).run())]
        if not players:
            raise ValidationError("Todavía no hay nadie apuntado.")
        plan = logic.balance_teams(players, teams, rng=random.SystemRandom())
        await self.batch([
            self.q("UPDATE signups SET option_id = ? WHERE id = ? AND activity_id = ?", team_id, sid, aid)
            for sid, team_id in plan.items()
        ])
        return {"ok": True, "message": "¡Equipos equilibrados! 🎲"}

    async def leave(self, sid):
        await self.q("DELETE FROM signups WHERE id = ?", sid).run()
        return {"ok": True}
