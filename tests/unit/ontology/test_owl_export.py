"""Tests for the RDF/OWL + SHACL taxonomy export (ontology/owl_export.py).

Assertions parse the emitted Turtle back into an rdflib graph and check for
triples, rather than string-diffing serializer output (which is formatting- and
version-sensitive). A hermetic synthetic project pins the precise mappings; a
smoke pass over the halcyon_basin example guards against real-world shapes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

rdflib = pytest.importorskip("rdflib")
from rdflib import Graph, Namespace  # noqa: E402
from rdflib.namespace import OWL, RDF, RDFS, SH, XSD  # noqa: E402

from henosis.ontology.models import EntityType, Project  # noqa: E402
from henosis.ontology.owl_export import HEN, build_graphs, export_project  # noqa: E402

NS = Namespace("https://henosis.dev/o/test_proj#")


def _project() -> tuple[Project, dict[str, EntityType]]:
    project = Project.model_validate({"type": "Project", "name": "test_proj", "version": "0.1.0"})
    well = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "description": "A test well.",
            "identity": {
                "name": {"type": "string", "required": True, "unique": True},
                "uwi": {"type": "string", "unique": True},
                "depth_m": {"type": "float", "unit": "metre"},
                "well_type": {"type": "enum", "values": ["exploration", "development"]},
            },
            "relationships": {
                "feeds": {"target": "Pipeline", "cardinality": "one", "inverse": "fed_by"},
                "defects": {"target": ["Pipeline", "Well"], "cardinality": "many"},
            },
            "observations": {
                "gas_rate": {"value_type": "float", "unit": "m3/d"},
                "water_cut": {"value_type": "float", "range": [0, 100]},
            },
            "state": {
                "status": {"value_type": "enum", "values": ["flowing", "shut_in"]},
            },
        }
    )
    pipeline = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Pipeline",
            "extends": "PhysicalAsset",
            "relationships": {"fed_by": {"target": "Well", "cardinality": "many"}},
        }
    )
    return project, {"Well": well, "Pipeline": pipeline}


@pytest.fixture
def graphs() -> tuple[Graph, Graph]:
    project, ets = _project()
    return build_graphs(project, ets, base_iri="https://henosis.dev/o/test_proj")


# --- taxonomy (OWL) --------------------------------------------------------


def test_class_and_subclass(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    assert (NS.Well, RDF.type, OWL.Class) in onto
    assert (NS.Well, RDFS.subClassOf, HEN.PhysicalAsset) in onto
    # built-in base class is emitted and marked abstract
    assert (HEN.PhysicalAsset, RDF.type, OWL.Class) in onto
    assert (HEN.PhysicalAsset, HEN.abstract, rdflib.Literal(True)) in onto


def test_datatype_property_range(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    depth = NS["Well.depth_m"]
    assert (depth, RDF.type, OWL.DatatypeProperty) in onto
    assert (depth, RDFS.domain, NS.Well) in onto
    assert (depth, RDFS.range, XSD.double) in onto  # float -> xsd:double
    assert (depth, HEN.unit, rdflib.Literal("metre")) in onto


def test_enum_datatype_oneof(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    rng = onto.value(NS["Well.well_type"], RDFS.range)
    assert (rng, RDF.type, RDFS.Datatype) in onto
    members = _rdf_list_members(onto, onto.value(rng, OWL.oneOf))
    assert members == ["exploration", "development"]


def test_implicit_name_property_present(graphs: tuple[Graph, Graph]) -> None:
    # Pipeline never declares `name`; a non-abstract type still gets it.
    onto, _ = graphs
    assert (NS["Pipeline.name"], RDF.type, OWL.DatatypeProperty) in onto
    assert (NS["Pipeline.name"], RDFS.range, XSD.string) in onto


def test_object_property_and_functional(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    feeds = NS["Well.feeds"]
    assert (feeds, RDF.type, OWL.ObjectProperty) in onto
    assert (feeds, RDFS.range, NS.Pipeline) in onto
    assert (feeds, RDF.type, OWL.FunctionalProperty) in onto  # cardinality: one


def test_inverse_resolved(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    # Well.feeds inverse fed_by is declared on Pipeline -> resolvable
    assert (NS["Well.feeds"], OWL.inverseOf, NS["Pipeline.fed_by"]) in onto


def test_polymorphic_union_range(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    rng = onto.value(NS["Well.defects"], RDFS.range)
    assert (rng, RDF.type, OWL.Class) in onto
    members = set(_rdf_list_members(onto, onto.value(rng, OWL.unionOf)))
    assert members == {NS.Pipeline, NS.Well}


def test_haskey_for_unique(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    keyed = {
        tuple(_rdf_list_members(onto, keylist))
        for keylist in onto.objects(NS.Well, OWL.hasKey)
    }
    assert (NS["Well.name"],) in keyed
    assert (NS["Well.uwi"],) in keyed


def test_observation_marked(graphs: tuple[Graph, Graph]) -> None:
    onto, _ = graphs
    gas = NS["Well.gas_rate"]
    assert (gas, HEN.observation, rdflib.Literal(True)) in onto
    assert (gas, HEN.unit, rdflib.Literal("m3/d")) in onto


# --- validation view (SHACL) ----------------------------------------------


def test_nodeshape_targets_class(graphs: tuple[Graph, Graph]) -> None:
    _, shapes = graphs
    assert (NS.WellShape, RDF.type, SH.NodeShape) in shapes
    assert (NS.WellShape, SH.targetClass, NS.Well) in shapes


def test_required_is_shacl_mincount(graphs: tuple[Graph, Graph]) -> None:
    _, shapes = graphs
    name_shape = _property_shape_for(shapes, NS.WellShape, NS["Well.name"])
    assert (name_shape, SH.minCount, rdflib.Literal(1)) in shapes
    assert (name_shape, SH.maxCount, rdflib.Literal(1)) in shapes
    # a non-required identity prop has maxCount but no minCount
    uwi_shape = _property_shape_for(shapes, NS.WellShape, NS["Well.uwi"])
    assert (uwi_shape, SH.minCount, rdflib.Literal(1)) not in shapes


def test_enum_is_shacl_in(graphs: tuple[Graph, Graph]) -> None:
    _, shapes = graphs
    ps = _property_shape_for(shapes, NS.WellShape, NS["Well.status"])
    members = _rdf_list_members(shapes, shapes.value(ps, SH["in"]))
    assert members == ["flowing", "shut_in"]


def test_observation_range_is_min_max_inclusive(graphs: tuple[Graph, Graph]) -> None:
    _, shapes = graphs
    ps = _property_shape_for(shapes, NS.WellShape, NS["Well.water_cut"])
    assert (ps, SH.minInclusive, rdflib.Literal(0.0)) in shapes
    assert (ps, SH.maxInclusive, rdflib.Literal(100.0)) in shapes


def test_polymorphic_is_shacl_or(graphs: tuple[Graph, Graph]) -> None:
    _, shapes = graphs
    ps = _property_shape_for(shapes, NS.WellShape, NS["Well.defects"])
    alts = _rdf_list_members(shapes, shapes.value(ps, SH["or"]))
    classes = {shapes.value(a, SH["class"]) for a in alts}
    assert classes == {NS.Well, NS.Pipeline}


# --- integration + round-trip ---------------------------------------------


def test_export_project_round_trips() -> None:
    onto_ttl, shapes_ttl = export_project(Path("examples/halcyon_basin"))
    # Both serializations must re-parse as valid Turtle.
    onto = Graph().parse(data=onto_ttl, format="turtle")
    shapes = Graph().parse(data=shapes_ttl, format="turtle")
    assert len(onto) > 0
    assert len(shapes) > 0
    # A known class from the example.
    ex = Namespace("https://henosis.dev/o/halcyon_basin_demo#")
    assert (ex.Well, RDF.type, OWL.Class) in onto
    assert (ex.WellShape, SH.targetClass, ex.Well) in shapes


def test_base_iri_override() -> None:
    project, ets = _project()
    onto, _ = build_graphs(project, ets, base_iri="http://example.com/x")
    custom = Namespace("http://example.com/x#")
    assert (custom.Well, RDF.type, OWL.Class) in onto


# --- helpers ---------------------------------------------------------------


def _rdf_list_members(g: Graph, head) -> list:
    from rdflib.collection import Collection

    return [_pyval(x) for x in Collection(g, head)]


def _pyval(node):
    return node.toPython() if isinstance(node, rdflib.Literal) else node


def _property_shape_for(shapes: Graph, node_shape, path):
    for ps in shapes.objects(node_shape, SH.property):
        if (ps, SH.path, path) in shapes:
            return ps
    raise AssertionError(f"no property shape for {path}")
