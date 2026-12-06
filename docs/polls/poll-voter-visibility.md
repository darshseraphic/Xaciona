# Poll voter visibility

Polls support two visibility modes:

- **Named voting** (`anonymous_vote = 0`, the default): group members can open **Show Votes** to see each option ranked by vote count and the display name / username of voters who selected it.
- **Anonymous voting** (`anonymous_vote = 1`): the **Show Votes** control is not rendered and the voter-detail API rejects requests. Option totals and the current viewer's own selection remain visible in the poll card.

The `polls.anonymous_vote` column is added through a forward-only migration. Existing polls receive `0`, preserving named-vote behaviour.

## API

- `GET /api/polls/{poll_id}/votes` returns option results ranked by vote count and voter identities. Only active group members can access it. Anonymous polls return `403`.
- `POST /api/polls/{poll_id}/vote` remains the voting endpoint.
- Both poll creation routes accept `anonymous_vote: boolean`; omitted values default to `false`.
