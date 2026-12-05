- How do declined invites reach the server?
- When are failed calendar calls repeated? Since only changes in the database are pushed, there is no upper limit to the time until the next push.
- In the future we will move some configuration and "schedule_leagues.csv" into the database too, so the schema will grow more complex. Should the database initialisation remain in the code (as in `DataBaseHandler.__enter__`) or should there be a initialisation script?


- We will migrate using a clean CalDAV calendar. No migration helpers are needed.
- Apply your suggested fix for the `{"matches": null}` bug
- Create a readme that explains the sync flow and the general app layout
- How can I store credentials safely without putting them in cleartext in .env files?
- How can we run tests locally for the database? The app will run on a hosting platform in production, the database will not be reachable from here.

