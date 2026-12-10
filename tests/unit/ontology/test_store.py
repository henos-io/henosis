from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from henosis.ontology import store


@pytest.fixture
def con(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    connection = store.open_store(store.default_ontology_path(tmp_path))
    store.rebuild_ontology_schema(connection)
    store.ensure_sync_and_graph_tables(connection)
    yield connection
    connection.close()


def test_default_ontology_path(tmp_path: Path) -> None:
    assert store.default_ontology_path(tmp_path) == tmp_path / ".henosis" / "ontology.duckdb"


def test_open_store_creates_parent_dir(tmp_path: Path) -> None:
    path = tmp_path / ".henosis" / "ontology.duckdb"
    assert not path.parent.exists()
    connection = store.open_store(path)
    assert path.parent.exists()
    connection.close()


def test_rebuild_is_idempotent_and_replaces_data(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_connection(con, store.ConnectionRow("a", "sqlite", {"path": "a.db"}))
    assert len(store.list_connections(con)) == 1

    store.rebuild_ontology_schema(con)
    assert store.list_connections(con) == []

    store.insert_connection(con, store.ConnectionRow("b", "sqlite", {"path": "b.db"}))
    assert [c.name for c in store.list_connections(con)] == ["b"]


def test_sync_state_survives_rebuild(con: duckdb.DuckDBPyConnection) -> None:
    """The entire point of splitting sync_state out of entity_data_sources:
    a compile must never wipe sync watermarks."""
    store.update_sync_watermark(con, "Well")
    watermark_before = store.get_sync_watermark(con, "Well")
    assert watermark_before is not None

    store.rebuild_ontology_schema(con)
    store.ensure_sync_and_graph_tables(con)

    assert store.get_sync_watermark(con, "Well") == watermark_before


def test_graph_tables_survive_rebuild(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("INSERT INTO graph_nodes VALUES ('well:1', 'Well')")
    con.execute("INSERT INTO graph_edges VALUES ('well:1', 'field', 'field:1', NULL, NULL, 'yaml')")
    store.rebuild_ontology_schema(con)
    store.ensure_sync_and_graph_tables(con)
    assert con.execute("SELECT count(*) FROM graph_nodes").fetchone() == (1,)
    assert con.execute("SELECT count(*) FROM graph_edges").fetchone() == (1,)


def test_ensure_sync_and_graph_tables_is_idempotent(con: duckdb.DuckDBPyConnection) -> None:
    store.ensure_sync_and_graph_tables(con)
    store.ensure_sync_and_graph_tables(con)  # must not raise (CREATE INDEX IF NOT EXISTS etc.)


def test_fk_violation_raises(con: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(duckdb.Error):
        store.insert_entity_property(
            con,
            store.EntityPropertyRow(
                entity_type_name="NoSuchType",
                section="identity",
                name="x",
                value_type="string",
            ),
        )


def test_drop_order_matters(con: duckdb.DuckDBPyConnection) -> None:
    """Guards against a future edit reordering _CHILD_TABLES/_ROOT_TABLES:
    dropping a root table before its children raises; the real drop order
    does not.
    """
    with pytest.raises(duckdb.Error):
        con.execute("DROP TABLE entity_types")  # entity_properties etc. still reference it


def test_list_connections(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_connection(con, store.ConnectionRow("b", "sqlite", {"path": "b.db"}))
    store.insert_connection(con, store.ConnectionRow("a", "postgres", {"host": "x"}))
    result = store.list_connections(con)
    assert [c.name for c in result] == ["a", "b"]  # ORDER BY name
    assert result[0].config == {"host": "x"}


def test_resolve_entity_type_unknown_returns_none(con: duckdb.DuckDBPyConnection) -> None:
    assert store.resolve_entity_type(con, "NoSuchType") is None


def test_resolve_entity_type_and_properties(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "x.db"}))
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Well",
            section="primary",
            connection_name="db",
            source_table="wells",
            id_column="id",
            id_prefix="well:",
            column_mapping={"identity.name": "name"},
            relationship_mapping={},
        ),
    )
    store.insert_entity_property(
        con,
        store.EntityPropertyRow(
            entity_type_name="Well", section="identity", name="name", value_type="string"
        ),
    )

    binding = store.resolve_entity_type(con, "Well")
    assert binding is not None
    assert binding.source_table == "wells"
    assert binding.connection_type == "sqlite"
    assert binding.column_mapping == {"identity.name": "name"}

    props = store.list_properties(con, "Well")
    assert len(props) == 1
    assert props[0].name == "name"


def test_relationship_kind_round_trips(con: duckdb.DuckDBPyConnection) -> None:
    # The `kind` marker (e.g. 'network') survives insert → list; absence is
    # NULL, behaviourally identical to before.
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_relationship_type(
        con,
        store.RelationshipTypeRow(
            entity_type_name="Well",
            name="feeds",
            target_type="Pipeline",
            inverse="fed_by",
            kind="network",
        ),
    )
    store.insert_relationship_type(
        con,
        store.RelationshipTypeRow(
            entity_type_name="Well",
            name="field",
            target_type="Field",
        ),
    )
    rels = {r.name: r for r in store.list_relationship_types(con, "Well")}
    assert rels["feeds"].kind == "network"
    assert rels["field"].kind is None


def test_resolve_section_overrides_empty_by_default(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "x.db"}))
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Well",
            section="primary",
            connection_name="db",
            source_table="wells",
            id_column="id",
            id_prefix="well:",
        ),
    )
    assert store.resolve_section_overrides(con, "Well") == []


