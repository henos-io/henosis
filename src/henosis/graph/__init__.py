"""Graph store DML + the `henosis sync` edge pipeline.

The graph tables' *DDL* lives in `ontology/store.py`
(`ensure_sync_and_graph_tables`) because that module owns the
"`compile` never touches sync_state/graph_*" invariant. This package owns
the *writes* (`store`) and the sync orchestration (`sync`).
"""
