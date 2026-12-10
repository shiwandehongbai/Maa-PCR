"""Real saved material for the cooking-event multi-round self-select flow.

The 2026-12-09 diagnostic stopped after an invitation because the reset picker
kept one of the invited portrait slots unrecognized.  The 2026-12-10 live frames
are the same flow captured end to end: selected picker -> reset picker (no JOINED
in between) -> batch 角色加入 listing every invited role.  The owned-party counter
is the recognition-independent proof that the invitation was applied.

The PNGs are ADB captures, so they cover page/HUD recognition; the successor
decision is replayed from the production observations recorded live, where the
portrait identities are the ones Maa actually read.
"""
import copy
import json
from pathlib import Path

import pytest

from pcr_maa import native
from pcr_maa.labyrinth.character_recognition import MaaCharacters
from pcr_maa.labyrinth.rewards import free_role_successor
from pcr_maa.replay import SavedImages
from test_labyrinth_character_port import offline

DATA = Path(__file__).resolve().parent / "data"


def _read_frames(tmp_path, monkeypatch, requests):
    monkeypatch.setattr(native, "RUNTIME", tmp_path / "native")
    resource = native.load_resource()
    characters = None
    result = {}
    for key, name, page, times in requests:
        controller = SavedImages([[native.read_image(DATA / name)]])
        tasker = native.bind(resource, controller)
        if characters is None:
            characters = MaaCharacters(tasker)
        else:
            characters.tasker = tasker
        detail = None
        try:
            for _ in range(times):
                detail, _ = characters.run("Read", dict(mode="read", page=page))
        finally:
            assert native.wait_job(tasker.post_stop(), seconds=10).succeeded
        result[key] = detail
    return result


def test_saved_frames_keep_page_and_party_counter_recognizable(tmp_path, monkeypatch, offline):
    frames = _read_frames(tmp_path, monkeypatch, [
        ("diagnostic", "labyrinth-free-role-diagnostic-20261209.png", "opening", 1),
        ("selected", "labyrinth-cooking-select-20261210.png", "opening", 1),
        ("actual", "labyrinth-cooking-next-picker-20261210.png", "opening", 2),
        ("joined", "labyrinth-cooking-joined-20261210.png", "joined", 1),
    ])

    # Failed run's frame: fresh picker, owned-party counter 31, three cards the
    # recognizer cannot identify (the old structural proof lost its anchors).
    diagnostic = frames["diagnostic"]
    assert diagnostic["count"] == 0 and diagnostic["required_count"] == 1
    assert diagnostic["selected"] == [] and diagnostic["filter"] == "ALL"
    assert diagnostic["party_count"] == 31
    assert [index for index, card in enumerate(diagnostic["cards"])
            if not card["trusted"]] == [14, 19, 23]

    # Live multi-round flow: 1/1 selected round with 角色 33, the reset picker
    # with 角色 34, and the batch 角色加入 listing both invited roles.
    selected = frames["selected"]
    assert selected["count"] == 1 and selected["required_count"] == 1
    assert selected["party_count"] == 33
    actual = frames["actual"]
    assert actual["count"] == 0 and actual["selected"] == []
    assert actual["stable"] is True and actual["party_count"] == 34
    assert frames["joined"]["roles_joined"] == ["1066", "1040"]


def test_recorded_multi_round_successor_accepts_the_reset_picker():
    fixture = json.loads((DATA / "labyrinth-cooking-observations-20261210.json")
                         .read_text(encoding="utf-8"))
    before, actual = fixture["before"], fixture["actual"]
    invited = set(fixture["invited"])
    assert before["count"] == 1 and before["selected"] == ["1066"]
    assert before["party_count"] == 33
    assert actual["count"] == 0 and actual["party_count"] == 34
    accepted, detail = free_role_successor(before, actual, invited)
    assert accepted is True and detail == ""

    # Same real pair with the replacement portrait unrecognized (the diagnostic
    # condition): both structural proofs fail and only the counter accepts.
    slot = [index for index, card in enumerate(before["cards"])
            if card["character_id"] == "1066"][0]
    weakened = copy.deepcopy(actual)
    weakened["cards"][slot].update(character_id=None, trusted=False)
    accepted, detail = free_role_successor(before, weakened, invited)
    assert accepted is True and detail == "角色数 33→34"
    assert fixture["joined_roles"] == ["1066", "1040"]
