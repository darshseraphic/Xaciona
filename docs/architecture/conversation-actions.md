# Conversation List Actions

XACIONA stores conversation preferences per user so archive, pin, favourite, unread, clear and delete actions do not change another participant's view.

## Per-user state

`conversation_user_state` is keyed by `(user_id, group_id)` and stores:

- `archived_at`: whether the conversation is in that user's archive.
- `pinned_at`: the user's pin order; the backend enforces a maximum of four pinned conversations.
- `favorite`: whether the user has starred the conversation.
- `manual_unread` and `last_read_message_id`: the manual unread marker and read position.
- `hidden_at`: whether the user has locally deleted the conversation from their list.

`message_user_hidden` stores per-message visibility for personal Clear chat and Delete chat operations. It is deliberately separate from the legacy `message_user_deletions` table, whose records must not hide message history or affect message authorization.

## API actions

- `POST /api/groups/{id}/archive` and `DELETE /api/groups/{id}/archive`
- `POST /api/groups/{id}/pin` and `DELETE /api/groups/{id}/pin`
- `POST /api/groups/{id}/favorite` and `DELETE /api/groups/{id}/favorite`
- `POST /api/groups/{id}/unread` and `POST /api/groups/{id}/read`
- `POST /api/groups/{id}/clear`
- `DELETE /api/groups/{id}/local`
- `POST /api/groups/{id}/exit`

The group-list endpoint accepts `?archived=true` to return the signed-in user's archived conversations and includes unread counts, pin state and favourite state.

## Clear and delete semantics

- A regular member's Clear chat hides existing messages only for that member. Other group members retain their history.
- A group administrator or global administrator can clear a group's messages and attached files for everyone after a fresh, session-bound step-up verification grant.
- Delete chat is always local, including when the actor is an administrator. A new incoming message may make a locally deleted conversation reappear, but previously hidden messages remain hidden.
- Global clear is audited and sent to active members through the existing conversation refresh event.

## Leaving a group

Leaving removes the current user from `members` and their personal conversation state. A snapshot is written to `group_member_events`. The member-events endpoint is restricted to current group managers; ordinary members do not receive a departure message or event details.

## Navigation behavior

Desktop retains the 80px primary navigation rail and its Archive entry. Mobile uses a separate five-button bottom navigation with five equal grid columns: Messages, Calls, Groups, Media and Profile. Archive is not a bottom-navigation item on mobile; it remains accessible through the Archived conversation filter, which also displays an unread indicator.
