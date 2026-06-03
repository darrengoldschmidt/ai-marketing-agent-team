"""
JSON Schema draft 2020-12 validator (D-027, Phase 2.3).

Stdlib-only. Pure offline. Matches the zero-dep precedent set by lib/compliance_lint/.

Scope: the subset of JSON Schema draft 2020-12 used by the contract files in
schemas/. NOT a general-purpose draft 2020-12 validator. Supported keywords:

  type / enum / const
  properties / required / additionalProperties (false only)
  items / minItems / maxItems / uniqueItems
  minLength / maxLength / pattern
  minimum / maximum
  $ref (resolved against root $defs)
  $defs
  allOf / anyOf / oneOf
  if / then / else

Unsupported keywords are silently ignored. The validator is conservative:
keywords not understood do NOT cause validation failure; they are documented
as no-ops below. If you add a schema feature that requires a new keyword,
extend this validator in the same change.

Public entry points
-------------------
validate(instance, schema) -> list[ValidationError]
    Returns a list of validation errors. Empty list means valid.

cli(): python -m lib.orchestrator.validate <schema_path> <instance_path>
    Prints errors to stderr, exits 0 on success, 1 on validation failure,
    2 on usage error. Used by the /run-pipeline slash command between every
    agent handoff (D-027).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any


class ValidationError(dict):
    """Error record. Dict subclass so it serializes as JSON cleanly.

    Keys
    ----
    path : str
        JSONPath-ish location in the instance (e.g., "$.researchAndPositioning.hookEngineering.hookLibrary[0].specificityScore").
    message : str
        Human-readable error.
    schema_path : str
        Location in the schema that produced the error.
    """

    def __init__(self, path: str, message: str, schema_path: str = "") -> None:
        super().__init__(path=path, message=message, schema_path=schema_path)


# ─────────────────────────────────────────────────────────────────────────────
# Type checks
# ─────────────────────────────────────────────────────────────────────────────

_TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    # JSON Schema number = integer or float; bool is NOT a number.
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _type_matches(value: Any, type_decl: Any) -> bool:
    """Match a value against a JSON Schema `type` declaration.

    type_decl may be a string (single type) or a list of strings (union).
    """
    if isinstance(type_decl, str):
        check = _TYPE_CHECKS.get(type_decl)
        return check(value) if check else True
    if isinstance(type_decl, list):
        return any(_type_matches(value, t) for t in type_decl)
    return True


# ─────────────────────────────────────────────────────────────────────────────
# $ref resolution
# ─────────────────────────────────────────────────────────────────────────────


def _resolve_ref(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    """Resolve an in-document $ref like '#/$defs/Foo' against the root schema.

    Only internal refs are supported. External refs raise — every contract
    schema is self-contained per schemas/README.md.
    """
    if not ref.startswith("#/"):
        raise ValueError(
            f"External or unsupported $ref: {ref!r}. Only in-document $refs "
            "starting with '#/' are supported."
        )
    parts = ref[2:].split("/")
    node: Any = root
    for part in parts:
        # JSON Pointer unescape (~1 → /, ~0 → ~). We do not currently use these
        # in our schemas, but apply them defensively.
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise ValueError(f"$ref {ref!r} could not be resolved at segment {part!r}")
        node = node[part]
    if not isinstance(node, dict):
        raise ValueError(f"$ref {ref!r} did not resolve to a schema object")
    return node


# ─────────────────────────────────────────────────────────────────────────────
# Core validation
# ─────────────────────────────────────────────────────────────────────────────


def _validate(
    instance: Any,
    schema: Any,
    root: dict[str, Any],
    path: str,
    schema_path: str,
) -> list[ValidationError]:
    """Recursive workhorse.

    Returns a list of ValidationError records (possibly empty).
    """
    errors: list[ValidationError] = []

    # Booleans-as-schemas: `true` accepts everything, `false` rejects everything.
    if schema is True:
        return errors
    if schema is False:
        return [ValidationError(path, "schema is false (rejects all values)", schema_path)]

    if not isinstance(schema, dict):
        return [ValidationError(path, f"invalid schema (not object): {schema!r}", schema_path)]

    # $ref takes precedence in draft <= 2019. In draft 2020-12, $ref may sit
    # alongside other keywords, but for our schemas we only use $ref alone.
    if "$ref" in schema:
        try:
            resolved = _resolve_ref(schema["$ref"], root)
        except ValueError as e:
            errors.append(ValidationError(path, str(e), schema_path + "/$ref"))
            return errors
        errors.extend(_validate(instance, resolved, root, path, schema_path + f"/$ref->{schema['$ref']}"))
        # Continue with sibling keywords (draft 2020-12 semantics).

    # type
    if "type" in schema:
        if not _type_matches(instance, schema["type"]):
            errors.append(
                ValidationError(
                    path,
                    f"expected type {schema['type']!r}, got {_jsonschema_typename(instance)!r}",
                    schema_path + "/type",
                )
            )

    # enum
    if "enum" in schema:
        if instance not in schema["enum"]:
            errors.append(
                ValidationError(
                    path,
                    f"value {instance!r} not in enum {schema['enum']!r}",
                    schema_path + "/enum",
                )
            )

    # const
    if "const" in schema:
        if instance != schema["const"]:
            errors.append(
                ValidationError(
                    path,
                    f"value {instance!r} does not equal const {schema['const']!r}",
                    schema_path + "/const",
                )
            )

    # String keywords
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(
                ValidationError(
                    path,
                    f"string length {len(instance)} < minLength {schema['minLength']}",
                    schema_path + "/minLength",
                )
            )
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(
                ValidationError(
                    path,
                    f"string length {len(instance)} > maxLength {schema['maxLength']}",
                    schema_path + "/maxLength",
                )
            )
        if "pattern" in schema:
            try:
                if re.search(schema["pattern"], instance) is None:
                    errors.append(
                        ValidationError(
                            path,
                            f"string {instance!r} does not match pattern {schema['pattern']!r}",
                            schema_path + "/pattern",
                        )
                    )
            except re.error as e:
                errors.append(
                    ValidationError(
                        path,
                        f"invalid pattern in schema: {e}",
                        schema_path + "/pattern",
                    )
                )

    # Number keywords (apply to int and float; not bool)
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(
                ValidationError(
                    path,
                    f"value {instance} < minimum {schema['minimum']}",
                    schema_path + "/minimum",
                )
            )
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(
                ValidationError(
                    path,
                    f"value {instance} > maximum {schema['maximum']}",
                    schema_path + "/maximum",
                )
            )

    # Object keywords
    if isinstance(instance, dict):
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        additional_props_allowed = schema.get("additionalProperties", True)

        for prop in required:
            if prop not in instance:
                errors.append(
                    ValidationError(
                        f"{path}.{prop}",
                        f"required property {prop!r} is missing",
                        schema_path + "/required",
                    )
                )

        for key, value in instance.items():
            child_path = f"{path}.{key}"
            if key in properties:
                errors.extend(
                    _validate(
                        value,
                        properties[key],
                        root,
                        child_path,
                        schema_path + f"/properties/{key}",
                    )
                )
            else:
                # additionalProperties: false means any unknown key is an error.
                # additionalProperties: true (or omitted) means any key is allowed.
                # additionalProperties: <schema> validates against that schema.
                if additional_props_allowed is False:
                    errors.append(
                        ValidationError(
                            child_path,
                            f"additional property {key!r} is not allowed",
                            schema_path + "/additionalProperties",
                        )
                    )
                elif isinstance(additional_props_allowed, dict):
                    errors.extend(
                        _validate(
                            value,
                            additional_props_allowed,
                            root,
                            child_path,
                            schema_path + "/additionalProperties",
                        )
                    )

    # Array keywords
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(
                ValidationError(
                    path,
                    f"array length {len(instance)} < minItems {schema['minItems']}",
                    schema_path + "/minItems",
                )
            )
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(
                ValidationError(
                    path,
                    f"array length {len(instance)} > maxItems {schema['maxItems']}",
                    schema_path + "/maxItems",
                )
            )
        if schema.get("uniqueItems") is True:
            # Use JSON-encoded form as canonical identity for uniqueness check.
            seen: set[str] = set()
            for idx, item in enumerate(instance):
                key = json.dumps(item, sort_keys=True, default=str)
                if key in seen:
                    errors.append(
                        ValidationError(
                            f"{path}[{idx}]",
                            "duplicate item in array with uniqueItems=true",
                            schema_path + "/uniqueItems",
                        )
                    )
                seen.add(key)

        items_schema = schema.get("items")
        if items_schema is not None:
            for idx, item in enumerate(instance):
                errors.extend(
                    _validate(
                        item,
                        items_schema,
                        root,
                        f"{path}[{idx}]",
                        schema_path + "/items",
                    )
                )

    # allOf — every subschema must pass.
    if "allOf" in schema:
        for idx, sub in enumerate(schema["allOf"]):
            errors.extend(
                _validate(instance, sub, root, path, schema_path + f"/allOf[{idx}]")
            )

    # anyOf — at least one subschema must pass.
    if "anyOf" in schema:
        branch_errors: list[list[ValidationError]] = []
        for idx, sub in enumerate(schema["anyOf"]):
            branch = _validate(instance, sub, root, path, schema_path + f"/anyOf[{idx}]")
            branch_errors.append(branch)
            if not branch:
                break
        else:
            # No branch succeeded — surface the union of errors with a header.
            errors.append(
                ValidationError(
                    path,
                    "value does not match any anyOf branch; see nested errors",
                    schema_path + "/anyOf",
                )
            )
            for idx, branch in enumerate(branch_errors):
                for e in branch:
                    errors.append(
                        ValidationError(
                            e["path"],
                            f"anyOf[{idx}]: {e['message']}",
                            e["schema_path"],
                        )
                    )

    # oneOf — exactly one subschema must pass.
    if "oneOf" in schema:
        pass_count = 0
        branch_errors_one: list[list[ValidationError]] = []
        for idx, sub in enumerate(schema["oneOf"]):
            branch = _validate(instance, sub, root, path, schema_path + f"/oneOf[{idx}]")
            branch_errors_one.append(branch)
            if not branch:
                pass_count += 1
        if pass_count != 1:
            errors.append(
                ValidationError(
                    path,
                    f"value matches {pass_count} oneOf branches (expected exactly 1)",
                    schema_path + "/oneOf",
                )
            )

    # if/then/else — `if` validates silently. If it passes, `then` applies.
    # If it fails, `else` applies. Errors inside `if` itself are never surfaced.
    if "if" in schema:
        if_errors = _validate(instance, schema["if"], root, path, schema_path + "/if")
        if not if_errors and "then" in schema:
            errors.extend(
                _validate(instance, schema["then"], root, path, schema_path + "/then")
            )
        elif if_errors and "else" in schema:
            errors.extend(
                _validate(instance, schema["else"], root, path, schema_path + "/else")
            )

    return errors


def _jsonschema_typename(value: Any) -> str:
    """Return the JSON Schema type name for a Python value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────


