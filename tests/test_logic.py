import random

import pytest

import logic
from logic import ValidationError


# ---------------------------------------------------------------- names

def test_name_key_is_case_and_space_insensitive():
    assert logic.name_key("  Ana   María ") == logic.name_key("ana maría")
    assert logic.name_key("JOAQUÍN") == logic.name_key("joaquín")


def test_name_key_normalizes_unicode():
    composed = "María"      # í as one code point
    decomposed = "María"   # i + combining accent
    assert logic.name_key(composed) == logic.name_key(decomposed)


def test_clean_name_trims_and_requires():
    assert logic.clean_name("  Ana  ") == "Ana"
    with pytest.raises(ValidationError):
        logic.clean_name("   ")
    with pytest.raises(ValidationError):
        logic.clean_name("x" * 41)
    with pytest.raises(ValidationError):
        logic.clean_name(["Ana"])


def test_uniq_key_rules():
    assert logic.uniq_key("equipos", 3, 7, "ana") == "3:ana"
    assert logic.uniq_key("votacion", 3, 7, "ana") == "3:ana"
    assert logic.uniq_key("lista", 3, 0, "ana") == "3:ana"
    assert logic.uniq_key("turnos", 3, 7, "ana") == "3:7:ana"
    assert logic.uniq_key("traer", 3, 7, "ana") == "3:7"


# ---------------------------------------------------------------- ints

@pytest.mark.parametrize("value,expected", [(0, 0), (3, 3), ("4", 4), (" 5 ", 5), (2.0, 2), ("", 9), (None, 9)])
def test_clean_int_accepts(value, expected):
    assert logic.clean_int(value, "n", 0, 10, default=9) == expected


@pytest.mark.parametrize("value", [-1, 11, "abc", "1.5", 1.5, True, [], "-3"])
def test_clean_int_rejects(value):
    with pytest.raises(ValidationError):
        logic.clean_int(value, "n", 0, 10, default=0)


# ---------------------------------------------------------------- rsvp

def test_validate_rsvp_ok():
    r = logic.validate_rsvp({"name": " Ana ", "adults": "2", "kids": 1, "status": "si", "message": " ¡Felicidades! "})
    assert r == {"name": "Ana", "name_key": "ana", "adults": 2, "kids": 1, "status": "si", "message": "¡Felicidades!"}


def test_validate_rsvp_no_zeroes_people():
    r = logic.validate_rsvp({"name": "Ana", "adults": 3, "kids": 2, "status": "no"})
    assert (r["adults"], r["kids"]) == (0, 0)


def test_validate_rsvp_errors():
    with pytest.raises(ValidationError):
        logic.validate_rsvp({"name": "Ana", "status": "quizas"})
    with pytest.raises(ValidationError):
        logic.validate_rsvp({"name": "Ana", "status": "si", "adults": 0, "kids": 0})
    with pytest.raises(ValidationError):
        logic.validate_rsvp({"name": "Ana", "status": "si", "adults": 50})
    with pytest.raises(ValidationError):
        logic.validate_rsvp({"name": "Ana", "status": "si", "message": "x" * 501})
    with pytest.raises(ValidationError):
        logic.validate_rsvp("not a dict")


# ---------------------------------------------------------------- activities

def test_validate_activity_equipos():
    a = logic.validate_activity({
        "type": "equipos", "title": " Carrera ", "emoji": "🎈",
        "options": [
            {"label": "Azul", "color": "#7CB8F2", "max_people": "4"},
            {"label": "Rojo"},
            {"label": "   "},  # empty rows are dropped
        ],
    })
    assert a["title"] == "Carrera"
    assert [o["label"] for o in a["options"]] == ["Azul", "Rojo"]
    assert a["options"][0]["color"] == "#7cb8f2"
    assert a["options"][0]["max_people"] == 4
    assert a["options"][1]["color"].startswith("#")  # default color assigned
    assert a["options"][1]["max_people"] == 0


def test_validate_activity_needs_enough_options():
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "equipos", "title": "X", "options": [{"label": "Solo"}]})
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "votacion", "title": "X", "options": []})
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "traer", "title": "X"})


def test_validate_activity_rejects_bad_input():
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "fiesta", "title": "X"})
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "lista", "title": ""})
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "equipos", "title": "X",
                                 "options": [{"label": "A", "color": "red"}, {"label": "B"}]})
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "votacion", "title": "X",
                                 "options": [{"label": "Sí"}, {"label": "sí"}]})
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "votacion", "title": "X",
                                 "options": [{"label": str(i)} for i in range(21)]})


def test_validate_activity_turnos_default_one_person():
    a = logic.validate_activity({"type": "turnos", "title": "Pintacaras", "options": [{"label": "17:00"}]})
    assert a["options"][0]["max_people"] == 1
    with pytest.raises(ValidationError):
        logic.validate_activity({"type": "turnos", "title": "X", "options": [{"label": "17:00", "max_people": 0}]})


