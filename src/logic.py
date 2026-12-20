"""Pure logic for the birthday site: validation, sign-up rules, teams, totals.

Nothing in here touches Cloudflare or the database, so it is easy to test with pytest.
All user-facing messages are in Spanish.
"""

import random
import re
import unicodedata

TYPES = ("lista", "equipos", "votacion", "turnos", "traer", "torneo", "retos")
STATUSES = ("si", "no", "tal_vez")

# Minimum number of options each type needs (lista and retos have none).
#   torneo: the categories (e.g. Niños, Mayores)
MIN_OPTIONS = {"lista": 0, "equipos": 2, "votacion": 2, "turnos": 1, "traer": 1,
               "torneo": 1, "retos": 0}
# Types where people sign up once per activity, with an activity-wide "max people".
PARTICIPANT_TYPES = ("lista", "retos")
MAX_OPTIONS = 20
MAX_GROUPS = 4

LIMITS = {
    "name": 40,
    "title": 80,
    "emoji": 16,
    "description": 300,
    "time_text": 20,
    "location": 60,
    "label": 60,
    "message": 500,
    "group": 20,
    "announcement": 600,
    "welcome": 600,
    "date_text": 60,
    "place": 80,
    "address": 160,
    "map_url": 500,
    "start_iso": 40,
}
MAX_PEOPLE = 500  # upper bound for any "max people" field
MAX_GUESTS = 20   # per RSVP, adults and kids

COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_TEAM_COLORS = ["#7cb8f2", "#f28b8b", "#8fd19e", "#f7c96b", "#c3a3f0", "#f5a3cf"]


class ValidationError(Exception):
    """A user-facing error. `message` is shown as-is in the page."""

    def __init__(self, message, status=400, code="invalid"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


# ---------------------------------------------------------------- basic cleaning

def clean_text(value, field, max_len, required=False, label=None):
    """Trim a string, collapse inner whitespace, enforce max length."""
    label = label or field
    if value is None:
        value = ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValidationError(f"El campo «{label}» no es válido.")
    text = " ".join(str(value).split())
    if required and not text:
        raise ValidationError(f"Falta «{label}».")
    if len(text) > max_len:
        raise ValidationError(f"«{label}» es demasiado largo (máximo {max_len} caracteres).")
    return text


def clean_multiline(value, field, max_len, label=None):
    """Like clean_text but keeps line breaks (for messages and descriptions)."""
    label = label or field
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"El campo «{label}» no es válido.")
    lines = [" ".join(line.split()) for line in value.strip().splitlines()]
    text = "\n".join(lines).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) > max_len:
        raise ValidationError(f"«{label}» es demasiado largo (máximo {max_len} caracteres).")
    return text


def clean_int(value, label, minimum=0, maximum=MAX_PEOPLE, default=None):
    """Parse a non-negative integer within bounds. Empty -> default."""
    if value is None or value == "":
        if default is None:
            raise ValidationError(f"Falta «{label}».")
        return default
    if isinstance(value, bool):
        raise ValidationError(f"«{label}» debe ser un número.")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValidationError(f"«{label}» debe ser un número entero.")
        value = int(value)
    if isinstance(value, str):
        value = value.strip()
        if not re.fullmatch(r"\d{1,6}", value):
            raise ValidationError(f"«{label}» debe ser un número entero.")
        value = int(value)
    if not isinstance(value, int):
        raise ValidationError(f"«{label}» debe ser un número.")
    if value < minimum or value > maximum:
        raise ValidationError(f"«{label}» debe estar entre {minimum} y {maximum}.")
    return value


def clean_id(value, label="id"):
    return clean_int(value, label, minimum=1, maximum=2**53)


def clean_name(value):
    return clean_text(value, "name", LIMITS["name"], required=True, label="Tu nombre")


def name_key(name):
    """Key for case-insensitive name matching: trimmed, collapsed spaces, casefolded, NFC."""
    text = unicodedata.normalize("NFC", " ".join(str(name).split()))
    return text.casefold()