def validate(instance: Any, schema: dict[str, Any]) -> list[ValidationError]:
    """Validate `instance` against `schema`.

    Returns a list of ValidationError records. Empty list means valid.

    The schema's $defs are resolved as the root for any $ref references.
    """
    return _validate(instance, schema, schema, path="$", schema_path="")


def validate_or_raise(instance: Any, schema: dict[str, Any]) -> None:
    """Same as validate() but raises ValueError with a formatted message on
    first failure. Convenience for callers that just want pass/fail."""
    errors = validate(instance, schema)
    if errors:
        lines = [f"  {e['path']}: {e['message']}" for e in errors[:20]]
        more = "" if len(errors) <= 20 else f"\n  ... and {len(errors) - 20} more"
        raise ValueError("schema validation failed:\n" + "\n".join(lines) + more)


def load_schema(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_instance(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def cli() -> int:
    """python -m lib.orchestrator.validate <schema_path> <instance_path>

    Exits:
      0 — instance validates against schema
      1 — validation failed; errors printed to stderr as JSON
      2 — usage error or file-read error
    """
    if len(sys.argv) != 3:
        print(
            "usage: python -m lib.orchestrator.validate <schema_path> <instance_path>",
            file=sys.stderr,
        )
        return 2
    try:
        schema = load_schema(sys.argv[1])
        instance = load_instance(sys.argv[2])
    except (OSError, json.JSONDecodeError) as e:
        print(f"error loading files: {e}", file=sys.stderr)
        return 2
    errors = validate(instance, schema)
    if errors:
        print(
            json.dumps({"valid": False, "errors": errors}, indent=2),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"valid": True}))
    return 0


if __name__ == "__main__":
    sys.exit(cli())
