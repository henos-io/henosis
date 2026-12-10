"""Cross-document validation: everything that requires seeing the whole
project at once, plus a uniform wrapper around per-document Pydantic errors.

Single-document structural validation (required fields, enum shapes, union
dispatch, reserved names) already happens in models.py via Pydantic. This
module adds the checks that need to resolve a name against *other*
documents: extends chains, connection references, relationship targets,
derived_from inverse resolution, field-path references, and Entity.type
resolution — plus (optionally) the expr: DuckDB probe from probe.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeVar

from henosis.ontology.loader import ParsedDocument, load_all_documents
from henosis.ontology.models import (
    BUILTIN_BASE_TYPES,
    Action,
    ActionDecl,
    ActionExecuteSource,
    DerivedInputFormA,
    DerivedInputFormB,
    DerivedInputFormC,
    Entity,
    EntityDataSource,
    EntityType,
    Project,
)

Severity = Literal["error", "warning", "info"]

_DocT = TypeVar("_DocT", Project, EntityType, Entity)


@dataclass(frozen=True)
class ValidationIssue:
    path: str
    message: str
    expected: str
    spec_ref: str
    severity: Severity = "error"


@dataclass
class ValidationResult:
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]


def _doc_label(doc: ParsedDocument) -> str:
    if isinstance(doc.document, EntityType):
        return f"EntityType[{doc.document.name}]"
    if isinstance(doc.document, Entity):
        return f"Entity[{doc.document.id}]"
    if isinstance(doc.document, Project):
        return "Project"
    return f"document[{doc.doc_index}]"


def _pydantic_issues(doc: ParsedDocument) -> list[ValidationIssue]:
    if doc.error is None:
        return []
    issues = []
    for err in doc.error.errors():
        loc = "/".join(str(p) for p in err["loc"])
        path = f"{doc.source_path}#/{loc}" if loc else f"{doc.source_path}"
        issues.append(
            ValidationIssue(
                path=path,
                message=err["msg"],
                expected=err["type"],
                spec_ref="https://henos.io/docs/ontology-and-data-sources#the-project-manifest",
            )
        )
    return issues


def _all(docs: list[ParsedDocument], cls: type[_DocT]) -> list[tuple[ParsedDocument, _DocT]]:
    return [(d, d.document) for d in docs if isinstance(d.document, cls)]


def _check_extends_chains(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    issues = []
    for name, et in entity_types.items():
        seen = [name]
        current = et.extends
        while current not in BUILTIN_BASE_TYPES:
            if current not in entity_types:
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/extends",
                        message=f"`extends: {current}` does not resolve to a declared "
                        f"EntityType or a built-in base type",
                        expected=f"one of {sorted(BUILTIN_BASE_TYPES)} or a declared "
                        f"EntityType name",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#anatomy-of-an-entitytype",
                    )
                )
                break
            if current in seen:
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/extends",
                        message=f"extends chain has a cycle: {' -> '.join([*seen, current])}",
                        expected="an acyclic chain terminating in a built-in base type",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#anatomy-of-an-entitytype",
                    )
                )
                break
            seen.append(current)
            current = entity_types[current].extends
    return issues


def _check_no_reserved_type_names(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    issues = []
    for name in ("Project", "EntityType"):
        if name in entity_types:
            issues.append(
                ValidationIssue(
                    path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/name",
                    message=f"an EntityType cannot be named {name!r} — it collides with the "
                    f"reserved resource-type literal used for document dispatch",
                    expected="a name other than 'Project' or 'EntityType'",
                    spec_ref="https://henos.io/docs/ontology-and-data-sources#the-project-manifest",
                )
            )
    return issues


def _check_connection_references(
    project: Project | None,
    entity_types: dict[str, EntityType],
    doc_by_name: dict[str, ParsedDocument],
) -> list[ValidationIssue]:
    if project is None:
        return []
    issues = []
    known = set(project.connections)
    for name, et in entity_types.items():
        for section, ds in et.iter_data_sources():
            if ds.connection not in known:
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/data_source"
                        f"{'' if section == 'primary' else '/' + section}/connection",
                        message=f"connection {ds.connection!r} is not declared in "
                        f"Project.connections",
                        expected=f"one of {sorted(known)}",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#connections--the-systems-you-read-from",
                    )
                )
        for prop_name, obs in et.observations.items():
            if obs.data_source is not None and obs.data_source.connection not in known:
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/observations/"
                        f"{prop_name}/data_source/connection",
                        message=f"connection {obs.data_source.connection!r} is not declared in "
                        f"Project.connections",
                        expected=f"one of {sorted(known)}",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#connections--the-systems-you-read-from",
                    )
                )
        for doc_name, doc in et.documents.items():
            if doc.data_source is not None and doc.data_source.connection not in known:
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/documents/"
                        f"{doc_name}/data_source/connection",
                        message=f"connection {doc.data_source.connection!r} is not declared in "
                        f"Project.connections",
                        expected=f"one of {sorted(known)}",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#connections--the-systems-you-read-from",
                    )
                )
    return issues


def _check_relationship_targets(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    issues = []
    for name, et in entity_types.items():
        for rel_name, rel in et.relationships.items():
            base = (
                f"{doc_by_name[name].source_path}#/EntityType[{name}]/relationships/{rel_name}"
            )
            for target in rel.targets:
                target_et = entity_types.get(target)
                if target_et is None:
                    issues.append(
                        ValidationIssue(
                            path=f"{base}/target",
                            message=f"target {target!r} is not a declared EntityType",
                            expected=f"one of {sorted(entity_types)}",
                            spec_ref="https://henos.io/docs/ontology-and-data-sources#relationships",
                        )
                    )
                elif target_et.abstract:
                    issues.append(
                        ValidationIssue(
                            path=f"{base}/target",
                            message=f"target {target!r} is declared `abstract: true` and can "
                            f"never be instantiated, so this relationship can never be satisfied",
                            expected="a concrete (non-abstract) EntityType",
                            spec_ref="https://henos.io/docs/ontology-and-data-sources#anatomy-of-an-entitytype",
                            severity="warning",
                        )
                    )
            issues.extend(_check_polymorphic_binding(name, et, rel_name, rel, base))
    return issues


def _check_polymorphic_binding(
    name: str, et: EntityType, rel_name: str, rel, base: str
) -> list[ValidationIssue]:
    """A polymorphic (list) target and a qualified binding must agree: a list
    target requires the binding to OMIT id_prefix/via_to_prefix (the FK column
    then carries fully-qualified ids), and a single target requires it to be
    PRESENT (bare FK values need a prefix to become entity ids)."""
    ds = getattr(et, "data_source", None)
    binding = ds.relationships.get(rel_name) if ds is not None else None
    if binding is None:
        return []
    prefix_attr = "id_prefix" if hasattr(binding, "column") else "via_to_prefix"
    has_prefix = getattr(binding, prefix_attr, None) is not None
    if rel.is_polymorphic and has_prefix:
        return [
            ValidationIssue(
                path=f"{base}/target",
                message=f"relationship {rel_name!r} has a polymorphic (list) target but its "
                f"binding sets {prefix_attr!r}; a polymorphic FK column must hold "
                f"fully-qualified ids, so omit {prefix_attr}",
                expected=f"no {prefix_attr} in the binding",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#relationships-that-need-a-join-table",
            )
        ]
    if not rel.is_polymorphic and not has_prefix:
        return [
            ValidationIssue(
                path=f"{base}/target",
                message=f"relationship {rel_name!r} binding omits {prefix_attr!r}; a single-target "
                f"relationship needs it to turn bare FK values into entity ids",
                expected=f"an {prefix_attr} in the binding",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#relationships-that-need-a-join-table",
            )
        ]
    return []


def _check_derived_from_inverse_refs(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    inverse_index: dict[tuple[str, str], str] = {}
    for name, et in entity_types.items():
        for rel in et.relationships.values():
            if rel.inverse:
                for target in rel.targets:
                    inverse_index[(target, rel.inverse)] = name

    issues = []
    for name, et in entity_types.items():
        for prop_name, sp in et.state.items():
            if sp.derived_from is None:
                continue
            for input_name, inp in sp.derived_from.inputs.items():
                if not isinstance(inp, DerivedInputFormB):
                    continue
                source_type = inverse_index.get((name, inp.from_))
                if source_type is None:
                    issues.append(
                        ValidationIssue(
                            path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/state/"
                            f"{prop_name}/derived_from/inputs/{input_name}/from",
                            message=f"`from: {inp.from_}` does not resolve to any other "
                            f"EntityType's relationship declaring `inverse: {inp.from_}` "
                            f"with `target: {name}`",
                            expected="a relationship name declared as some other EntityType's "
                            "`relationships.<rel>.inverse`, targeting this EntityType",
                            spec_ref="https://henos.io/docs/ontology-and-data-sources#derived-state",
                        )
                    )
    return issues


def _check_derived_from_form_a_refs(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    """Symmetric to _check_derived_from_inverse_refs (Form B's `from:`) —
    Form A's `observation:` name must resolve to a real declared
    `observations` property on the *same* EntityType.
    """
    issues = []
    for name, et in entity_types.items():
        for prop_name, sp in et.state.items():
            if sp.derived_from is None:
                continue
            for input_name, inp in sp.derived_from.inputs.items():
                if not isinstance(inp, DerivedInputFormA):
                    continue
                if inp.observation not in et.observations:
                    issues.append(
                        ValidationIssue(
                            path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/state/"
                            f"{prop_name}/derived_from/inputs/{input_name}/observation",
                            message=f"`observation: {inp.observation}` does not name a "
                            f"declared `observations` property on {name!r}",
                            expected="the name of an observations property declared on this "
                            "same EntityType",
                            spec_ref="https://henos.io/docs/ontology-and-data-sources#derived-state",
                        )
                    )
    return issues


def _check_derived_from_form_c_refs(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    """Form C's `attribute:` must name a declared, *column-sourced* identity or
    state property on the same EntityType — not a missing field, and not another
    derived state (a derived input reading a derived value courts ordering /
    cycles)."""
    issues = []
    for name, et in entity_types.items():
        for prop_name, sp in et.state.items():
            if sp.derived_from is None:
                continue
            for input_name, inp in sp.derived_from.inputs.items():
                if not isinstance(inp, DerivedInputFormC):
                    continue
                section, _, field = inp.attribute.partition(".")
                declared = et.identity if section == "identity" else et.state
                target = declared.get(field)
                base = (
                    f"{doc_by_name[name].source_path}#/EntityType[{name}]/state/"
                    f"{prop_name}/derived_from/inputs/{input_name}/attribute"
                )
                if target is None:
                    issues.append(
                        ValidationIssue(
                            path=base,
                            message=f"`attribute: {inp.attribute}` does not name a declared "
                            f"{section} property on {name!r}",
                            expected=f"an {section} property declared on this same EntityType",
                            spec_ref="https://henos.io/docs/ontology-and-data-sources#derived-state",
                        )
                    )
                elif section == "state" and getattr(target, "derived_from", None) is not None:
                    issues.append(
                        ValidationIssue(
                            path=base,
                            message=f"`attribute: {inp.attribute}` references a *derived* state "
                            f"property; Form C attribute inputs must be column-sourced",
                            expected="a column-sourced (non-derived) identity/state property",
                            spec_ref="https://henos.io/docs/ontology-and-data-sources#derived-state",
                        )
                    )
    return issues


_FORM_B_FIELD_AGGS = frozenset({"sum", "avg", "min", "max"})


def _check_derived_from_form_b_agg(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    """Form B `count` takes no `field`; sum/avg/min/max need one."""
    issues = []
    for name, et in entity_types.items():
        for prop_name, sp in et.state.items():
            if sp.derived_from is None:
                continue
            for input_name, inp in sp.derived_from.inputs.items():
                if not isinstance(inp, DerivedInputFormB):
                    continue
                if inp.agg == "count" or (inp.agg in _FORM_B_FIELD_AGGS and inp.field):
                    continue
                if inp.agg in _FORM_B_FIELD_AGGS:
                    message = f"Form B agg {inp.agg!r} needs `field:` (what to aggregate)"
                else:
                    message = f"Form B agg {inp.agg!r} is not implemented"
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/state/"
                        f"{prop_name}/derived_from/inputs/{input_name}/agg",
                        message=message,
                        expected=f"count, or one of {sorted(_FORM_B_FIELD_AGGS)} with field",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#derived-state",
                    )
                )
    return issues


def _resolve_section_property(et: EntityType, section: str, prop: str) -> bool:
    if section == "identity":
        return prop in et.identity
    if section == "state":
        return prop in et.state
    if section == "spatial":
        return prop == "geometry" and et.spatial is not None
    return False


def _check_field_path_references(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    issues = []
    for name, et in entity_types.items():
        for section_label, ds in et.iter_data_sources():
            for field_path in ds.columns:
                parts = field_path.split(".", 1)
                if len(parts) != 2 or not _resolve_section_property(et, parts[0], parts[1]):
                    issues.append(
                        ValidationIssue(
                            path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/data_source"
                            f"{'' if section_label == 'primary' else '/' + section_label}/columns/"
                            f"{field_path}",
                            message=f"field path {field_path!r} does not reference a property "
                            f"declared in this EntityType's identity/spatial/state sections",
                            expected="a field path of the form 'identity.<prop>', "
                            "'spatial.geometry', or 'state.<prop>' naming a declared property",
                            spec_ref="https://henos.io/docs/ontology-and-data-sources#binding-an-entitytype-to-its-source",
                        )
                    )
    return issues


def _check_derived_vs_sourced_exclusivity(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    issues = []
    for name, et in entity_types.items():
        sourced_state_props = set()
        for _section_label, ds in et.iter_data_sources():
            for field_path in ds.columns:
                if field_path.startswith("state."):
                    sourced_state_props.add(field_path.removeprefix("state."))
        for prop_name, sp in et.state.items():
            if sp.derived_from is not None and prop_name in sourced_state_props:
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/state/{prop_name}",
                        message=f"state property {prop_name!r} declares both `derived_from` and a "
                        f"data_source.columns mapping — these are mutually exclusive",
                        expected="either `derived_from` (computed) or a columns mapping "
                        "(sourced), never both",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#state",
                    )
                )
    return issues


def _check_entity_type_references(
    entities: list[tuple[ParsedDocument, Entity]], entity_types: dict[str, EntityType]
) -> list[ValidationIssue]:
    issues = []
    for doc, entity in entities:
        et = entity_types.get(entity.type)
        if et is None:
            issues.append(
                ValidationIssue(
                    path=f"{doc.source_path}#/Entity[{entity.id}]/type",
                    message=f"type {entity.type!r} is not a declared EntityType",
                    expected=f"one of {sorted(entity_types)}",
                    spec_ref="https://henos.io/docs/ontology-and-data-sources#hand-authored-instances",
                )
            )
        elif et.abstract:
            issues.append(
                ValidationIssue(
                    path=f"{doc.source_path}#/Entity[{entity.id}]/type",
                    message=f"type {entity.type!r} is declared `abstract: true` and cannot be "
                    f"instantiated",
                    expected="a concrete (non-abstract) EntityType",
                    spec_ref="https://henos.io/docs/ontology-and-data-sources#anatomy-of-an-entitytype",
                )
            )
    return issues


_CREDENTIAL_FIELD_NAMES = frozenset(
    {"password", "passwd", "secret", "token", "api_key", "access_key", "private_key"}
)


def _check_no_literal_credentials(
    project: Project | None, project_doc: ParsedDocument | None
) -> list[ValidationIssue]:
    """Warns loudly if a connection config appears to contain a literal
    credential: flags any field whose *name* looks credential-shaped and whose
    *value* isn't a ${VAR} template. Excludes `auth`, which names an auth scheme
    such as "kerberos" rather than holding a secret value.
    """
    if project is None or project_doc is None:
        return []
    issues = []
    for conn_name, conn in project.connections.items():
        for field_name, value in conn.model_dump(exclude={"type"}).items():
            if field_name.lower() not in _CREDENTIAL_FIELD_NAMES:
                continue
            if not isinstance(value, str) or "${" in value:
                continue
            issues.append(
                ValidationIssue(
                    path=f"{project_doc.source_path}#/connections/{conn_name}/{field_name}",
                    message=f"connection {conn_name!r} field {field_name!r} appears to contain "
                    f"a literal credential",
                    expected="a ${VAR} template referencing an environment variable, "
                    "not a literal value",
                    spec_ref="https://henos.io/docs/ontology-and-data-sources#connections--the-systems-you-read-from",
                    severity="warning",
                )
            )
    return issues


def _check_unique_id_prefixes(
    entity_types: dict[str, EntityType], doc_by_name: dict[str, ParsedDocument]
) -> list[ValidationIssue]:
    """The engine resolves an entity's type from its ID prefix alone for
    some operations (e.g. get_relationships, which takes only entity_id,
    no type) — this assumes id_prefix is unique across EntityTypes.
    """
    issues = []
    seen: dict[str, str] = {}
    for name, et in entity_types.items():
        for section, ds in et.iter_data_sources():
            if section != "primary" or not isinstance(ds, EntityDataSource):
                continue
            prefix = ds.id_prefix
            if prefix in seen and seen[prefix] != name:
                issues.append(
                    ValidationIssue(
                        path=f"{doc_by_name[name].source_path}#/EntityType[{name}]/"
                        f"data_source/id_prefix",
                        message=f"id_prefix {prefix!r} is also used by EntityType "
                        f"{seen[prefix]!r} — id_prefix must be unique across EntityTypes",
                        expected="a unique id_prefix per EntityType",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#binding-an-entitytype-to-its-source",
                    )
                )
            else:
                seen[prefix] = name
    return issues


def _check_entity_temporal_relationship_fields(
    entities: list[tuple[ParsedDocument, Entity]], entity_types: dict[str, EntityType]
) -> list[ValidationIssue]:
    issues = []
    for doc, entity in entities:
        et = entity_types.get(entity.type)
        if et is None:
            continue
        for rel_name, instances in entity.relationships.items():
            rel_decl = et.relationships.get(rel_name)
            if rel_decl is None:
                issues.append(
                    ValidationIssue(
                        path=f"{doc.source_path}#/Entity[{entity.id}]/relationships/{rel_name}",
                        message=f"relationship {rel_name!r} is not declared on EntityType "
                        f"{entity.type!r}",
                        expected=f"one of {sorted(et.relationships)}",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#relationships",
                    )
                )
                continue
            if rel_decl.temporal:
                for i, inst in enumerate(instances):
                    if inst.valid_from is None:
                        issues.append(
                            ValidationIssue(
                                path=f"{doc.source_path}#/Entity[{entity.id}]/relationships/"
                                f"{rel_name}[{i}]/valid_from",
                                message=f"relationship {rel_name!r} is temporal and requires "
                                f"`valid_from` on every instance",
                                expected="an ISO datetime",
                                spec_ref="https://henos.io/docs/ontology-and-data-sources#relationships",
                            )
                        )
    return issues


_PLACEHOLDER_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def _effective_subject_target(
    action: ActionDecl, owner_type: str | None
) -> list[str] | None:
    """Mirror the compiler's desugaring: the subject types an action accepts.
    None = any concrete type (or subject-less). owner_type is the declaring
    EntityType for an entity-scoped action, else None (top-level)."""
    if action.subject is None:
        return [owner_type] if owner_type is not None else None
    return action.subject.target_types() or None


def _check_actions(
    docs: list[ParsedDocument], entity_types: dict[str, EntityType]
) -> list[ValidationIssue]:
    """Action + subject cross-checks: names are globally unique; every
    `subject.target` names a declared concrete EntityType; `inputs` (and the
    `{subject_raw_id}`/`{entity_raw_id}` placeholder) need a single known
    subject type to anchor against."""
    issues: list[ValidationIssue] = []

    all_actions: list[tuple[str, ActionDecl, str | None, str]] = []
    for name, et in entity_types.items():
        for a_name, decl in et.actions.items():
            all_actions.append((a_name, decl, name, f"EntityType[{name}]/actions/{a_name}"))
    for doc in docs:
        if isinstance(doc.document, Action):
            a = doc.document
            all_actions.append((a.name, a, None, f"{doc.source_path}#/Action[{a.name}]"))

    seen: dict[str, str] = {}
    for a_name, decl, owner, path in all_actions:
        if a_name in seen:
            issues.append(
                ValidationIssue(
                    path=path,
                    message=f"action name {a_name!r} is already declared at {seen[a_name]} "
                    f"— action names must be unique across the project",
                    expected="a project-unique action name",
                    spec_ref="https://henos.io/docs/ontology-and-data-sources#lifecycle--actions",
                )
            )
            continue
        seen[a_name] = path

        target = _effective_subject_target(decl, owner)
        for t in target or []:
            target_et = entity_types.get(t)
            if target_et is None:
                issues.append(
                    ValidationIssue(
                        path=path,
                        message=f"action {a_name!r} subject target {t!r} is not a declared "
                        f"EntityType",
                        expected=f"one of {sorted(entity_types)}",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#lifecycle--actions",
                    )
                )
            elif target_et.abstract:
                issues.append(
                    ValidationIssue(
                        path=path,
                        message=f"action {a_name!r} subject target {t!r} is abstract — a "
                        f"subject must be a concrete EntityType",
                        expected="a concrete (non-abstract) EntityType",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#lifecycle--actions",
                    )
                )

        single_type = target is not None and len(target) == 1
        if decl.inputs and not single_type:
            issues.append(
                ValidationIssue(
                    path=path,
                    message=f"action {a_name!r} declares `inputs` but its subject is not a "
                    f"single known type (target={target}) — engine-resolved inputs anchor on "
                    f"one subject type to read its observations/relationships",
                    expected="subject.target naming exactly one EntityType",
                    spec_ref="https://henos.io/docs/ontology-and-data-sources#lifecycle--actions",
                )
            )
        if isinstance(decl.data_source, ActionExecuteSource):
            refs = set(_PLACEHOLDER_RE.findall(decl.data_source.execute))
            if ({"subject_raw_id", "entity_raw_id"} & refs) and not single_type:
                issues.append(
                    ValidationIssue(
                        path=path,
                        message=f"action {a_name!r} uses a raw-id placeholder "
                        f"(subject_raw_id/entity_raw_id) but its subject is not a single known "
                        f"type — the id-prefix strip needs one primary binding",
                        expected="subject.target naming exactly one EntityType",
                        spec_ref="https://henos.io/docs/ontology-and-data-sources#lifecycle--actions",
                    )
                )
    return issues


def validate_documents(
    docs: list[ParsedDocument], *, project_dir: Path | None = None
) -> ValidationResult:
    issues: list[ValidationIssue] = []
    for doc in docs:
        issues.extend(_pydantic_issues(doc))

    project_docs = _all(docs, Project)
    project = project_docs[0][1] if project_docs else None
    project_doc = project_docs[0][0] if project_docs else None

    entity_type_pairs = _all(docs, EntityType)
    entity_types: dict[str, EntityType] = {}
    doc_by_name: dict[str, ParsedDocument] = {}
    for doc, et in entity_type_pairs:
        entity_types[et.name] = et
        doc_by_name[et.name] = doc

    entities = _all(docs, Entity)

    issues += _check_extends_chains(entity_types, doc_by_name)
    issues += _check_no_reserved_type_names(entity_types, doc_by_name)
    issues += _check_connection_references(project, entity_types, doc_by_name)
    issues += _check_no_literal_credentials(project, project_doc)
    issues += _check_unique_id_prefixes(entity_types, doc_by_name)
    issues += _check_relationship_targets(entity_types, doc_by_name)
    issues += _check_derived_from_inverse_refs(entity_types, doc_by_name)
    issues += _check_derived_from_form_a_refs(entity_types, doc_by_name)
    issues += _check_derived_from_form_c_refs(entity_types, doc_by_name)
    issues += _check_derived_from_form_b_agg(entity_types, doc_by_name)
    issues += _check_field_path_references(entity_types, doc_by_name)
    issues += _check_derived_vs_sourced_exclusivity(entity_types, doc_by_name)
    issues += _check_entity_type_references(entities, entity_types)
    issues += _check_entity_temporal_relationship_fields(entities, entity_types)
    issues += _check_actions(docs, entity_types)

    if project is not None and project_dir is not None:
        from henosis.ontology.probe import probe_expressions

        issues += probe_expressions(project, entity_types, project_dir)

    return ValidationResult(issues=issues)


def validate_project(project_dir: Path) -> ValidationResult:
    project_dir = Path(project_dir)
    docs = load_all_documents(project_dir)
    return validate_documents(docs, project_dir=project_dir)
