# Answer quality

- **Feedback.** Anyone who can read an answer can rate it (thumbs up or down, reasons for a
  down rating, an optional note); one rating per user and answer, changed or removed at will.
  Reviewers (`feedback.read`) see a list and counts per model, only for answers they may read
  themselves: private sessions and withheld answers never show up.
- **Evaluation set.** Cases (a question, what retrieval should find or that nothing relevant
  exists, and optionally the facts a good answer states and notes for the judge) are kept in the database, exported to and imported from YAML, and can be drafted
  from a piece of feedback. Expected documents must be live shared documents.
- **Runs.** A run works as a reader of shared documents only: nobody's personal document is ever searched. The chosen provider's AT Field
  applies. Metrics: recall at 5 and 10, MRR and off-topic rejection, overall and by kind.
  One run at a time; it runs in the background and ends `done`, `failed` or
  `stopped_budget`. Runs record whether re-ranking was on. `DELETE /api/v1/evaluation/runs/{id}`
  (`evaluation.manage`, audited) removes a finished run and its results; one still going
  answers `409 run_in_progress`.
- **Answers with a judge.** A `retrieval` run makes no provider call. An `answer` run also
  writes an answer to every case with the chosen provider and model, and has a second model,
  the judge (`MAGI_EVAL_JUDGE_PROVIDER` and `MAGI_EVAL_JUDGE_MODEL`; unset: not available),
  score its faithfulness to the passages and its coverage of the expected facts, 0 to 1.
  The AT Field and the TLP policy apply to the judge too: passages its provider may not read
  are left out before the answer is written (`judge_partial`), and if it may read none it is
  not asked (`judge_skipped`). Expected facts and notes reach the judge only while every
  expected document of the case is shared and open to its provider (`judge_partial`
  otherwise), and are hidden in the case and its export once one is no longer shared. The
  facts of a case with no expected document are sent as written: do not put restricted
  information there. A reply that is not the expected JSON after three attempts is
  `judge_failed`. An exhausted monthly budget stops the run and keeps what is done. Answers
  and reasons are hidden once a document behind them is no longer shared. A judge saved in
  the web app is checked at once (both keys, a usable provider, one of its models). A run
  carries its `steps` (`search`, `answer`, `judge`, `save`, each with `done` and `total`),
  and the notification stream sends `evaluation.progress` with the run id to those who may
  read runs.
- **Summary of older turns.** When the history of a session no longer fits
  `MAGI_CHAT_HISTORY_TOKEN_BUDGET`, the session's model summarizes the older turns, from the
  turns alone. That is one more paid call to that model from time to time;
  `MAGI_HISTORY_SUMMARY_ENABLED=false` (also editable in the web app) switches it off, and
  older turns are then left out. `GET /api/v1/sessions/{id}/summary` returns the latest one the caller may read.
  A summary carries the sources of every answer in it: a reader who may not read one of those
  answers does not get it, and it is not sent to a provider, or for a user, that may not
  read one of those documents (another is written from the turns that may be used).
- **Suggested questions.** With `MAGI_SUGGESTIONS_ENABLED` (default off; each session can
  switch it off) a second small call proposes up to three follow-up questions after an answer
  based on documents. They are plain text, withheld with the answer, and never sent by
  themselves.

```bash
python -m magi.cli eval run [--label <text>] [--provider <id>]   # prints the metrics table
python -m magi.cli eval run --mode answer --provider <id> --model <name>
python -m magi.cli eval export cases.yaml
python -m magi.cli eval import cases.yaml
```

Permissions: `feedback.read` (review list), `evaluation.read` and `evaluation.manage` (cases
and runs; both also need `documents.read_shared`). Administrators hold all three, editors
`evaluation.read`.
