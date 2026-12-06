# Poll API registration and troubleshooting

Poll endpoints live in the dedicated `app/routes/polls.py` module. `app/main.py`
imports and includes this router independently of the general message routes.
This avoids relying on poll handlers being present in `messages.py` and makes
poll route registration explicit.

The browser creates polls with `POST /api/polls/create` and sends the target
conversation ID in the JSON body as `group_id`. The compatibility route
`POST /api/groups/{gid}/polls` is also available. Voting uses
`POST /api/polls/{poll_id}/vote`.

At startup, `app.main` checks that the create and vote routes are present. Any
missing route is logged as an error, but does not take the entire chat server
offline. A correctly installed build logs `Poll API routes registered
successfully`.

If the poll dialog returns `Not Found`, stop every running XACIONA/Uvicorn
process, then update the complete `app` directory from this release (including
`app/routes/polls.py`) and restart using the same virtual environment. Do not
copy only `main.py`; the new router module must also be present. Confirm the
console reports the successful route-registration message. A hard browser
refresh can then reload the matching frontend assets.
