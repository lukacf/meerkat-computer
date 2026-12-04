# Focused secure sign-in prototype

This is an opt-in operator UI prototype. It does not expose the broker or
grant a phone or an agent any new permissions. Use a fixture broker with a
synthetic login. From an already approved operator connection, open
`/credentials?view=handoff#<request-id>`. The fragment is a request ID, **not**
a credential. The view still asks for the existing operator token. Do not copy
that token into chat or links or distribute it to guests.

The UI loads only the linked, operator-authorized request. It shows the exact
origin, requesting identity, computer, and expiry. It only offers one-time
input, never saving to the library. Delivery means the form fields were filled,
not that the site authenticated. The existing job must use its normal safe
status receipt, submit when appropriate, and verify sign-in itself.

For a real mobile handoff, the next slice is an authenticated owner-facing
request card with request-specific authorization and an expiry. A push may
carry a request reference, never a secret or broker operator token. Keep the
broker private. Qualify wrong-owner, changed-origin, expired, and replay cases
with synthetic credentials before enabling the flow for HomeCore. Automatic
job wakeup and live browser takeover are not part of this prototype.
