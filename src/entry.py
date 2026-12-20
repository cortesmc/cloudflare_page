"""HTTP API for Joaquín's birthday site (Cloudflare Python Worker + D1).

Only /api/* reaches this code (see run_worker_first in wrangler.jsonc); everything
else is served from public/ by Workers Static Assets.

Two codes: PARTY_CODE (guests) and ADMIN_CODE (admin), both sent in X-Party-Code.
Routes marked [admin] answer 403 to guests.

Routes
  GET    /api/state                       everything the page needs (one D1 batch) + the caller's role
  POST   /api/rsvp                        create/update RSVP by name (case-insensitive)
  PUT    /api/rsvps/<id>                  [admin] edit a guest's message
  DELETE /api/rsvps/<id>                  [admin] delete an RSVP
  PUT    /api/settings                    [admin] edit the party texts (welcome, date, place...)
  POST   /api/announcements               [admin] new announcement
  PUT    /api/announcements/<id>          [admin] edit announcement
  DELETE /api/announcements/<id>          [admin] delete announcement
  POST   /api/activities                  [admin] create activity (+ options)
  PUT    /api/activities/<id>             [admin] edit activity (+ options)
  DELETE /api/activities/<id>             [admin] delete activity
  POST   /api/activities/<id>/join        sign up / join team / vote / take slot / claim item /
                                          enter a category (torneo); the admin uses it to add anyone
  POST   /api/activities/<id>/balance     [admin] reshuffle teams evenly (mixing groups)
  POST   /api/activities/<id>/draw        [admin] draw the bracket of a torneo category
  POST   /api/activities/<id>/challenge   retos: challenge another player
  PUT    /api/signups/<id>                [admin] rename a person or move them (team, slot, category...)
  DELETE /api/signups/<id>                leave / unvote / release item (your own name, or admin)
  POST   /api/matches/<id>/result         set the winner (anyone, once; changing it: admin)
  DELETE /api/matches/<id>                retos: cancel a challenge (its players, or admin)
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
                 "mix_groups, sort_order, created_by, updated_at")

SCHEMA_READY = False  # per isolate: the v2 migration check ran

# The first version's tables had a CHECK on activities.type and no mix_groups / grp columns.
# SQLite cannot change a CHECK, so the three tables are rebuilt with their data. Children are
# dropped before the parent so no ON DELETE CASCADE fires, and renaming activities_v2 updates
# the REFERENCES clauses of options_v2 / signups_v2. One batch = one transaction; the meta
# row goes first so a second, racing migration fails on its PRIMARY KEY and rolls back.
MIGRATE_V2 = [
    "INSERT INTO meta (key, value) VALUES ('schema_v2', datetime('now'))",
    """CREATE TABLE activities_v2 (
      id INTEGER PRIMARY KEY, type TEXT NOT NULL, title TEXT NOT NULL, emoji TEXT NOT NULL DEFAULT '',
      description TEXT NOT NULL DEFAULT '', time_text TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '',
      max_people INTEGER NOT NULL DEFAULT 0, mix_groups TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0,
      created_by TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP) STRICT""",
    """INSERT INTO activities_v2 (id, type, title, emoji, description, time_text, location, max_people,
      sort_order, created_by, updated_at) SELECT id, type, title, emoji, description, time_text, location,
      max_people, sort_order, created_by, updated_at FROM activities""",
    """CREATE TABLE options_v2 (
      id INTEGER PRIMARY KEY, activity_id INTEGER NOT NULL REFERENCES activities_v2(id) ON DELETE CASCADE,
      label TEXT NOT NULL, color TEXT NOT NULL DEFAULT '', max_people INTEGER NOT NULL DEFAULT 0,
      sort_order INTEGER NOT NULL DEFAULT 0) STRICT""",
    "INSERT INTO options_v2 (id, activity_id, label, color, max_people, sort_order) "
    "SELECT id, activity_id, label, color, max_people, sort_order FROM options",
    """CREATE TABLE signups_v2 (
      id INTEGER PRIMARY KEY, activity_id INTEGER NOT NULL REFERENCES activities_v2(id) ON DELETE CASCADE,
      option_id INTEGER NOT NULL DEFAULT 0, name TEXT NOT NULL, name_key TEXT NOT NULL,
      uniq_key TEXT NOT NULL UNIQUE, grp TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP) STRICT""",
    "INSERT INTO signups_v2 (id, activity_id, option_id, name, name_key, uniq_key, created_at) "
    "SELECT id, activity_id, option_id, name, name_key, uniq_key, created_at FROM signups",
    "DROP TABLE signups",
    "DROP TABLE options",
    "DROP TABLE activities",
    "ALTER TABLE activities_v2 RENAME TO activities",
    "ALTER TABLE options_v2 RENAME TO options",
    "ALTER TABLE signups_v2 RENAME TO signups",
    "CREATE INDEX IF NOT EXISTS idx_options_activity ON options(activity_id)",
    "CREATE INDEX IF NOT EXISTS idx_signups_activity ON signups(activity_id)",
    "CREATE INDEX IF NOT EXISTS idx_signups_option ON signups(option_id)",
]

# New tables (also in schema.sql), created here too so the Worker works before schema.sql is re-run.
CREATE_NEW_TABLES = [
    """CREATE TABLE IF NOT EXISTS matches (
      id INTEGER PRIMARY KEY, activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
      option_id INTEGER NOT NULL DEFAULT 0, round INTEGER NOT NULL DEFAULT 0, slot INTEGER NOT NULL DEFAULT 0,
      p1 TEXT NOT NULL DEFAULT '', p2 TEXT NOT NULL DEFAULT '', winner INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP) STRICT""",
    "CREATE INDEX IF NOT EXISTS idx_matches_activity ON matches(activity_id)",
    """CREATE TABLE IF NOT EXISTS announcements (
      id INTEGER PRIMARY KEY, text TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP) STRICT""",
]

FORBIDDEN = "Solo el administrador puede hacer esto."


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


def codes_match(sent, expected):
    return hmac.compare_digest(sent.casefold().encode(), expected.strip().casefold().encode())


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

        self.role = self.role_for(request)
        if self.role is None:
            return json_response({"error": "Código de la fiesta incorrecto.", "code": "bad_code"}, 401)
        await self.ensure_schema()

        if path == "/api/state" and method == "GET":
            return json_response(await self.state())
        if path == "/api/rsvp" and method == "POST":
            return json_response(await self.save_rsvp(await self.body(request)))
        if path == "/api/settings" and method == "PUT":
            return json_response(await self.save_settings(await self.body(request)))
        if path == "/api/announcements" and method == "POST":
            return json_response(await self.create_announcement(await self.body(request)))
        if path == "/api/activities" and method == "POST":
            return json_response(await self.create_activity(await self.body(request)))

        m = re.fullmatch(r"/api/(activities|announcements|rsvps|signups|matches)/(\d{1,12})", path)
        if m:
            kind, rid = m.group(1), int(m.group(2))
            if kind == "activities" and method == "PUT":
                return json_response(await self.update_activity(rid, await self.body(request)))
            if kind == "announcements" and method == "PUT":
                return json_response(await self.update_announcement(rid, await self.body(request)))
            if kind == "signups" and method == "PUT":
                return json_response(await self.update_signup(rid, await self.body(request)))
            if kind == "rsvps" and method == "PUT":
                return json_response(await self.update_rsvp_message(rid, await self.body(request)))
            if method == "DELETE":
                handler = {
                    "activities": self.delete_activity, "announcements": self.delete_announcement,
                    "rsvps": self.delete_rsvp, "signups": self.leave, "matches": self.delete_match,
                }[kind]
                return json_response(await handler(rid, await self.body(request)))

        m = re.fullmatch(r"/api/activities/(\d{1,12})/(join|balance|draw|challenge)", path)
        if m and method == "POST":
            aid, action = int(m.group(1)), m.group(2)
            return json_response(await getattr(self, action)(aid, await self.body(request)))

        m = re.fullmatch(r"/api/matches/(\d{1,12})/result", path)
        if m and method == "POST":
            return json_response(await self.set_result(int(m.group(1)), await self.body(request)))

        return json_response({"error": "No encontrado.", "code": "not_found"}, 404)

    def role_for(self, request):
        """'admin', 'guest' or None (wrong code). Without PARTY_CODE the site is open to guests."""
        sent = unquote(str(request.headers.get("x-party-code") or "")).strip()
        admin = env_text(self.env, "ADMIN_CODE")
        if admin and sent and codes_match(sent, admin):
            return "admin"
        party = env_text(self.env, "PARTY_CODE")
        if not party or codes_match(sent, party):
            return "guest"
        return None

    @property
    def is_admin(self):
        return self.role == "admin"

    def require_admin(self, message=FORBIDDEN):
        if not self.is_admin:
            raise ValidationError(message, 403, "forbidden")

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

    # ------------------------------------------------------------ schema

    async def ensure_schema(self):
        """Once per isolate: upgrade a first-version database and create the new tables."""
        global SCHEMA_READY
        if SCHEMA_READY:
            return
        tables = {r["name"]: r["sql"] or "" for r in rows(await self.q(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table'").run())}
        if "activities" in tables and "mix_groups" not in tables["activities"]:
            try:
                await self.batch([self.q(sql) for sql in MIGRATE_V2])
                print("Migrated database to schema v2")
            except Exception as e:
                if not is_unique_error(e):  # another request migrated it first
                    raise
        if "matches" not in tables or "announcements" not in tables:
            await self.batch([self.q(sql) for sql in CREATE_NEW_TABLES])
        # An earlier draft had a "tesoro" type with letters to find: it is now a plain lista.
        await self.batch([
            self.q("DELETE FROM signups WHERE option_id != 0 AND activity_id IN "
                   "(SELECT id FROM activities WHERE type = 'tesoro')"),
            self.q("DELETE FROM options WHERE activity_id IN (SELECT id FROM activities WHERE type = 'tesoro')"),
            self.q("UPDATE activities SET description = ? WHERE type = 'tesoro' AND description LIKE '%márcala aquí%'",
                   next(a["description"] for a in logic.SEED_ACTIVITIES if a["title"] == "Búsqueda del tesoro")),
            self.q("UPDATE activities SET type = 'lista' WHERE type = 'tesoro'"),
        ])
        SCHEMA_READY = True

    # ------------------------------------------------------------ state

    def party_info(self, meta):
        def get(key, env_key, default=""):
            return meta.get("setting:" + key) or env_text(self.env, env_key, default)

        map_url = get("map_url", "PARTY_MAP_URL")
        if not map_url.startswith("https://"):
            map_url = ""
        return {
            "date_text": get("date_text", "PARTY_DATE_TEXT", "Sábado XX de XXXX"),
            "time_text": get("time_text", "PARTY_TIME_TEXT", "17:00"),
            "start_iso": get("start_iso", "PARTY_START_ISO"),
            "place": get("place", "PARTY_PLACE", "Lugar por confirmar"),
            "address": get("address", "PARTY_ADDRESS", "Dirección por confirmar"),
            "map_url": map_url,
            "welcome": get("welcome", "PARTY_WELCOME", "¡Te esperamos!"),
        }

    async def state(self):
        stmts = [
            self.q(f"SELECT {ACTIVITY_COLS} FROM activities ORDER BY sort_order, id"),
            self.q("SELECT id, activity_id, label, color, max_people, sort_order FROM options "
                   "ORDER BY activity_id, sort_order, id"),
            self.q("SELECT id, activity_id, option_id, name, grp FROM signups ORDER BY id"),
            self.q("SELECT id, name, adults, kids, status, message, updated_at FROM rsvps "
                   "ORDER BY updated_at DESC, id DESC"),
            self.q("SELECT key, value FROM meta"),
            self.q("SELECT id, activity_id, option_id, round, slot, p1, p2, winner FROM matches "
                   "ORDER BY activity_id, option_id, round, slot, id"),
            self.q("SELECT id, text, created_at, updated_at FROM announcements ORDER BY id DESC"),
        ]
        res = await self.batch(stmts)
        meta = {r["key"]: r["value"] for r in rows(res[4])}
        if "seeded_v2" not in meta:
            await self.seed()
            res = await self.batch(stmts)
            meta = {r["key"]: r["value"] for r in rows(res[4])}

        rsvps = rows(res[3])
        return {
            "role": self.role,
            "admin_enabled": bool(env_text(self.env, "ADMIN_CODE")),
            "info": self.party_info(meta),
            "announcements": rows(res[6]),
            "activities": logic.build_state(rows(res[0]), rows(res[1]), rows(res[2]), rows(res[5])),
            "rsvps": [{k: r[k] for k in ("id", "name", "adults", "kids", "status")} for r in rsvps],
            "totals": logic.rsvp_totals(rsvps),
            "messages": [{"id": r["id"], "name": r["name"], "message": r["message"], "status": r["status"]}
                         for r in rsvps if r["message"]],
        }

    async def seed(self):
        """Insert the party activities once.

        On a database seeded by the first version, its example activities are removed first,
        but only those nobody signed up to. The meta row is inserted first in the same
        transaction: if two requests race, the second fails on the PRIMARY KEY and rolls back.
        """
        titles = logic.OLD_SEED_TITLES
        marks = ", ".join("?" for _ in titles)
        untouched = (f"SELECT id FROM activities WHERE created_by = 'Papá y Mamá' AND title IN ({marks}) "
                     "AND id NOT IN (SELECT activity_id FROM signups)")
        stmts = [
            self.q("INSERT INTO meta (key, value) VALUES ('seeded_v2', datetime('now'))"),
            self.q("INSERT OR IGNORE INTO meta (key, value) VALUES ('seeded', datetime('now'))"),
            self.q(f"DELETE FROM options WHERE activity_id IN ({untouched})", *titles),
            self.q(f"DELETE FROM activities WHERE id IN ({untouched})", *titles),
        ]
        for act in logic.seed_activities():
            stmts += self.insert_activity_stmts(act)
        try:
            await self.batch(stmts)
        except Exception as e:
            if not is_unique_error(e):
                raise

    # ------------------------------------------------------------ settings and announcements

    async def save_settings(self, data):
        self.require_admin()
        values = logic.validate_settings(data)
        if values:
            await self.batch([self.q(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                "setting:" + k, v) for k, v in values.items()])
        return {"ok": True, "message": "Información guardada ✔"}

    async def create_announcement(self, data):
        self.require_admin()
        a = logic.validate_announcement(data)
        await self.q("INSERT INTO announcements (text) VALUES (?)", a["text"]).run()
        return {"ok": True, "message": "Aviso publicado 📢"}

    async def update_announcement(self, nid, data):
        self.require_admin()
        a = logic.validate_announcement(data)
        res = await self.q("UPDATE announcements SET text = ?, updated_at = datetime('now') WHERE id = ?",
                           a["text"], nid).run()
        if changes(res) == 0:
            raise ValidationError("Ese aviso ya no existe.", 404, "not_found")
        return {"ok": True, "message": "Aviso guardado ✔"}

    async def delete_announcement(self, nid, data=None):
        self.require_admin()
        await self.q("DELETE FROM announcements WHERE id = ?", nid).run()
        return {"ok": True, "message": "Aviso borrado"}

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

    async def update_rsvp_message(self, rid, data):
        self.require_admin()
        message = logic.clean_multiline(data.get("message"), "message", logic.LIMITS["message"], label="Mensaje")
        res = await self.q("UPDATE rsvps SET message = ? WHERE id = ?", message, rid).run()
        if changes(res) == 0:
            raise ValidationError("Esa respuesta ya no existe.", 404, "not_found")
        return {"ok": True, "message": "Mensaje guardado ✔" if message else "Mensaje borrado"}

    async def delete_rsvp(self, rid, data=None):
        self.require_admin()
        await self.q("DELETE FROM rsvps WHERE id = ?", rid).run()
        return {"ok": True, "message": "Respuesta borrada"}

    # ------------------------------------------------------------ activities CRUD

    def insert_activity_stmts(self, a, sort_order=None):
        if sort_order is None:
            order_sql, order_args = "(SELECT COALESCE(MAX(sort_order), 0) + 1 FROM activities)", ()
        else:
            order_sql, order_args = "?", (sort_order,)
        stmts = [self.q(
            "INSERT INTO activities (type, title, emoji, description, time_text, location, max_people, "
            f"mix_groups, sort_order, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, {order_sql}, ?)",
            a["type"], a["title"], a["emoji"], a["description"], a["time_text"], a["location"],
            a["max_people"], a["groups"], *order_args, a["created_by"],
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
        self.require_admin()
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
        self.require_admin()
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
            "location = ?, max_people = ?, mix_groups = ?, updated_at = datetime('now') WHERE id = ?",
            a["type"], a["title"], a["emoji"], a["description"], a["time_text"], a["location"],
            a["max_people"], a["groups"], aid,
        )]
        kept = {o["id"] for o in a["options"] if "id" in o}
        for old in old_options:
            if old["id"] not in kept:
                stmts.append(self.q("DELETE FROM signups WHERE activity_id = ? AND option_id = ?", aid, old["id"]))
                stmts.append(self.q("DELETE FROM matches WHERE activity_id = ? AND option_id = ?", aid, old["id"]))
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

    async def delete_activity(self, aid, data=None):
        self.require_admin()
        await self.batch([
            self.q("DELETE FROM matches WHERE activity_id = ?", aid),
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
        if atype == "retos":
            return await self.insert_signup(act, 0, act["max_people"], name, key,
                                            ok_message="¡Apuntado/a! Ya puedes retar a alguien 🏓")

        group = ""
        if atype == "equipos":
            group = logic.clean_group(data.get("group"), act["mix_groups"])
            if data.get("auto"):
                return await self.auto_team(act, options, name, key, group)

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
                return await self.move_team(act, existing[0], opt, by_id, name, bool(data.get("move")), group)
            return await self.insert_signup(act, option_id, opt["max_people"], name, key, group=group,
                                            ok_message=f"¡Estás en {opt['label']}!")

        if atype == "turnos":
            return await self.insert_signup(act, option_id, opt["max_people"], name, key,
                                            ok_message=f"Turno reservado: {opt['label']}")

        if atype == "traer":
            return await self.insert_signup(act, option_id, 1, name, key,
                                            ok_message=f"¡Gracias! Traes: {opt['label']}")

        if atype == "torneo":
            return await self.insert_signup(act, option_id, opt["max_people"], name, key,
                                            ok_message=f"¡Apuntado/a en {opt['label']}! 🏆")

        raise ValidationError("Tipo de actividad no válido.")

    async def insert_signup(self, act, option_id, max_people, name, key, ok_message="¡Apuntado/a!",
                            group="", dup_message=None):
        """Insert only if there is room: the capacity check and the insert are one statement."""
        atype, aid = act["type"], act["id"]
        try:
            res = await self.q(
                "INSERT INTO signups (activity_id, option_id, name, name_key, uniq_key, grp) "
                "SELECT ?, ?, ?, ?, ?, ? WHERE ? = 0 OR "
                "(SELECT COUNT(*) FROM signups WHERE activity_id = ? AND option_id = ?) < ?",
                aid, option_id, name, key, logic.uniq_key(atype, aid, option_id, key), group,
                max_people, aid, option_id, max_people).run()
        except Exception as e:
            if not is_unique_error(e):
                raise
            messages = {
                "lista": "Ya estás apuntado/a 🙂",
                "equipos": "Ya estás en un equipo de esta actividad.",
                "turnos": "Ya tienes este turno 🙂",
                "traer": "Ya lo trae otra persona 🙂",
                "torneo": "Ya estás apuntado/a en este campeonato (una categoría por persona).",
                "retos": "Ya estás apuntado/a 🙂",
            }
            raise ValidationError(dup_message or messages.get(atype, "Ya estás apuntado/a."), 409, "duplicate")
        if changes(res) == 0:
            raise ValidationError(logic.full_message(atype, max_people), 409, "full")
        return {"ok": True, "message": ok_message}

    async def move_team(self, act, existing, opt, by_id, name, confirmed, group=""):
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
            "UPDATE signups SET option_id = ?, name = ?, grp = CASE WHEN ? = '' THEN grp ELSE ? END "
            "WHERE id = ? AND "
            "(? = 0 OR (SELECT COUNT(*) FROM signups WHERE activity_id = ? AND option_id = ?) < ?)",
            opt["id"], name, group, group, existing["id"], opt["max_people"], act["id"], opt["id"],
            opt["max_people"]).run()
        if changes(res) == 0:
            raise ValidationError(logic.full_message("equipos"), 409, "full")
        return {"ok": True, "message": f"¡Cambiado a {opt['label']}!"}

    async def auto_team(self, act, options, name, key, group=""):
        aid = act["id"]
        signups = rows(await self.q(
            "SELECT id, option_id, name_key, grp FROM signups WHERE activity_id = ?", aid).run())
        mine = next((s for s in signups if s["name_key"] == key), None)
        counts, group_counts = {}, {}
        for s in signups:
            if s is not mine:
                counts[s["option_id"]] = counts.get(s["option_id"], 0) + 1
                if group and s["grp"] == group:
                    group_counts[s["option_id"]] = group_counts.get(s["option_id"], 0) + 1
        team_id = logic.pick_team(options, counts, rng=random.SystemRandom(), group_counts=group_counts)
        if team_id is None:
            raise ValidationError("Todos los equipos están completos.", 409, "full")
        opt = next(o for o in options if o["id"] == team_id)
        if mine:
            if mine["option_id"] == team_id:
                if group and mine["grp"] != group:
                    await self.q("UPDATE signups SET grp = ? WHERE id = ?", group, mine["id"]).run()
                return {"ok": True, "message": f"Te quedas en {opt['label']} 👍"}
            by_id = {o["id"]: o for o in options}
            return await self.move_team(act, mine, opt, by_id, name, False, group)
        return await self.insert_signup(act, team_id, opt["max_people"], name, key, group=group,
                                        ok_message=f"🎲 ¡Te ha tocado {opt['label']}!")

    async def balance(self, aid, data=None):
        self.require_admin()
        act = await self.get_activity(aid)
        if act["type"] != "equipos":
            raise ValidationError("Solo se pueden equilibrar actividades por equipos.")
        teams = await self.get_options(aid)
        signups = rows(await self.q("SELECT id, grp FROM signups WHERE activity_id = ?", aid).run())
        if not signups:
            raise ValidationError("Todavía no hay nadie apuntado.")
        groups = {s["id"]: s["grp"] for s in signups} if act["mix_groups"] else None
        plan = logic.balance_teams([s["id"] for s in signups], teams, rng=random.SystemRandom(), groups=groups)
        await self.batch([
            self.q("UPDATE signups SET option_id = ? WHERE id = ? AND activity_id = ?", team_id, sid, aid)
            for sid, team_id in plan.items()
        ])
        return {"ok": True, "message": "¡Equipos equilibrados! 🎲"}

    async def update_signup(self, sid, data):
        """Admin: rename a person and/or move them to another team, slot, item, vote or category."""
        self.require_admin()
        found = rows(await self.q(
            "SELECT id, activity_id, option_id, name, grp FROM signups WHERE id = ?", sid).run())
        if not found:
            raise ValidationError("Esa inscripción ya no existe.", 404, "not_found")
        s = found[0]
        act = await self.get_activity(s["activity_id"])
        atype, aid = act["type"], act["id"]
        name = logic.clean_name(data.get("name", s["name"]))
        key = logic.name_key(name)

        option_id, capacity = 0, 0
        if logic.has_options(atype):
            option_id = logic.clean_id(data.get("option_id", s["option_id"]), "Opción")
            opt = {o["id"]: o for o in await self.get_options(aid)}.get(option_id)
            if opt is None:
                raise ValidationError("Esa opción no pertenece a esta actividad.")
            if option_id != s["option_id"]:  # only moving needs room
                capacity = logic.option_capacity(atype, opt["max_people"])
        group = ""
        if atype == "equipos" and act["mix_groups"]:
            group = logic.clean_group(data.get("group", s["grp"]), act["mix_groups"])

        stmts = [self.q(
            "UPDATE signups SET name = ?, name_key = ?, option_id = ?, uniq_key = ?, grp = ? WHERE id = ? AND "
            "(? = 0 OR (SELECT COUNT(*) FROM signups WHERE activity_id = ? AND option_id = ? AND id != ?) < ?)",
            name, key, option_id, logic.uniq_key(atype, aid, option_id, key), group, sid,
            capacity, aid, option_id, sid, capacity)]
        if name != s["name"] and atype in ("torneo", "retos"):  # keep brackets and challenges in sync
            for col in ("p1", "p2"):
                stmts.append(self.q(f"UPDATE matches SET {col} = ? WHERE activity_id = ? AND {col} = ?",
                                    name, aid, s["name"]))
        try:
            res = await self.batch(stmts)
        except Exception as e:
            if not is_unique_error(e):
                raise
            raise ValidationError("Esa persona ya está apuntada ahí.", 409, "duplicate")
        if changes(res[0]) == 0:
            raise ValidationError(logic.full_message(atype, capacity), 409, "full")
        return {"ok": True, "message": "Inscripción guardada ✔"}

    async def leave(self, sid, data=None):
        """Guests can only remove their own name (honor system: names are not accounts)."""
        found = rows(await self.q(
            "SELECT s.id, s.name, s.name_key, s.activity_id, a.type FROM signups s "
            "JOIN activities a ON a.id = s.activity_id WHERE s.id = ?", sid).run())
        if not found:
            return {"ok": True}
        s = found[0]
        if not self.is_admin:
            name = logic.clean_name((data or {}).get("name"))
            if logic.name_key(name) != s["name_key"]:
                raise ValidationError("Solo puedes quitar tu propio nombre. Pídeselo al administrador.",
                                      403, "forbidden")
        stmts = [self.q("DELETE FROM signups WHERE id = ?", sid)]
        if s["type"] == "retos":  # their pending challenges go too
            stmts.append(self.q(
                "DELETE FROM matches WHERE activity_id = ? AND winner = 0 AND (p1 = ? OR p2 = ?)",
                s["activity_id"], s["name"], s["name"]))
        await self.batch(stmts)
        return {"ok": True}

    # ------------------------------------------------------------ torneo and retos

    async def draw(self, aid, data):
        self.require_admin()
        act = await self.get_activity(aid)
        if act["type"] != "torneo":
            raise ValidationError("Solo los campeonatos tienen cuadro.")
        option_id = logic.clean_id(data.get("option_id"), "Categoría")
        if option_id not in {o["id"] for o in await self.get_options(aid)}:
            raise ValidationError("Esa categoría no pertenece a este campeonato.")
        names = [r["name"] for r in rows(await self.q(
            "SELECT name FROM signups WHERE activity_id = ? AND option_id = ? ORDER BY id", aid, option_id).run())]
        matches = logic.make_bracket(names, rng=random.SystemRandom())
        stmts = [self.q("DELETE FROM matches WHERE activity_id = ? AND option_id = ?", aid, option_id)]
        stmts += [self.q(
            "INSERT INTO matches (activity_id, option_id, round, slot, p1, p2, winner) VALUES (?, ?, ?, ?, ?, ?, ?)",
            aid, option_id, m["round"], m["slot"], m["p1"], m["p2"], m["winner"]) for m in matches]
        await self.batch(stmts)
        return {"ok": True, "message": "¡Cuadro sorteado! 🎲"}

    async def challenge(self, aid, data):
        act = await self.get_activity(aid)
        if act["type"] != "retos":
            raise ValidationError("Solo se puede retar en una actividad de desafíos.")
        me = logic.name_key(logic.clean_name(data.get("name")))
        rival = logic.name_key(logic.clean_text(data.get("opponent"), "opponent", logic.LIMITS["name"],
                                                required=True, label="Rival"))
        players = {r["name_key"]: r["name"] for r in rows(await self.q(
            "SELECT name, name_key FROM signups WHERE activity_id = ?", aid).run())}
        if me not in players:
            raise ValidationError("Apúntate primero para poder retar 🙂")
        if rival not in players:
            raise ValidationError("Esa persona no está apuntada.")
        if rival == me:
            raise ValidationError("No puedes retarte a ti mismo/a 😄")
        pending = rows(await self.q(
            "SELECT p1, p2 FROM matches WHERE activity_id = ? AND winner = 0", aid).run())
        if any({logic.name_key(m["p1"]), logic.name_key(m["p2"])} == {me, rival} for m in pending):
            raise ValidationError("Ya tenéis un reto pendiente. ¡Jugadlo primero!", 409, "duplicate")
        await self.q("INSERT INTO matches (activity_id, option_id, round, slot, p1, p2) VALUES (?, 0, 0, 0, ?, ?)",
                     aid, players[me], players[rival]).run()
        return {"ok": True, "message": f"¡Reto lanzado! {players[me]} 🆚 {players[rival]} 🏓"}

    async def get_match(self, mid):
        found = rows(await self.q(
            "SELECT m.id, m.activity_id, m.option_id, m.round, m.slot, m.p1, m.p2, m.winner, a.type "
            "FROM matches m JOIN activities a ON a.id = m.activity_id WHERE m.id = ?", mid).run())
        if not found:
            raise ValidationError("Ese partido ya no existe.", 404, "not_found")
        return found[0]

    async def set_result(self, mid, data):
        """Anyone records a result once; changing or clearing it needs the admin."""
        m = await self.get_match(mid)
        winner = logic.clean_winner(data.get("winner"))
        if winner and not (m["p1"] and m["p2"]):
            raise ValidationError("Este partido aún no tiene los dos jugadores.")
        if winner == m["winner"]:
            return {"ok": True, "message": "Sin cambios"}
        if m["winner"]:
            self.require_admin("Solo el administrador puede cambiar un resultado.")

        name = (m["p1"], m["p2"])[winner - 1] if winner else ""
        stmts = [self.q("UPDATE matches SET winner = ? WHERE id = ? AND winner = ?", winner, mid, m["winner"])]
        final = True
        if m["type"] == "torneo":
            last = rows(await self.q("SELECT MAX(round) AS r FROM matches WHERE activity_id = ? AND option_id = ?",
                                     m["activity_id"], m["option_id"]).run())[0]["r"]
            if m["round"] < last:
                final = False
                rnd, slot, side = logic.next_match(m["round"], m["slot"])
                nxt = rows(await self.q(
                    "SELECT winner FROM matches WHERE activity_id = ? AND option_id = ? AND round = ? AND slot = ?",
                    m["activity_id"], m["option_id"], rnd, slot).run())
                if nxt and nxt[0]["winner"]:
                    raise ValidationError("Primero borra el resultado del partido siguiente.")
                col = {"p1": "p1", "p2": "p2"}[side]
                stmts.append(self.q(
                    f"UPDATE matches SET {col} = ? WHERE activity_id = ? AND option_id = ? AND round = ? AND slot = ? "
                    "AND winner = 0 AND (SELECT winner FROM matches WHERE id = ?) = ?",
                    name, m["activity_id"], m["option_id"], rnd, slot, mid, winner))
        res = await self.batch(stmts)
        if changes(res[0]) == 0:
            raise ValidationError("Alguien acaba de guardar este resultado.", 409, "conflict")
        if not winner:
            return {"ok": True, "message": "Resultado borrado"}
        if m["type"] == "torneo" and final:
            return {"ok": True, "message": f"🏆 ¡{name} gana el campeonato!"}
        return {"ok": True, "message": f"¡Gana {name}! 🎉"}

    async def delete_match(self, mid, data=None):
        m = await self.get_match(mid)
        if m["type"] != "retos":
            raise ValidationError("Para rehacer el cuadro, vuelve a sortearlo.")
        if not self.is_admin:
            name = logic.name_key(logic.clean_name((data or {}).get("name")))
            if m["winner"] or name not in (logic.name_key(m["p1"]), logic.name_key(m["p2"])):
                raise ValidationError("Solo los jugadores del reto (o el administrador) pueden borrarlo.",
                                      403, "forbidden")
        await self.q("DELETE FROM matches WHERE id = ?", mid).run()
        return {"ok": True, "message": "Reto borrado"}
