# Working with Nik

MAGI can work on the incidents of [Nik](https://n36l3c7.github.io/Nik/). An administrator sets the
connection up: see [Nik integration](../admin/nik-integration.md). Verdicts and confirmations are
described under [Tools and autonomous answers](tools.md).

**The Nik tab of a session.** The side panel of a session has a tab "Nik" once one of its
answers called Nik. It lists every such call of the answers the reader may read, oldest first and
filtered by category (queries, incidents and alerts, searches, actions), with its arguments,
outcome, who confirmed it and a link to Nik. A result that is a list is shown as a table of at
most 200 rows and 30 columns, which can be copied as CSV; one incident or alert as its fields.
The model never receives this view: it gets only the result text, as before.

The view is withheld like the result text. It takes reading the session and, for the arguments
and the results, `integrations.nik.use`: anyone else sees only that there was a call. **Sharing a
session shows the other person the Nik data fetched in it, whatever their own rights in Nik
are.**
