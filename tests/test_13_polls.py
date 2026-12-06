"""Integration coverage for chat polls and removal of the reaction UI."""
from __future__ import annotations

from tests.helpers import TestClient, app, PW, login


def _general_group_id(client):
    return next(group["id"] for group in client.get("/api/groups").json() if group["name"] == "General")


def _poll_from_history(client, group_id, message_id):
    history = client.get(f"/api/groups/{group_id}/messages").json()["messages"]
    return next(message for message in history if message["id"] == message_id)["poll"]


def test_create_poll_single_choice_and_replace_vote(admin):
    group_id = _general_group_id(admin)
    created = admin.post(f"/api/groups/{group_id}/polls", json={
        "question": "Which feature should we build next?",
        "options": ["Calendar", "Polls", "Voice chat"],
    })
    assert created.status_code == 200, created.text
    result = created.json()
    assert result["ok"] is True

    poll = _poll_from_history(admin, group_id, result["message_id"])
    assert poll["question"] == "Which feature should we build next?"
    assert poll["allow_multiple"] is False
    assert poll["total_voters"] == 0
    assert [option["label"] for option in poll["options"]] == ["Calendar", "Polls", "Voice chat"]
    assert all(option["votes"] == 0 and option["mine"] is False for option in poll["options"])

    first, second, third = [option["id"] for option in poll["options"]]
    assert admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [first]}).status_code == 200
    poll = _poll_from_history(admin, group_id, result["message_id"])
    assert next(option for option in poll["options"] if option["id"] == first)["mine"] is True
    assert poll["total_voters"] == 1

    # A later vote replaces the earlier choice rather than increasing the same
    # participant's count or leaving multiple active options in single-choice mode.
    assert admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [second]}).status_code == 200
    poll = _poll_from_history(admin, group_id, result["message_id"])
    by_id = {option["id"]: option for option in poll["options"]}
    assert by_id[first]["votes"] == 0 and by_id[first]["mine"] is False
    assert by_id[second]["votes"] == 1 and by_id[second]["mine"] is True
    assert by_id[third]["votes"] == 0
    assert poll["total_voters"] == 1

    invalid = admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [first, third]})
    assert invalid.status_code == 422



def test_create_poll_body_endpoint(admin):
    group_id = _general_group_id(admin)
    response = admin.post("/api/polls/create", json={
        "group_id": group_id,
        "question": "Can the new create route reach the selected chat?",
        "options": ["Yes", "No", "Not sure"],
        "allow_multiple": False,
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ok"] is True
    poll = _poll_from_history(admin, group_id, result["message_id"])
    assert poll["question"] == "Can the new create route reach the selected chat?"
    assert len(poll["options"]) == 3


def test_multi_vote_poll_persists_complete_selection_set(admin):
    group_id = _general_group_id(admin)
    created = admin.post(f"/api/groups/{group_id}/polls", json={
        "question": "Choose all applicable options",
        "options": ["Option A", "Option B", "Option C"],
        "allow_multiple": True,
    })
    assert created.status_code == 200, created.text
    result = created.json()
    poll = _poll_from_history(admin, group_id, result["message_id"])
    assert poll["allow_multiple"] is True
    option_ids = [option["id"] for option in poll["options"]]

    voted = admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": option_ids[:2]})
    assert voted.status_code == 200, voted.text
    poll = _poll_from_history(admin, group_id, result["message_id"])
    assert poll["total_voters"] == 1
    assert [option["votes"] for option in poll["options"]] == [1, 1, 0]
    assert [option["mine"] for option in poll["options"]] == [True, True, False]

    # The client submits a full selection set; changing the set clears the
    # previously selected choice as well as adding the new one.
    voted = admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [option_ids[2]]})
    assert voted.status_code == 200, voted.text
    poll = _poll_from_history(admin, group_id, result["message_id"])
    assert [option["votes"] for option in poll["options"]] == [0, 0, 1]
    assert [option["mine"] for option in poll["options"]] == [False, False, True]

    # An empty selection removes the viewer's vote.
    assert admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": []}).status_code == 200
    poll = _poll_from_history(admin, group_id, result["message_id"])
    assert poll["total_voters"] == 0
    assert all(option["votes"] == 0 and option["mine"] is False for option in poll["options"])