def uniq_key(activity_type, activity_id, option_id, key):
    """The value stored in signups.uniq_key (UNIQUE) that enforces each type's rule."""
    if activity_type in ("lista", "equipos", "votacion", "torneo", "retos"):
        return f"{activity_id}:{key}"
    if activity_type == "turnos":
        return f"{activity_id}:{option_id}:{key}"
    if activity_type == "traer":
        return f"{activity_id}:{option_id}"
    raise ValidationError("Tipo de actividad no válido.")


# ---------------------------------------------------------------- payload validation

def validate_rsvp(data):
    if not isinstance(data, dict):
        raise ValidationError("Datos no válidos.")
    name = clean_name(data.get("name"))
    status = data.get("status")
    if status not in STATUSES:
        raise ValidationError("Elige Sí, No o Tal vez.")
    adults = clean_int(data.get("adults"), "Adultos", 0, MAX_GUESTS, default=1)
    kids = clean_int(data.get("kids"), "Niños", 0, MAX_GUESTS, default=0)
    if status == "no":
        adults, kids = 0, 0
    elif adults + kids == 0:
        raise ValidationError("Indica cuántas personas venís (al menos 1).")
    message = clean_multiline(data.get("message"), "message", LIMITS["message"], label="Mensaje")
    return {
        "name": name,
        "name_key": name_key(name),
        "adults": adults,
        "kids": kids,
        "status": status,
        "message": message,
    }


def validate_activity(data):
    """Validate a create/edit payload. Returns a clean dict with a clean `options` list.

    Each option keeps its `id` (int) if it had one, so edits can update in place.
    """
    if not isinstance(data, dict):
        raise ValidationError("Datos no válidos.")
    atype = data.get("type")
    if atype not in TYPES:
        raise ValidationError("Tipo de actividad no válido.")
    out = {
        "type": atype,
        "title": clean_text(data.get("title"), "title", LIMITS["title"], required=True, label="Título"),
        "emoji": clean_text(data.get("emoji"), "emoji", LIMITS["emoji"], label="Emoji"),
        "description": clean_multiline(data.get("description"), "description", LIMITS["description"], label="Descripción"),
        "time_text": clean_text(data.get("time_text"), "time_text", LIMITS["time_text"], label="Hora"),
        "location": clean_text(data.get("location"), "location", LIMITS["location"], label="Lugar"),
        "max_people": 0,
        "groups": "",
        "created_by": clean_text(data.get("created_by"), "created_by", LIMITS["name"], label="Nombre"),
    }
    if atype in PARTICIPANT_TYPES:
        out["max_people"] = clean_int(data.get("max_people"), "Máximo de personas", 0, MAX_PEOPLE, default=0)
    if atype == "equipos":
        out["groups"] = clean_groups(data.get("groups"))

    raw_options = data.get("options") or []
    if not isinstance(raw_options, list):
        raise ValidationError("Opciones no válidas.")
    if atype in ("lista", "retos"):
        raw_options = []
    if len(raw_options) > MAX_OPTIONS:
        raise ValidationError(f"Máximo {MAX_OPTIONS} opciones.")

    options = []
    seen = set()
    for i, raw in enumerate(raw_options):
        if not isinstance(raw, dict):
            raise ValidationError("Opción no válida.")
        label = clean_text(raw.get("label"), "label", LIMITS["label"], label="Opción")
        if not label:
            continue  # silently drop empty rows from the form
        key = name_key(label)
        if key in seen:
            raise ValidationError(f"La opción «{label}» está repetida.")
        seen.add(key)
        opt = {"label": label, "color": "", "max_people": 0, "sort_order": len(options)}
        if raw.get("id") not in (None, "", 0):
            opt["id"] = clean_id(raw.get("id"), "Opción")
        if atype == "equipos":
            color = raw.get("color") or DEFAULT_TEAM_COLORS[i % len(DEFAULT_TEAM_COLORS)]
            if not isinstance(color, str) or not COLOR_RE.match(color):
                raise ValidationError(f"Color no válido para «{label}».")
            opt["color"] = color.lower()
            opt["max_people"] = clean_int(raw.get("max_people"), "Máximo por equipo", 0, MAX_PEOPLE, default=0)
        elif atype == "turnos":
            opt["max_people"] = clean_int(raw.get("max_people"), "Personas por turno", 1, MAX_PEOPLE, default=1)
        elif atype == "torneo":
            opt["max_people"] = clean_int(raw.get("max_people"), "Máximo por categoría", 0, MAX_PEOPLE, default=0)
        options.append(opt)

    need = MIN_OPTIONS[atype]
    if len(options) < need:
        names = {"equipos": "equipos", "votacion": "opciones", "turnos": "turnos", "traer": "cosas",
                 "torneo": "categorías"}
        raise ValidationError(f"Añade al menos {need} {names[atype]}.")
    out["options"] = options
    return out


