"""The interface template a person chose (docs/features/ui-templates.md).

PUT /me/theme/template stores one of a fixed set of names beside the theme, for
the signed-in person, and neither it nor PUT /me/theme can wipe the other.
"""

from __future__ import annotations

import pytest

from app.api.auth import UI_TEMPLATES
from tests.test_workspaces import _as, team  # noqa: F401 - `team` is a fixture

THEME = {"preset": None, "background_color": "#101014", "primary_color": "#ffaa00",
         "accent_color": "#00ccaa", "font_family": "Sora"}


@pytest.fixture
def owner(team, test_user):  # noqa: F811
    return _as(test_user)


def _theme(client, headers) -> dict:
    return client.get("/me/theme", headers=headers).json()["theme"]


@pytest.mark.parametrize("name", UI_TEMPLATES)
def test_every_template_is_saved_and_read_back(client, owner, name):
    r = client.put("/me/theme/template", json={"template": name}, headers=owner)
    assert r.status_code == 200
    assert r.json() == {"template": name}
    assert _theme(client, owner)["ui_template"] == name


def test_an_unknown_name_is_refused_and_nothing_is_stored(client, owner):
    r = client.put("/me/theme/template", json={"template": "z"}, headers=owner)
    assert r.status_code == 422
    assert "ui_template" not in _theme(client, owner)


def test_saving_colours_keeps_the_template(client, owner):
    client.put("/me/theme/template", json={"template": "d"}, headers=owner)
    assert client.put("/me/theme", json=THEME, headers=owner).status_code == 200
    saved = _theme(client, owner)
    assert saved["ui_template"] == "d"
    assert saved["font_family"] == "Sora"


def test_choosing_a_template_keeps_the_colours(client, owner):
    client.put("/me/theme", json=THEME, headers=owner)
    client.put("/me/theme/template", json={"template": "e"}, headers=owner)
    saved = _theme(client, owner)
    assert saved["primary_color"] == "#ffaa00"
    assert saved["ui_template"] == "e"


def test_a_members_choice_is_their_own_not_the_owners(client, team, test_user):  # noqa: F811
    ws, people = team
    member = _as(people["sdr"], ws)
    assert client.put("/me/theme/template", json={"template": "g"},
                      headers=member).status_code == 200
    assert _theme(client, member)["ui_template"] == "g"
    assert "ui_template" not in _theme(client, _as(test_user))


def test_signed_out_is_refused(anon_client):
    assert anon_client.put("/me/theme/template", json={"template": "a"}).status_code == 401