def test_validate_activity_lista_ignores_options_and_keeps_max():
    a = logic.validate_activity({"type": "lista", "title": "Decorar", "max_people": "5", "options": [{"label": "x"}]})
    assert a["options"] == [] and a["max_people"] == 5


def test_check_option_ids():
    opts = [{"id": 4, "label": "a"}, {"label": "new"}]
    logic.check_option_ids(opts, [4, 5])
    with pytest.raises(ValidationError):
        logic.check_option_ids([{"id": 99, "label": "x"}], [4, 5])


def test_seed_data_is_valid():
    seeds = logic.seed_activities()
    assert {s["type"] for s in seeds} == set(logic.TYPES)


# ---------------------------------------------------------------- capacity

def test_has_room():
    assert logic.has_room(0, 1)
    assert not logic.has_room(1, 1)
    assert logic.has_room(999, 0)  # 0 = unlimited


def test_full_messages():
    assert logic.full_message("equipos") == "Este equipo está completo"
    assert logic.full_message("turnos", 1) == "Este turno ya está ocupado"
    assert logic.full_message("traer") == "Ya lo trae otra persona 🙂"


# ---------------------------------------------------------------- teams

TEAMS = [{"id": 1, "max_people": 0}, {"id": 2, "max_people": 0}, {"id": 3, "max_people": 0}]


def test_pick_team_fewest():
    assert logic.pick_team(TEAMS, {1: 3, 2: 1, 3: 2}) == 2


def test_pick_team_random_on_ties():
    seen = {logic.pick_team(TEAMS, {1: 1, 2: 1, 3: 5}, rng=random.Random(s)) for s in range(50)}
    assert seen == {1, 2}


def test_pick_team_skips_full_and_excluded():
    teams = [{"id": 1, "max_people": 2}, {"id": 2, "max_people": 0}]
    assert logic.pick_team(teams, {1: 2, 2: 10}) == 2
    assert logic.pick_team(teams, {1: 0, 2: 10}, exclude=1) == 2
    assert logic.pick_team([{"id": 1, "max_people": 1}], {1: 1}) is None


@pytest.mark.parametrize("n", [0, 1, 5, 6, 7, 20])
def test_balance_teams_even(n):
    result = logic.balance_teams(list(range(n)), TEAMS, rng=random.Random(n))
    assert set(result) == set(range(n))
    sizes = [list(result.values()).count(t["id"]) for t in TEAMS]
    assert max(sizes) - min(sizes) <= 1


def test_balance_teams_respects_max():
    teams = [{"id": 1, "max_people": 1}, {"id": 2, "max_people": 0}]
    result = logic.balance_teams(list(range(5)), teams, rng=random.Random(1))
    assert list(result.values()).count(1) == 1
    assert list(result.values()).count(2) == 4


def test_balance_teams_too_many_players():
    teams = [{"id": 1, "max_people": 1}, {"id": 2, "max_people": 1}]
    with pytest.raises(ValidationError):
        logic.balance_teams([1, 2, 3], teams)


def test_balance_teams_is_random():
    outcomes = {tuple(sorted(logic.balance_teams([1, 2, 3, 4], TEAMS[:2], rng=random.Random(s)).items()))
                for s in range(30)}
    assert len(outcomes) > 1


# ---------------------------------------------------------------- totals / state

def test_rsvp_totals():
    rsvps = [
        {"status": "si", "adults": 2, "kids": 1},
        {"status": "tal_vez", "adults": 1, "kids": 2},
        {"status": "no", "adults": 0, "kids": 0},
    ]
    t = logic.rsvp_totals(rsvps)
    assert t["adults"] == 3 and t["kids"] == 3
    assert t["si"] == 1 and t["tal_vez"] == 1 and t["no"] == 1
    assert t["people_si"] == 3 and t["people_tal_vez"] == 3


def test_build_state_nests_options_and_signups():
    acts = [{"id": 1, "type": "equipos", "title": "T", "emoji": "", "description": "", "time_text": "",
             "location": "", "max_people": 0, "sort_order": 0, "created_by": "", "updated_at": ""}]
    opts = [{"id": 10, "activity_id": 1, "label": "Azul", "color": "#000000", "max_people": 0, "sort_order": 0},
            {"id": 11, "activity_id": 99, "label": "orphan", "color": "", "max_people": 0, "sort_order": 0}]
    sups = [{"id": 5, "activity_id": 1, "option_id": 10, "name": "Ana"}]
    state = logic.build_state(acts, opts, sups)
    assert len(state) == 1
    assert state[0]["options"][0]["signups"][0]["name"] == "Ana"
    assert state[0]["signups"][0]["option_id"] == 10