def test_resolve_relationship(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "x.db"}))
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_type(con, store.EntityTypeRow("Field", "Location", False, None))
    store.insert_relationship_type(
        con, store.RelationshipTypeRow(entity_type_name="Well", name="field", target_type="Field")
    )
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Field",
            section="primary",
            connection_name="db",
            source_table="fields",
            id_column="id",
            id_prefix="field:",
        ),
    )
    rel = store.resolve_relationship(con, "Well", "field")
    assert rel is not None
    assert rel.target_type == "Field"
    assert rel.source_table == "fields"

    assert store.resolve_relationship(con, "Well", "no_such_rel") is None


def test_project_settings_defaults_when_absent(con: duckdb.DuckDBPyConnection) -> None:
    settings = store.get_project_settings(con)
    assert settings == store.ProjectSettingsRow(secrets_backend="env")


def test_project_settings_roundtrip(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_project_settings(
        con,
        store.ProjectSettingsRow(
            secrets_backend="vault", vault_address="https://vault.example.com", vault_token="${T}"
        ),
    )
    settings = store.get_project_settings(con)
    assert settings.secrets_backend == "vault"
    assert settings.vault_address == "https://vault.example.com"
    assert settings.vault_token == "${T}"


def test_project_settings_replaced_by_rebuild(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_project_settings(con, store.ProjectSettingsRow())
    store.rebuild_ontology_schema(con)
    store.insert_project_settings(con, store.ProjectSettingsRow(secrets_backend="vault"))
    assert store.get_project_settings(con).secrets_backend == "vault"


def test_entity_type_exists(con: duckdb.DuckDBPyConnection) -> None:
    assert store.entity_type_exists(con, "Well") is False
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    assert store.entity_type_exists(con, "Well") is True


def test_get_entity_type(con: duckdb.DuckDBPyConnection) -> None:
    assert store.get_entity_type(con, "Well") is None
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, "a well"))
    row = store.get_entity_type(con, "Well")
    assert row is not None
    assert row.extends == "PhysicalAsset"
    assert row.description == "a well"


def test_list_entity_types(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_type(con, store.EntityTypeRow("Basin", "Location", False, None))
    names = [r.name for r in store.list_entity_types(con)]
    assert names == ["Basin", "Well"]  # ORDER BY name


def test_resolve_entity_type_temporal_columns_default_none(
    con: duckdb.DuckDBPyConnection,
) -> None:
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "x.db"}))
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Well",
            section="primary",
            connection_name="db",
            source_table="wells",
            id_column="id",
            id_prefix="well:",
        ),
    )
    binding = store.resolve_entity_type(con, "Well")
    assert binding is not None
    assert binding.valid_from_column is None
    assert binding.valid_to_column is None


