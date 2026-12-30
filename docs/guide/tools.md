# Tools and autonomous answers

The model can look further by itself while it answers. An answer is then a run of steps: one
call to the model each, with the results of the tools it asked for added to the next one. The
last step writes the answer. The built-in tools are:

| Tool | What it does |
|---|---|
| `search_knowledge` | the search of a question, with other words |
| `read_document` | a section, or a range of characters, of one document |
| `lookup_entity` | the documents that mention an IP address, a hash, a CVE and so on |
| `ask_user` | a question with two to four options; the run waits for the reply |
| `set_verdict` | verdict, confidence and severity of the incident, kept with their history |

- **Rights.** Tools work as the person who has the answer written, with the visibility rules,
  the collections and the exclusions of the session and the AT Field of an ordinary question.
  What a tool finds becomes a source of the answer: whoever may not read it gets the answer,
  its steps and its events withheld.
- **AT Field.** A tool whose results may not go to the provider is not offered to it. Every
  result is checked when it arrives and again before each call to the model.
- **Confirmations.** A tool that changes something outside MAGI waits until a participant with
  write level and `sessions.tools.approve` allows it: once, or for the rest of the session. An
  API key never can. What runs is exactly what was shown: a tool that changed meanwhile asks
  again. An approval for the session is deleted when who gave it leaves the session or loses the
  right to give it. Holders of `settings.manage` (for the tools of Nik, `integrations.manage`) can
  switch tools off, or mark a write tool as safe so that it does not ask; the mark is lost when the tool changes. What cannot be undone is
  confirmed call by call. No built-in tool changes anything outside MAGI.
- **Effect not known.** A write that began and whose end could not be recorded is said to be so,
  to the model and to people. That very call is not made again unless a person confirms it.
- **Who sees a call.** Its arguments and its result are for who holds the permission of the tool
  and may read the documents behind it.
- **Tools of other sources.** They are off until an administrator switches them on, one by one
  or, but for Nik, a whole source at once. An administrator can make them stricter than declared, never less.
- **Limits.** Steps, minutes, size of the context, tokens of all the steps together, time spent
  waiting for people, the monthly budget, and the same call made three times; at most five
  questions to people. The answer says which limit ended it and can be continued. Steps are few
  unless the owner turns autonomy on for the session; it counts while both the owner and who asks
  hold `sessions.autonomy`, and never for questions asked with an API key. Without autonomy an
  answer takes at most 5 steps, with it 50 (`MAGI_TOOL_STEPS_DEFAULT`, up to 500), and 80 for
  the verdict below. A session can have its own limit with autonomy, which replaces the last two:
  its owner, holding `sessions.autonomy`, sets it up to the default, and only a holder of
  `settings.manage` above it, up to 500.
- **Verdict.** Only the answer that sets a verdict of true positive, of high or critical severity
  and sure enough (`MAGI_VERDICT_CONFIDENCE_FLOOR`), may take more steps (`MAGI_TOOL_STEPS_INVESTIGATION`,
  never fewer than the default), unless the session has its own limit. Anybody who may write in
  the session can correct the verdict: theirs stands against the answer being written.
- **Waiting.** An answer that waits for a person still runs: it holds the session, counts among
  the running answers of who asked, and can be stopped. After a restart of the server it waits
  again, until the same time ([Restarts and upgrades](../admin/upgrades.md)).
- **Models.** A model that cannot call tools answers without them, and the answer says so. Tools
  are left out also when declaring them would take over a quarter of the context.
