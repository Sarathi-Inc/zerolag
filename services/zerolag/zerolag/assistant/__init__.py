"""The Assistant: one-off jobs from a chat, run as durable DBOS workflows in the API process.

`runtime` is the general job runtime (plan 5's AI employees reuse it): a job is an owner, an
agent identity, its first messages, a tool set and limits. `identity` is the per-owner
built-in agent the Assistant's jobs run as. `models` holds the tables.
"""