def test_resolve_entity_type_temporal_columns_roundtrip(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "x.db"}))
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Well",
            section="primary",
            connection_name="db",
            source_table="wells",
            id_column="id",
            id_prefix="well:",
            valid_from_column="valid_from",
            valid_to_column="valid_to",
        ),
    )
    binding = store.resolve_entity_type(con, "Well")
    assert binding is not None
    assert binding.valid_from_column == "valid_from"
    assert binding.valid_to_column == "valid_to"


def test_resolve_entity_type_by_id_prefix(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "x.db"}))
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Well",
            section="primary",
            connection_name="db",
            source_table="wells",
            id_column="id",
            id_prefix="well:",
        ),
    )
    binding = store.resolve_entity_type_by_id_prefix(con, "well:123")
    assert binding is not None
    assert binding.entity_type_name == "Well"

    assert store.resolve_entity_type_by_id_prefix(con, "field:1") is None
    assert store.resolve_entity_type_by_id_prefix(con, "no-colon-here") is None


def test_get_entity_spatial(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    assert store.get_entity_spatial(con, "Well") is None

    con.execute(
        "INSERT INTO entity_spatial (entity_type_name, geometry, crs) VALUES (?, ?, ?)",
        ["Well", "point", "EPSG:4326"],
    )
    row = store.get_entity_spatial(con, "Well")
    assert row is not None
    assert row.geometry == "point"
    assert row.frame == "geographic"
    assert row.crs == "EPSG:4326"
    assert row.frame_of is None


def test_get_entity_spatial_local_frame(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_entity_type(con, store.EntityTypeRow("Defect", "Event", False, None))
    store.insert_entity_spatial(
        con,
        store.EntitySpatialRow(
            entity_type_name="Defect", geometry="point", frame="local", crs=None, frame_of="asset"
        ),
    )
    row = store.get_entity_spatial(con, "Defect")
    assert row is not None
    assert row.frame == "local"
    assert row.crs is None
    assert row.frame_of == "asset"


def test_get_entity_lifecycle(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    assert store.get_entity_lifecycle(con, "Well") is None

    con.execute(
        "INSERT INTO entity_lifecycle (entity_type_name, tracked, states) VALUES (?, ?, ?)",
        ["Well", True, ["drilling", "producing", "abandoned"]],
    )
    row = store.get_entity_lifecycle(con, "Well")
    assert row is not None
    assert row.tracked is True
    assert row.states == ["drilling", "producing", "abandoned"]


def test_list_entity_documents(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    con.execute(
        "INSERT INTO entity_documents (entity_type_name, name, media_type, cardinality) "
        "VALUES (?, ?, ?, ?)",
        ["Well", "completion_report", "application/pdf", "one"],
    )
    docs = store.list_entity_documents(con, "Well")
    assert len(docs) == 1
    assert docs[0].name == "completion_report"
    assert docs[0].media_type == "application/pdf"


def test_list_relationship_types(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_type(con, store.EntityTypeRow("Field", "Location", False, None))
    store.insert_relationship_type(
        con, store.RelationshipTypeRow(entity_type_name="Well", name="field", target_type="Field")
    )
    rels = store.list_relationship_types(con, "Well")
    assert len(rels) == 1
    assert rels[0].name == "field"
    assert rels[0].target_type == "Field"
    assert store.list_relationship_types(con, "Field") == []


def test_list_syncable_bindings_filters_empty_relationship_mapping(
    con: duckdb.DuckDBPyConnection,
) -> None:
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "x.db"}))
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_type(con, store.EntityTypeRow("Basin", "Location", False, None))
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Well",
            section="primary",
            connection_name="db",
            source_table="wells",
            id_column="id",
            id_prefix="well:",
            relationship_mapping={"field": {"column": "field_id", "id_prefix": "field:"}},
        ),
    )
    store.insert_entity_data_source(
        con,
        store.EntityDataSourceRow(
            entity_type_name="Basin",
            section="primary",
            connection_name="db",
            source_table="basins",
            id_column="id",
            id_prefix="basin:",
            relationship_mapping={},
        ),
    )
    syncable = store.list_syncable_bindings(con)
    assert [b.entity_type_name for b in syncable] == ["Well"]
