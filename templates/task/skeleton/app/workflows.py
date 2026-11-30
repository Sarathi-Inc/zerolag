"""The task workflows, declared with `durable.workflow` and `durable.step`.

main.py imports this module at the top, so every workflow is declared before
`Durable.launch()` registers them with DBOS. A workflow's name is its function's name and
is kept in DBOS's journal: never rename one within a template major.

The research and batch workflows arrive in later steps.
"""