def clean_groups(value):
    """Groups to mix in team activities, e.g. "Jóvenes, Mayores". Returns "A,B" or ""."""
    if value is None or value == "":
        return ""
    if isinstance(value, list):
        parts = value
    elif isinstance(value, str):
        parts = value.split(",")
    else:
        raise ValidationError("Grupos no válidos.")
    groups, seen = [], set()
    for part in parts:
        g = clean_text(part, "group", LIMITS["group"], label="Grupo")
        if not g:
            continue
        if name_key(g) in seen:
            raise ValidationError(f"El grupo «{g}» está repetido.")
        seen.add(name_key(g))
        groups.append(g)
    if len(groups) == 1:
        raise ValidationError("Para mezclar hacen falta al menos 2 grupos.")
    if len(groups) > MAX_GROUPS:
        raise ValidationError(f"Máximo {MAX_GROUPS} grupos.")
    return ",".join(groups)


def split_groups(groups):
    return [g for g in (groups or "").split(",") if g]


def clean_group(value, groups):
    """The group a player picks when joining a mixed team activity ("" when it has none)."""
    allowed = split_groups(groups)
    if not allowed:
        return ""
    for g in allowed:
        if isinstance(value, str) and name_key(value) == name_key(g):
            return g
    raise ValidationError(f"Elige tu grupo: {' o '.join(allowed)}.")


def has_options(activity_type):
    """Types whose sign-ups belong to an option (team, slot, item, vote, category)."""
    return activity_type not in PARTICIPANT_TYPES


def option_capacity(activity_type, option_max):
    """Max sign-ups for one option of this type (0 = unlimited)."""
    if activity_type == "traer":
        return 1
    if activity_type == "votacion":
        return 0
    return option_max


def check_option_ids(options, existing_ids):
    """On edit, every option id sent must belong to the activity being edited."""
    existing = set(existing_ids)
    for opt in options:
        if "id" in opt and opt["id"] not in existing:
            raise ValidationError("Esa opción no pertenece a esta actividad.")


# ---------------------------------------------------------------- capacity and teams

def has_room(count, max_people):
    """max_people == 0 means unlimited."""
    return max_people == 0 or count < max_people


def full_message(activity_type, max_people=0):
    if activity_type == "equipos":
        return "Este equipo está completo"
    if activity_type == "turnos":
        return "Este turno ya está ocupado" if max_people == 1 else "Este turno está completo"
    if activity_type in ("lista", "retos"):
        return "Esta actividad está completa"
    if activity_type == "torneo":
        return "Esta categoría está completa"
    if activity_type == "traer":
        return "Ya lo trae otra persona 🙂"
    return "No queda sitio"


