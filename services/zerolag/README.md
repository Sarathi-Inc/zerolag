# Zerolag API: knowledge

Uploads to a knowledge base become rows in `knowledge.ingest_jobs` and run in the API process
(`zerolag/knowledge/jobs.py`): at most 2 running jobs per account and 4 per process.

**Run one API process.** The limits are counted in memory and, at startup, every `running` job is
put back in the queue, which would take jobs from a second process. `claimed_by`
(`hostname:pid`) on a job row says which process ran it. Running several API workers needs a
claim lease first.

Each graph job gets its own `knowledge` model token, revoked when the job ends, so extraction is
metered and held to the owner's daily cap through the gateway.
