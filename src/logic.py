"""Pure logic for the birthday site: validation, sign-up rules, teams, totals.

Nothing in here touches Cloudflare or the database, so it is easy to test with pytest.
All user-facing messages are in Spanish.
"""

import random
import re
import unicodedata

TYPES = ("lista", "equipos", "votacion", "turnos", "traer")
STATUSES = ("si", "no", "tal_vez")

# Minimum number of options each type needs (lista has none).
MIN_OPTIONS = {"lista": 0, "equipos": 2, "votacion": 2, "turnos": 1, "traer": 1}
MAX_OPTIONS = 20

LIMITS = {
    "name": 40,
    "title": 80,
    "emoji": 16,
    "description": 300,
    "time_text": 20,
    "location": 60,
    "label": 60,
    "message": 500,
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
    if activity_type in ("lista", "equipos", "votacion"):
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
        "created_by": clean_text(data.get("created_by"), "created_by", LIMITS["name"], label="Nombre"),
    }
    if atype == "lista":
        out["max_people"] = clean_int(data.get("max_people"), "Máximo de personas", 0, MAX_PEOPLE, default=0)

    raw_options = data.get("options") or []
    if not isinstance(raw_options, list):
        raise ValidationError("Opciones no válidas.")
    if atype == "lista":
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
        options.append(opt)

    need = MIN_OPTIONS[atype]
    if len(options) < need:
        names = {"equipos": "equipos", "votacion": "opciones", "turnos": "turnos", "traer": "cosas"}
        raise ValidationError(f"Añade al menos {need} {names[atype]}.")
    out["options"] = options
    return out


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
    if activity_type == "lista":
        return "Esta actividad está completa"
    if activity_type == "traer":
        return "Ya lo trae otra persona 🙂"
    return "No queda sitio"


def pick_team(teams, counts, rng=None, exclude=None):
    """Choose the team with the fewest players that still has room. Random on ties.

    teams:  list of dicts with "id" and "max_people"
    counts: dict team_id -> current player count
    exclude: team id to ignore (e.g. the player's current team)
    Returns a team id, or None if every team is full.
    """
    rng = rng or random
    candidates = [
        t for t in teams
        if t["id"] != exclude and has_room(counts.get(t["id"], 0), t["max_people"])
    ]
    if not candidates:
        return None
    fewest = min(counts.get(t["id"], 0) for t in candidates)
    tied = [t["id"] for t in candidates if counts.get(t["id"], 0) == fewest]
    return rng.choice(tied)


def balance_teams(player_ids, teams, rng=None):
    """Shuffle players into teams as evenly as possible, respecting each team's max.

    Returns dict player_id -> team_id. Raises ValidationError if they do not fit.
    """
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
    order = list(teams)
    rng.shuffle(order)  # so the "extra" player does not always land in the first team
    counts = {t["id"]: 0 for t in teams}
    result = {}
    for pid in players:
        open_teams = [t for t in order if has_room(counts[t["id"]], t["max_people"])]
        fewest = min(counts[t["id"]] for t in open_teams)
        team = next(t for t in open_teams if counts[t["id"]] == fewest)
        result[pid] = team["id"]
        counts[team["id"]] += 1
    return result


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


def build_state(activities, options, signups):
    """Nest options and signups under their activities (inputs are flat DB rows)."""
    by_activity = {}
    out = []
    for a in activities:
        item = {k: a[k] for k in (
            "id", "type", "title", "emoji", "description", "time_text", "location",
            "max_people", "sort_order", "created_by", "updated_at")}
        item["options"] = []
        item["signups"] = []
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
        entry = {"id": s["id"], "name": s["name"], "option_id": s["option_id"]}
        act["signups"].append(entry)
        opt = by_option.get(s["option_id"])
        if opt is not None:
            opt["signups"].append(entry)
    return out


# ---------------------------------------------------------------- seed data

SEED_ACTIVITIES = [
    {
        "type": "lista", "emoji": "🎀", "title": "Ayudar a decorar",
        "description": "¡Una hora antes ponemos globos y guirnaldas! Se agradecen manos.",
        "time_text": "16:00", "location": "Salón", "max_people": 6, "options": [],
    },
    {
        "type": "equipos", "emoji": "🎈", "title": "Carrera de globos",
        "description": "Carrera por equipos llevando un globo sin usar las manos. ¡Risas aseguradas!",
        "time_text": "17:30", "location": "Jardín",
        "options": [
            {"label": "Equipo Azul", "color": "#7cb8f2", "max_people": 8},
            {"label": "Equipo Rojo", "color": "#f28b8b", "max_people": 8},
        ],
    },
    {
        "type": "equipos", "emoji": "🧠", "title": "Quiz: ¿Quién conoce mejor a Joaquín?",
        "description": "Preguntas sobre el primer año de Joaquín. ¿Ganará el equipo de mamá o el de papá?",
        "time_text": "18:15", "location": "Salón",
        "options": [
            {"label": "Equipo Mamá", "color": "#f5a3cf", "max_people": 0},
            {"label": "Equipo Papá", "color": "#8fd19e", "max_people": 0},
        ],
    },
    {
        "type": "votacion", "emoji": "🗣️", "title": "Predicción: ¿cuál será la primera palabra de Joaquín?",
        "description": "Votad y lo comprobaremos dentro de unos meses 😄",
        "options": [{"label": l} for l in ("Mamá", "Papá", "Agua", "¡No!", "Otra")],
    },
    {
        "type": "votacion", "emoji": "🎲", "title": "¿Qué juego hacemos primero?",
        "options": [{"label": l} for l in ("Carrera de globos", "Quiz", "Piñata")],
    },
    {
        "type": "turnos", "emoji": "🎨", "title": "Pintacaras para los niños",
        "description": "Reserva un turno para tu peque.", "location": "Porche",
        "options": [{"label": l, "max_people": 1} for l in (
            "17:00–17:15", "17:15–17:30", "17:30–17:45", "17:45–18:00")],
    },
    {
        "type": "turnos", "emoji": "📸", "title": "Foto con Joaquín",
        "description": "Una foto de recuerdo con el cumpleañero (familias de hasta 2 turnos por franja).",
        "location": "Photocall",
        "options": [{"label": l, "max_people": 2} for l in (
            "18:00–18:10", "18:10–18:20", "18:20–18:30")],
    },
    {
        "type": "traer", "emoji": "🍰", "title": "Comida y bebida",
        "description": "Si te apetece traer algo, apúntate para no repetir.",
        "options": [{"label": l} for l in (
            "Tarta", "Tortilla", "Empanadas", "Fruta", "Zumos", "Platos y vasos")],
    },
]


def seed_activities():
    """The seed data, run through the same validation as user input."""
    return [validate_activity(dict(a, created_by="Papá y Mamá")) for a in SEED_ACTIVITIES]