def pick_team(teams, counts, rng=None, exclude=None, group_counts=None):
    """Choose the team with the fewest players that still has room. Random on ties.

    teams:  list of dicts with "id" and "max_people"
    counts: dict team_id -> current player count
    exclude: team id to ignore (e.g. the player's current team)
    group_counts: for mixed teams, dict team_id -> players of the joiner's group already
                  there; the team with fewest of that group wins, then fewest overall.
    Returns a team id, or None if every team is full.
    """
    rng = rng or random
    group_counts = group_counts or {}
    candidates = [
        t for t in teams
        if t["id"] != exclude and has_room(counts.get(t["id"], 0), t["max_people"])
    ]
    if not candidates:
        return None
    score = lambda t: (group_counts.get(t["id"], 0), counts.get(t["id"], 0))
    best = min(score(t) for t in candidates)
    tied = [t["id"] for t in candidates if score(t) == best]
    return rng.choice(tied)


def balance_teams(player_ids, teams, rng=None, groups=None):
    """Shuffle players into teams as evenly as possible, respecting each team's max.

    groups: optional dict player_id -> group (e.g. "Jóvenes"/"Mayores"); each group is then
            spread evenly over the teams too (mixed teams).
    Returns dict player_id -> team_id. Raises ValidationError if they do not fit.
    """
    groups = groups or {}
    rng = rng or random
    if not teams:
        raise ValidationError("Esta actividad no tiene equipos.")
    capacity = 0
    for t in teams:
        if t["max_people"] == 0:
            capacity = None
            break
        capacity += t["max_people"]
    if capacity is not None and len(player_ids) > capacity:
        raise ValidationError("No caben todos en los equipos.")

    players = list(player_ids)
    rng.shuffle(players)
    players.sort(key=lambda p: groups.get(p, ""))  # deal one group at a time (stable: still shuffled)
    order = list(teams)
    rng.shuffle(order)  # so the "extra" player does not always land in the first team
    counts = {t["id"]: 0 for t in teams}
    group_counts = {}
    result = {}
    for pid in players:
        g = groups.get(pid, "")
        open_teams = [t for t in order if has_room(counts[t["id"]], t["max_people"])]
        score = lambda t: (group_counts.get((t["id"], g), 0), counts[t["id"]])
        team = min(open_teams, key=score)  # first in shuffled order on ties
        result[pid] = team["id"]
        counts[team["id"]] += 1
        group_counts[(team["id"], g)] = group_counts.get((team["id"], g), 0) + 1
    return result


# ---------------------------------------------------------------- tournaments (torneo)