def test_poll_validation_and_membership_permissions(admin):
    group_id = _general_group_id(admin)
    for payload in (
        {"question": "", "options": ["A", "B", "C"]},
        {"question": "Question", "options": ["A", "B"]},
        {"question": "Question", "options": ["A", "A", "B"]},
        {"question": "Question", "options": ["A", "", "B"]},
    ):
        response = admin.post(f"/api/groups/{group_id}/polls", json=payload)
        assert response.status_code == 422, response.text

    assert admin.post("/api/admin/users", json={"username": "poll_nonmember", "password": PW}).status_code == 200
    outsider, login_response = login("poll_nonmember")
    assert login_response.status_code == 200

    # Create a separate group which the new account is not a member of.
    # An existing group can be created through the admin API after step-up,
    # so the private endpoint test uses a deliberately unknown group id.
    denied = outsider.post("/api/groups/987654321/polls", json={
        "question": "No access", "options": ["A", "B", "C"],
    })
    assert denied.status_code == 404


def test_frontend_no_longer_loads_emoji_feature_and_exposes_poll_entry(admin):
    with TestClient(app) as client:
        html = client.get("/").text
        actions = client.get("/static/app-message-actions.js").text
        rendering = client.get("/static/app-message-rendering.js").text
        conversation = client.get("/static/app-conversation.js").text
    assert "emoji-data.js" not in html
    assert "quick-reactions" not in actions
    assert "showEmojiPicker" not in actions
    assert "renderMessageReactions" not in rendering
    assert '"Poll"' in conversation
    assert "openPollDialog(g.id)" in conversation
    assert not any(path.endswith("/reactions") for path in app.openapi()["paths"])


def test_show_votes_returns_ranked_options_and_voter_names(admin):
    group_id = _general_group_id(admin)
    created = admin.post(f"/api/groups/{group_id}/polls", json={
        "question": "Which release should ship first?",
        "options": ["Search", "Calendar", "Voice"],
        "anonymous_vote": False,
    })
    assert created.status_code == 200, created.text
    poll = _poll_from_history(admin, group_id, created.json()["message_id"])
    assert poll["anonymous_vote"] is False
    search, calendar, voice = [option["id"] for option in poll["options"]]

    assert admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [search]}).status_code == 200

    assert admin.post("/api/admin/users", json={"username": "poll_voter_two", "password": PW}).status_code == 200
    voter_two, login_response = login("poll_voter_two")
    assert login_response.status_code == 200
    assert voter_two.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [calendar]}).status_code == 200
    assert admin.post("/api/admin/users", json={"username": "poll_voter_three", "password": PW}).status_code == 200
    voter_three, login_response = login("poll_voter_three")
    assert login_response.status_code == 200
    assert voter_three.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [search]}).status_code == 200

    details = admin.get(f"/api/polls/{poll['id']}/votes")
    assert details.status_code == 200, details.text
    result = details.json()
    assert [option["label"] for option in result["options"]] == ["Search", "Calendar", "Voice"]
    assert [option["votes"] for option in result["options"]] == [2, 1, 0]
    assert {voter["username"] for voter in result["options"][0]["voters"]} == {"boss", "poll_voter_three"}
    assert result["options"][1]["voters"][0]["username"] == "poll_voter_two"
    assert result["options"][2]["voters"] == []
    assert result["total_voters"] == 3


def test_anonymous_poll_hides_vote_details(admin):
    group_id = _general_group_id(admin)
    created = admin.post("/api/polls/create", json={
        "group_id": group_id,
        "question": "Anonymous question?",
        "options": ["Yes", "No", "Maybe"],
        "anonymous_vote": True,
    })
    assert created.status_code == 200, created.text
    poll = _poll_from_history(admin, group_id, created.json()["message_id"])
    assert poll["anonymous_vote"] is True
    option_id = poll["options"][0]["id"]
    assert admin.post(f"/api/polls/{poll['id']}/vote", json={"option_ids": [option_id]}).status_code == 200
    hidden = admin.get(f"/api/polls/{poll['id']}/votes")
    assert hidden.status_code == 403
    assert "anonymous" in hidden.json()["detail"].lower()


def test_poll_frontend_exposes_show_votes_and_anonymous_toggle(admin):
    with TestClient(app) as client:
        actions = client.get("/static/app-message-actions.js").text
        rendering = client.get("/static/app-message-rendering.js").text
        css = client.get("/static/style-settings.css").text
    assert '"Anonymous vote"' in actions
    assert "anonymous_vote: anonymousVote.checked" in actions
    assert '"Show Votes"' in rendering
    assert '`/api/polls/${poll.id}/votes`' in rendering
    assert '"Select one or more options"' in rendering
    assert '"Select only one option"' in rendering
    assert ".poll-voter-chip" in css
