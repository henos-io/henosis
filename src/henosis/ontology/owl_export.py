"""Exports the compiled ontology taxonomy as an RDF/OWL + SHACL interop view.

Emits classes, the subclass hierarchy, datatype and object properties, ranges,
enumerations, cardinality, inverses and keys as OWL, plus a parallel SHACL
shapes graph. Like `schema_gen.py` it is a downstream artifact generated from
the same Pydantic models the engine uses; nothing in henosis validates against
it.

Covers the taxonomy only. The `data_source` federation layer, temporal validity,
`derived_from`, `actions`, and spatial/unit vocabulary alignment are preserved
as opaque `hen:` annotations (`hen:unit`, `hen:derived`, `hen:observation`)
where they touch the taxonomy.

`required`, `unique`, `range` and enum `values` are closed-world constraint
checks, so they are emitted as SHACL (`sh:minCount`) rather than OWL
cardinality, which entails existence rather than reporting a violation. Only
subclass, domain/range, inverse, union and key go to OWL.

Property IRIs are qualified by their owning EntityType (`ex:Well.gas_rate`),
since same-named properties on different types are not guaranteed to share a
compatible range.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import OWL, RDF, RDFS, SH, XSD

from henosis.ontology.loader import extract_project_and_entity_types, load_all_documents
from henosis.ontology.models import BUILTIN_BASE_TYPES, Cardinality, EntityType, IdentityProperty

if TYPE_CHECKING:
    from pathlib import Path

    from henosis.ontology.models import Project

HEN = Namespace("https://henosis.dev/ns#")

_DEFAULT_BASE = "https://henosis.dev/o/"

_XSD_FOR = {
    "string": XSD.string,
    "integer": XSD.integer,
    "float": XSD.double,
    "boolean": XSD.boolean,
    "date": XSD.date,
    "datetime": XSD.dateTime,
}

_BUILTIN_COMMENTS = {
    "PhysicalAsset": "A thing in the world with physical presence.",
    "Location": "A place; can be a point, area, or hierarchical container.",
    "Actor": "A person, team, organisation, or autonomous agent.",
    "Event": "Something that happened at a time.",
    "Document": "Content rather than physical presence.",
    "AbstractConcept": (
        "Non-physical things needed to make sense of operations "
        "(FailureMode, MaintenanceStrategy, RegulatoryRequirement, etc)."
    ),
}


def _rdf_list(g: Graph, items: list) -> BNode:
    """Build an rdf:List (for owl:oneOf / owl:unionOf / owl:hasKey / sh:in)
    and return its head node."""
    head = BNode()
    Collection(g, head, list(items))
    return head


def _bind_prefixes(g: Graph, ns: Namespace) -> None:
    g.bind("owl", OWL)
    g.bind("rdfs", RDFS)
    g.bind("xsd", XSD)
    g.bind("sh", SH)
    g.bind("hen", HEN)
    g.bind("", ns)


def _effective_identity(et: EntityType) -> dict[str, IdentityProperty]:
    """Declared identity plus the implicit reserved `name` (string, required)
    that every non-abstract EntityType carries."""
    identity = dict(et.identity)
    if not et.abstract and "name" not in identity:
        identity["name"] = IdentityProperty(type="string", required=True)  # type: ignore[arg-type]
    return identity


def _class_iri(name: str, ns: Namespace, entity_types: dict[str, EntityType]) -> URIRef:
    """Resolve an EntityType name to its class IRI — built-ins live in `hen:`,
    user types in the project namespace."""
    if name in BUILTIN_BASE_TYPES and name not in entity_types:
        return HEN[name]
    return ns[name]


def build_graphs(
    project: Project,
    entity_types: dict[str, EntityType],
    *,
    base_iri: str | None = None,
) -> tuple[Graph, Graph]:
    """Return (ontology_graph, shapes_graph) for a loaded project.

    ontology_graph is OWL/RDFS (the taxonomy); shapes_graph is SHACL (the
    validation view). Both share the same class/property IRIs so a consumer can
    use them together.
    """
    base = (base_iri or f"{_DEFAULT_BASE}{project.name}").rstrip("#/") + "#"
    ns = Namespace(base)

    onto = Graph()
    shapes = Graph()
    _bind_prefixes(onto, ns)
    _bind_prefixes(shapes, ns)

    onto_iri = URIRef(base.rstrip("#"))
    onto.add((onto_iri, RDF.type, OWL.Ontology))
    if project.description:
        onto.add((onto_iri, RDFS.comment, Literal(project.description)))

    _emit_builtins(onto, entity_types)

    for et in entity_types.values():
        _emit_class(onto, et, ns, entity_types)
        _emit_shape(shapes, et, ns, entity_types)

    return onto, shapes


def _emit_builtins(onto: Graph, entity_types: dict[str, EntityType]) -> None:
    """Emit the built-in base classes actually referenced by the project's
    `extends` chains, so the class hierarchy is closed within the export."""
    referenced = {
        et.extends for et in entity_types.values() if et.extends in BUILTIN_BASE_TYPES
    }
    for name in sorted(referenced):
        cls = HEN[name]
        onto.add((cls, RDF.type, OWL.Class))
        onto.add((cls, RDFS.label, Literal(name)))
        onto.add((cls, HEN.abstract, Literal(True)))
        if name in _BUILTIN_COMMENTS:
            onto.add((cls, RDFS.comment, Literal(_BUILTIN_COMMENTS[name])))
    if "Event" in referenced:
        occurred = HEN["Event.occurred_at"]
        onto.add((occurred, RDF.type, OWL.DatatypeProperty))
        onto.add((occurred, RDFS.domain, HEN["Event"]))
        onto.add((occurred, RDFS.range, XSD.dateTime))
        onto.add((occurred, RDFS.comment, Literal("Reserved temporal anchor for every Event.")))


def _emit_class(
    onto: Graph, et: EntityType, ns: Namespace, entity_types: dict[str, EntityType]
) -> None:
    cls = ns[et.name]
    onto.add((cls, RDF.type, OWL.Class))
    onto.add((cls, RDFS.label, Literal(et.name)))
    onto.add((cls, RDFS.subClassOf, _class_iri(et.extends, ns, entity_types)))
    if et.description:
        onto.add((cls, RDFS.comment, Literal(et.description)))
    if et.abstract:
        onto.add((cls, HEN.abstract, Literal(True)))

    for prop_name, prop in _effective_identity(et).items():
        p = _datatype_property(onto, et, prop_name, prop.type, ns, values=prop.values)
        if prop.unit:
            onto.add((p, HEN.unit, Literal(prop.unit)))
        if prop.unique:
            onto.add((cls, OWL.hasKey, _rdf_list(onto, [p])))

    for prop_name, sprop in et.state.items():
        p = _datatype_property(onto, et, prop_name, sprop.value_type, ns, values=sprop.values)
        if sprop.derived_from is not None:
            onto.add((p, HEN.derived, Literal(True)))

    for prop_name, obs in et.observations.items():
        p = _datatype_property(onto, et, prop_name, obs.value_type, ns)
        onto.add((p, HEN.observation, Literal(True)))
        if obs.unit:
            onto.add((p, HEN.unit, Literal(obs.unit)))

    for rel_name, rel in et.relationships.items():
        _emit_object_property(onto, et, rel_name, rel, ns, entity_types)

    for doc_name, doc in et.documents.items():
        p = ns[f"{et.name}.{doc_name}"]
        onto.add((p, RDF.type, OWL.ObjectProperty))
        onto.add((p, RDFS.domain, ns[et.name]))
        onto.add((p, RDFS.range, HEN.Document))
        onto.add((p, HEN.mediaType, Literal(doc.media_type)))
        if doc.cardinality is Cardinality.one:
            onto.add((p, RDF.type, OWL.FunctionalProperty))

    if et.lifecycle is not None and et.lifecycle.tracked:
        states = [Literal(s) for s in et.lifecycle.states]
        onto.add((cls, HEN.lifecycleStates, _rdf_list(onto, states)))


def _datatype_property(
    onto: Graph,
    et: EntityType,
    prop_name: str,
    type_name: str,
    ns: Namespace,
    *,
    values: list[str] | None = None,
) -> URIRef:
    """Emit an owl:DatatypeProperty (domain = this class, range from the
    henosis type) and return its IRI. `enum` → an owl:oneOf datatype;
    `geometry` → left rangeless with a hen:valueType marker."""
    p = ns[f"{et.name}.{prop_name}"]
    onto.add((p, RDF.type, OWL.DatatypeProperty))
    onto.add((p, RDFS.domain, ns[et.name]))
    onto.add((p, RDFS.label, Literal(prop_name)))
    if type_name == "enum" and values:
        dt = BNode()
        onto.add((dt, RDF.type, RDFS.Datatype))
        onto.add((dt, OWL.oneOf, _rdf_list(onto, [Literal(v) for v in values])))
        onto.add((p, RDFS.range, dt))
    elif type_name == "geometry":
        onto.add((p, HEN.valueType, Literal("geometry")))
    elif type_name in _XSD_FOR:
        onto.add((p, RDFS.range, _XSD_FOR[type_name]))
    return p


def _emit_object_property(onto, et, rel_name, rel, ns, entity_types) -> None:
    p = ns[f"{et.name}.{rel_name}"]
    onto.add((p, RDF.type, OWL.ObjectProperty))
    onto.add((p, RDFS.domain, ns[et.name]))
    onto.add((p, RDFS.label, Literal(rel_name)))

    target_iris = [_class_iri(t, ns, entity_types) for t in rel.targets]
    if len(target_iris) == 1:
        onto.add((p, RDFS.range, target_iris[0]))
    else:
        union = BNode()
        onto.add((union, RDF.type, OWL.Class))
        onto.add((union, OWL.unionOf, _rdf_list(onto, target_iris)))
        onto.add((p, RDFS.range, union))

    if rel.cardinality is Cardinality.one:
        onto.add((p, RDF.type, OWL.FunctionalProperty))
    if rel.kind:
        onto.add((p, HEN.kind, Literal(rel.kind)))

    if rel.inverse:
        if not rel.is_polymorphic and rel.targets[0] in entity_types:
            target_et = entity_types[rel.targets[0]]
            if rel.inverse in target_et.relationships:
                onto.add((p, OWL.inverseOf, ns[f"{target_et.name}.{rel.inverse}"]))
                return
        onto.add((p, HEN.inverseName, Literal(rel.inverse)))


def _emit_shape(
    shapes: Graph, et: EntityType, ns: Namespace, entity_types: dict[str, EntityType]
) -> None:
    """Emit a sh:NodeShape (targeting the class) with one sh:property shape per
    property — the closed-world validation view of `required`/`range`/enum/
    cardinality. Abstract types get a shape too; the closure that forbids
    instantiating them is left to consumers (hen:abstract marks them)."""
    shape = ns[f"{et.name}Shape"]
    shapes.add((shape, RDF.type, SH.NodeShape))
    shapes.add((shape, SH.targetClass, ns[et.name]))

    for prop_name, prop in _effective_identity(et).items():
        ps = _property_shape(shapes, ns, et, prop_name)
        _shacl_datatype(shapes, ps, prop.type, prop.values)
        shapes.add((ps, SH.maxCount, Literal(1)))
        if prop.required:
            shapes.add((ps, SH.minCount, Literal(1)))

    for prop_name, sprop in et.state.items():
        ps = _property_shape(shapes, ns, et, prop_name)
        _shacl_datatype(shapes, ps, sprop.value_type, sprop.values)
        shapes.add((ps, SH.maxCount, Literal(1)))

    for prop_name, obs in et.observations.items():
        ps = _property_shape(shapes, ns, et, prop_name)
        _shacl_datatype(shapes, ps, obs.value_type, None)
        if obs.range is not None:
            lo, hi = obs.range
            shapes.add((ps, SH.minInclusive, Literal(lo)))
            shapes.add((ps, SH.maxInclusive, Literal(hi)))

    for rel_name, rel in et.relationships.items():
        ps = _property_shape(shapes, ns, et, rel_name)
        target_iris = [_class_iri(t, ns, entity_types) for t in rel.targets]
        if len(target_iris) == 1:
            shapes.add((ps, SH["class"], target_iris[0]))
        else:
            alts = []
            for iri in target_iris:
                alt = BNode()
                shapes.add((alt, SH["class"], iri))
                alts.append(alt)
            shapes.add((ps, SH["or"], _rdf_list(shapes, alts)))
        if rel.cardinality is Cardinality.one:
            shapes.add((ps, SH.maxCount, Literal(1)))


def _property_shape(shapes: Graph, ns: Namespace, et: EntityType, prop_name: str) -> BNode:
    ps = BNode()
    shapes.add((ns[f"{et.name}Shape"], SH.property, ps))
    shapes.add((ps, SH.path, ns[f"{et.name}.{prop_name}"]))
    return ps


def _shacl_datatype(shapes: Graph, ps: BNode, type_name: str, values: list[str] | None) -> None:
    if type_name == "enum" and values:
        shapes.add((ps, SH["in"], _rdf_list(shapes, [Literal(v) for v in values])))
    elif type_name in _XSD_FOR:
        shapes.add((ps, SH.datatype, _XSD_FOR[type_name]))


def export_project(project_dir: Path, *, base_iri: str | None = None) -> tuple[str, str]:
    """Load a project directory and return (ontology_ttl, shapes_ttl) as
    Turtle strings. Raises ValueError if no Project manifest resolves."""
    docs = load_all_documents(project_dir)
    project, entity_types = extract_project_and_entity_types(docs)
    if project is None:
        raise ValueError(f"{project_dir}: no valid Project manifest found")
    onto, shapes = build_graphs(project, entity_types, base_iri=base_iri)
    return onto.serialize(format="turtle"), shapes.serialize(format="turtle")