def make_bracket(names, rng=None):
    """Single-elimination bracket for one category.

    Returns a list of matches {"round", "slot", "p1", "p2", "winner"} for every round
    (round 1 = first round, the last round is the final). Later rounds start empty and
    are filled as winners advance. Players without a rival get a bye (p2 = "") and
    advance at once. Byes are spread over the first round, never two in one match.
    """
    rng = rng or random
    players = list(names)
    n = len(players)
    if n < 2:
        raise ValidationError("Hacen falta al menos 2 jugadores para el sorteo.")
    rng.shuffle(players)
    size = 1
    while size < n:
        size *= 2
    first = size // 2
    byes = size - n  # always < first, since n > size / 2
    bye_slots = {i * first // byes for i in range(byes)} if byes else set()

    matches = []
    it = iter(players)
    for slot in range(first):
        p1 = next(it)
        p2 = "" if slot in bye_slots else next(it)
        matches.append({"round": 1, "slot": slot, "p1": p1, "p2": p2, "winner": 0})
    rnd, count = 2, first // 2
    while count >= 1:
        matches += [{"round": rnd, "slot": s, "p1": "", "p2": "", "winner": 0} for s in range(count)]
        rnd, count = rnd + 1, count // 2

    by_pos = {(m["round"], m["slot"]): m for m in matches}
    for m in matches:
        if m["round"] == 1 and not m["p2"]:
            m["winner"] = 1
            nxt = by_pos.get(next_match(m["round"], m["slot"])[:2])
            if nxt:
                nxt[next_match(m["round"], m["slot"])[2]] = m["p1"]
    return matches


def next_match(rnd, slot):
    """(round, slot, side) where the winner of (rnd, slot) plays next."""
    return rnd + 1, slot // 2, "p1" if slot % 2 == 0 else "p2"


def round_count(matches):
    return max((m["round"] for m in matches), default=0)


def round_name(rnd, total):
    left = total - rnd
    return {0: "Final", 1: "Semifinales", 2: "Cuartos", 3: "Octavos"}.get(left, f"Ronda {rnd}")


def clean_winner(value):
    if value in (0, 1, 2, "0", "1", "2"):
        return int(value)
    raise ValidationError("Resultado no válido.")


# ---------------------------------------------------------------- challenges (retos)

def ranking(signups, matches):
    """Ranking for a challenge ladder: wins desc, then losses asc, then name.

    signups: the players (dicts with "name"); matches: dicts with p1, p2, winner.
    """
    table = {}
    for s in signups:
        table.setdefault(name_key(s["name"]), {"name": s["name"], "wins": 0, "losses": 0})
    for m in matches:
        if m["winner"] not in (1, 2):
            continue
        win, lose = (m["p1"], m["p2"]) if m["winner"] == 1 else (m["p2"], m["p1"])
        if name_key(win) in table:
            table[name_key(win)]["wins"] += 1
        if name_key(lose) in table:
            table[name_key(lose)]["losses"] += 1
    rows = sorted(table.values(), key=lambda r: (-r["wins"], r["losses"], name_key(r["name"])))
    for i, r in enumerate(rows):
        r["played"] = r["wins"] + r["losses"]
        r["position"] = i + 1
    return rows


# ---------------------------------------------------------------- settings and announcements

# Party texts the admin can edit. Stored in the meta table as "setting:<key>";
# an empty value falls back to the vars/secrets in wrangler.jsonc / .dev.vars.
SETTINGS = ("welcome", "date_text", "time_text", "start_iso", "place", "address", "map_url")
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?$")


def validate_settings(data):
    if not isinstance(data, dict):
        raise ValidationError("Datos no válidos.")
    labels = {"welcome": "Mensaje de bienvenida", "date_text": "Fecha", "time_text": "Hora",
              "start_iso": "Inicio (cuenta atrás)", "place": "Lugar", "address": "Dirección",
              "map_url": "Enlace al mapa"}
    out = {}
    for key in SETTINGS:
        if key not in data:
            continue
        if key == "welcome":
            value = clean_multiline(data[key], key, LIMITS["welcome"], label=labels[key])
        else:
            value = clean_text(data[key], key, LIMITS[key], label=labels[key])
        if key == "map_url" and value and not value.startswith("https://"):
            raise ValidationError("El enlace al mapa debe empezar por https://")
        if key == "start_iso" and value and not ISO_RE.match(value):
            raise ValidationError("Inicio no válido. Ejemplo: 2027-03-20T17:00:00+01:00")
        out[key] = value
    return out


def validate_announcement(data):
    if not isinstance(data, dict):
        raise ValidationError("Datos no válidos.")
    text = clean_multiline(data.get("text"), "text", LIMITS["announcement"], label="Aviso")
    if not text:
        raise ValidationError("Escribe el aviso.")
    return {"text": text}


# ---------------------------------------------------------------- state / totals

def rsvp_totals(rsvps):
    """Totals for people who said Sí or Tal vez."""
    totals = {"adults": 0, "kids": 0, "si": 0, "tal_vez": 0, "no": 0, "people_si": 0, "people_tal_vez": 0}
    for r in rsvps:
        status = r["status"]
        totals[status] += 1
        if status in ("si", "tal_vez"):
            totals["adults"] += r["adults"]
            totals["kids"] += r["kids"]
            totals["people_" + status] += r["adults"] + r["kids"]
    return totals


def build_state(activities, options, signups, matches=()):
    """Nest options, signups and matches under their activities (inputs are flat DB rows)."""
    by_activity = {}
    out = []
    for a in activities:
        item = {k: a[k] for k in (
            "id", "type", "title", "emoji", "description", "time_text", "location",
            "max_people", "sort_order", "created_by", "updated_at")}
        item["groups"] = split_groups(a.get("mix_groups", ""))
        item["options"] = []
        item["signups"] = []
        item["matches"] = []
        by_activity[a["id"]] = item
        out.append(item)
    by_option = {}
    for o in options:
        act = by_activity.get(o["activity_id"])
        if act is None:
            continue
        opt = {k: o[k] for k in ("id", "label", "color", "max_people", "sort_order")}
        opt["signups"] = []
        act["options"].append(opt)
        by_option[o["id"]] = opt
    for s in signups:
        act = by_activity.get(s["activity_id"])
        if act is None:
            continue
        entry = {"id": s["id"], "name": s["name"], "option_id": s["option_id"], "group": s.get("grp", "")}
        act["signups"].append(entry)
        opt = by_option.get(s["option_id"])
        if opt is not None:
            opt["signups"].append(entry)
    for m in matches:
        act = by_activity.get(m["activity_id"])
        if act is not None:
            act["matches"].append({k: m[k] for k in ("id", "option_id", "round", "slot", "p1", "p2", "winner")})
    for act in out:
        if act["type"] == "retos":
            act["ranking"] = ranking(act["signups"], act["matches"])
    return out


# ---------------------------------------------------------------- seed data

SEED_ACTIVITIES = [
    {
        "type": "equipos", "emoji": "⚽", "title": "Partido Padres e Hijos",
        "description": "Partido de fútbol 7: ¡los padres contra los hijos! Elige tu equipo.",
        "location": "Cancha de Fútbol 7",
        "options": [
            {"label": "Padres", "color": "#7cb8f2", "max_people": 0},
            {"label": "Hijos", "color": "#f7c96b", "max_people": 0},
        ],
    },
    {
        "type": "lista", "emoji": "🗝️", "title": "Búsqueda del tesoro",
        "description": "Para los niños: ¡buscad las letras escondidas y formad J-O-A-Q-U-I-N! Apuntaos aquí.",
        "max_people": 0,
    },
    {
        "type": "equipos", "emoji": "🏐", "title": "Partido de Vóley mixto",
        "description": "Equipos mixtos de jóvenes y mayores: al apuntarte dinos tu grupo y "
                       "«Elígeme un equipo» o «Equilibrar» los mezclan a partes iguales.",
        "groups": "Jóvenes,Mayores",
        "options": [
            {"label": "Equipo Sol", "color": "#f7c96b", "max_people": 0},
            {"label": "Equipo Luna", "color": "#c3a3f0", "max_people": 0},
        ],
    },
    {
        "type": "torneo", "emoji": "🏆", "title": "Campeonato de Futbolín",
        "description": "Eliminatorias por categoría. Puedes apuntarte solo o en pareja (p. ej. «Ana y Luis»). "
                       "Cuando estén todos, se sortea el cuadro.",
        "options": [{"label": "Niños"}, {"label": "Mayores"}],
    },
    {
        "type": "retos", "emoji": "🏓", "title": "Desafíos de Ping-pong",
        "description": "Apúntate, reta a quien quieras y apunta quién gana. ¡Sube en la clasificación!",
        "max_people": 0,
    },
]

# Titles of the first version's example activities. They are removed once (only if nobody
# signed up to them) when the new activities above are added.
OLD_SEED_TITLES = (
    "Ayudar a decorar", "Carrera de globos", "Quiz: ¿Quién conoce mejor a Joaquín?",
    "Predicción: ¿cuál será la primera palabra de Joaquín?", "¿Qué juego hacemos primero?",
    "Pintacaras para los niños", "Foto con Joaquín", "Comida y bebida",
)


def seed_activities():
    """The seed data, run through the same validation as user input."""
    return [validate_activity(dict(a, created_by="Papá y Mamá")) for a in SEED_ACTIVITIES]
