"""Poll creation and voting endpoints. Kept separate from message routes so
poll APIs are explicitly registered and cannot be lost with message-route edits.
"""
from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()


class PollIn(core.BaseModel):
    question: str = core.Field(min_length=1, max_length=300)
    options: list[str]
    allow_multiple: bool = False
    anonymous_vote: bool = False


class PollCreateIn(PollIn):
    group_id: int


class PollVoteIn(core.BaseModel):
    option_ids: list[int]


async def _create_poll_for_group(gid: int, body: PollIn, user: dict):
    """Create a poll message and its options in one database transaction."""
    question = body.question.strip()
    options = [str(option).strip() for option in body.options]
    if not question:
        raise core.HTTPException(422, "Enter a poll question")
    if len(options) < 3:
        raise core.HTTPException(422, "A poll needs at least three options")
    if len(options) > 20:
        raise core.HTTPException(422, "A poll can have at most twenty options")
    if any(not option for option in options):
        raise core.HTTPException(422, "Poll options cannot be empty")
    if any(len(option) > 120 for option in options):
        raise core.HTTPException(422, "Poll options must be 120 characters or fewer")
    if len({option.casefold() for option in options}) != len(options):
        raise core.HTTPException(422, "Poll options must be unique")

    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        group, role = core.require_member(c, gid, user)
        if not core.can_post(group, role, user):
            raise core.HTTPException(403, "You don't have permission to create a poll here")
        message = core.store_message(c, gid, user["id"], question)
        poll_id = c.execute(
            "INSERT INTO polls (message_id,question,allow_multiple,anonymous_vote,created_at) VALUES (?,?,?,?,?) RETURNING id",
            (message["id"], question, int(body.allow_multiple), int(body.anonymous_vote), core.now()),
        ).lastrowid
        c.executemany(
            "INSERT INTO poll_options (poll_id,label,position) VALUES (?,?,?)",
            [(poll_id, label, position) for position, label in enumerate(options)],
        )
        member_ids = core.member_ids(c, gid)
    await core.hub.send_to_users(member_ids, {"type": "message_refresh", "group_id": gid})
    return {"ok": True, "message_id": message["id"], "poll_id": poll_id}


@router.post("/api/groups/{gid}/polls")
async def create_poll(gid: int, body: PollIn, user: dict = core.Depends(core.current_user)):
    return await _create_poll_for_group(gid, body, user)


@router.post("/api/polls/create")
async def create_poll_from_body(body: PollCreateIn, user: dict = core.Depends(core.current_user)):
    """Create a poll using a body-supplied group ID."""
    return await _create_poll_for_group(body.group_id, body, user)


@router.get("/api/polls/{poll_id}/votes")
async def poll_vote_details(poll_id: int, user: dict = core.Depends(core.current_user)):
    """Return ranked poll results and voter identities to members of the poll's group."""
    with core.db() as c:
        poll = c.execute(
            "SELECT p.id,p.message_id,p.anonymous_vote FROM polls p WHERE p.id=?",
            (poll_id,),
        ).fetchone()
        if not poll:
            raise core.HTTPException(404, "Poll not found")
        message, _group, _role = core._message_for_member(c, poll["message_id"], user)
        if message["message_deleted_at"] or message["moderation_label"]:
            raise core.HTTPException(409, "This poll is no longer available")
        if poll["anonymous_vote"]:
            raise core.HTTPException(403, "This poll is anonymous; voter details are hidden")

        rows = c.execute(
            "SELECT po.id AS option_id, po.label, po.position, "
            "u.id AS user_id, u.username, u.display_name "
            "FROM poll_options po "
            "LEFT JOIN poll_votes pv ON pv.option_id=po.id AND pv.poll_id=po.poll_id "
            "LEFT JOIN users u ON u.id=pv.user_id "
            "WHERE po.poll_id=? "
            "ORDER BY po.position, po.id, u.display_name COLLATE NOCASE, u.username COLLATE NOCASE",
            (poll_id,),
        ).fetchall()

        by_option = {}
        for row in rows:
            item = by_option.setdefault(row["option_id"], {
                "id": row["option_id"], "label": row["label"],
                "position": row["position"], "votes": 0, "voters": [],
            })
            if row["user_id"] is not None:
                item["voters"].append({
                    "id": row["user_id"],
                    "username": row["username"],
                    "display_name": row["display_name"] or row["username"],
                })
                item["votes"] += 1

        ranked = sorted(by_option.values(), key=lambda item: (-item["votes"], item["position"], item["id"]))
        return {"ok": True, "anonymous": False, "options": ranked,
                "total_voters": c.execute(
                    "SELECT COUNT(DISTINCT user_id) FROM poll_votes WHERE poll_id=?", (poll_id,)
                ).fetchone()[0]}


@router.post("/api/polls/{poll_id}/vote")
async def vote_in_poll(poll_id: int, body: PollVoteIn, user: dict = core.Depends(core.current_user)):
    option_ids = list(body.option_ids)
    if len(option_ids) > 20 or len(set(option_ids)) != len(option_ids):
        raise core.HTTPException(422, "Choose valid poll options")
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        poll = c.execute(
            "SELECT p.id,p.message_id,p.allow_multiple FROM polls p WHERE p.id=?",
            (poll_id,),
        ).fetchone()
        if not poll:
            raise core.HTTPException(404, "Poll not found")
        message, group, _role = core._message_for_member(c, poll["message_id"], user)
        if message["message_deleted_at"] or message["moderation_label"]:
            raise core.HTTPException(409, "This poll is no longer available")
        if not poll["allow_multiple"] and len(option_ids) > 1:
            raise core.HTTPException(422, "This poll allows only one choice")
        valid_ids = {row["id"] for row in c.execute(
            "SELECT id FROM poll_options WHERE poll_id=?", (poll_id,)
        ).fetchall()}
        if any(option_id not in valid_ids for option_id in option_ids):
            raise core.HTTPException(422, "One or more selected options do not belong to this poll")

        # Replace the complete selection set atomically to avoid duplicate votes.
        c.execute("DELETE FROM poll_votes WHERE poll_id=? AND user_id=?", (poll_id, user["id"]))
        c.executemany(
            "INSERT INTO poll_votes (poll_id,option_id,user_id,created_at) VALUES (?,?,?,?)",
            [(poll_id, option_id, user["id"], core.now()) for option_id in option_ids],
        )
        member_ids = core.member_ids(c, group["id"])
    await core.hub.send_to_users(member_ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}
