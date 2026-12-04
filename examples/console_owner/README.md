# Owner sign-in in Meta Console

This review example uses the released Meta 0.9.19 browser shell. The embedding
host serves panel.js as a same-origin module and registers its path in
console_config.panel_modules. The panel uses ConsolePanelContext.request, whose
default transport sends the host's same-origin session cookie. The server must
resolve the human and active realm using the same authenticated session as
/console/experience. Return no scope for revoked sessions or viewers lacking owner-input permission. Browser-supplied authority and conversation headers are
locators and cannot grant permission.

The trusted job host registers an immutable Binding from its execution and
broker request. The view verifies the live target before presenting it.
Consumption rechecks the session, verifies the target and claims the ticket
before private delivery. The delivery callback must fence the live job, lease,
observation, origin and expiry again at the effect boundary. Return only after
a definitive filled receipt. An exception leaves the ticket consumed with
unknown outcome. Continue the job using its own broker status and receipt.

The example keeps grants in one server process and drops them on restart.
Registration, target verification, authenticated session resolution and private
delivery are host-side interfaces. The test provides these implementations with
synthetic sessions, a deterministic broker and a fake login site. Production
Rust gateway authentication, broker delivery and durable scheduler wakeup still
require an embedding-host integration. Keep request-body logging and tracing
disabled on the private HTTP path.

From Meerkat Computer, with the locked development dependencies installed:

```sh
META_SOURCE=../meerkat CHROMIUM_EXECUTABLE=/usr/bin/chromium \
  .venv/bin/pytest -q -o addopts= examples/console_owner/test_handoff.py
```

The test serves the stock HTML, CSS and JavaScript directly from upstream Git
commit 36533a7c8a5f7d12875c1fe512daf56a5332fe44 in lukacf/meerkat (tag meta-v0.9.19). It opens /console at 390 by
844 pixels, uses the sidebar and exercises tab reconnection, one-time submission
and post-delivery refresh. A separate fixture job receives the status and
submits its original browser tab to the synthetic site's verification endpoint.
