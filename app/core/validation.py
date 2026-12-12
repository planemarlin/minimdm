"""Config-based "soft" validation rules — see docs/reference.md#validation-rules.

Unlike the hard `required`/`type`/`unique` constraints (enforced entirely by the
database, see app/core/table_manager.py), the rules here never block a write on
their own. `record_violations()` is a pure computation: it returns a list of
violations for the caller to act on (require confirmation, flag an import row,
etc.) and never raises.

Two Cerberus quirks shaped this module's shape:

- `dependencies` + `required` does not implement "required only if condition X
  holds" the way it might look — `required` is checked independently of
  `dependencies`. A genuinely conditional requirement (`required_if`) is
  implemented as a plain Python pre-pass instead of forcing it through
  Cerberus.
- `check_with` needs each attribute's own rule parameters (e.g. which
  `char_class`) available on `self.schema[field]`/`self.document`, which only
  works for named `_check_with_<rule>` methods on a `Validator` subclass, not
  a bare callable (which Cerberus invokes with just `(field, value, error)`,
  no document access). Storing a parameter like `char_class: "alpha"` as a
  sibling schema key requires a matching `_validate_<rule>` method to exist
  too — Cerberus's schema compiler otherwise rejects the key as an "unknown
  rule"; those `_validate_*` methods below are intentionally no-ops, since the
  actual check happens in `_check_with_*`.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from cerberus import Validator

_COMPARE_OPS = {
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
}

# How an operator reads in a violation message; dates have their own wording where it differs.
_COMPARE_WORDS = {
    "gt": "greater than",
    "gte": "at least",
    "lt": "less than",
    "lte": "at most",
    "eq": "equal to",
    "ne": "different from",
}
_COMPARE_DATE_WORDS = {"gt": "after", "gte": "on or after", "lt": "before", "lte": "on or before"}

_CHAR_CLASS_WORDS = {"alpha": "letters", "alnum": "letters and digits"}


def _column_name(obj_config: dict, key: str) -> str:
    """The attribute's configured display name, or its key when it has none."""
    attr = (obj_config.get("attributes") or {}).get(key) or {}
    return attr.get("name") or key


def _format_value(value) -> str:
    """Show a value the way a user would write it, not as Python would."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        if value.hour == value.minute == value.second == 0:
            return value.date().isoformat()
        return value.strftime("%Y-%m-%d %H:%M:%S" if value.second else "%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _comparable(a, b):
    """Make two values safely comparable.

    A naive and a timezone-aware datetime raise TypeError when compared — e.g. an
    update sending `"...Z"` for one side while the other side comes from a naive
    `date` column. Treat naive values as UTC when the other side is aware.
    """
    if isinstance(a, datetime) and isinstance(b, datetime):
        if (a.tzinfo is None) != (b.tzinfo is None):
            a = a if a.tzinfo else a.replace(tzinfo=timezone.utc)
            b = b if b.tzinfo else b.replace(tzinfo=timezone.utc)
    return a, b


class _RuleValidator(Validator):
    def _name_of(self, key):
        return _column_name(self._config["obj_config"], key)

    def _validate_char_class(self, char_class, field, value):
        """{'type': 'string'}"""

    def _check_with_char_class(self, field, value):
        if value in (None, ""):
            return
        char_class = self.schema[field].get("char_class")
        # A string attribute can receive a native JSON number/bool from the API
        # (only Integer/Numeric/DateTime/Boolean columns are coerced), so don't
        # assume `value` is already a str.
        value = str(value)
        ok = value.isalpha() if char_class == "alpha" else value.isalnum()
        if not ok:
            self._error(field, f"char_class:must contain only {_CHAR_CLASS_WORDS[char_class]}")

    def _validate_forbidden_if_absent(self, other_field, field, value):
        """{'type': 'string'}"""

    def _check_with_forbidden_if_absent(self, field, value):
        if value in (None, ""):
            return
        other_field = self.schema[field].get("forbidden_if_absent")
        if self.document.get(other_field) in (None, ""):
            self._error(
                field,
                f"forbidden_if_absent:must be empty because {self._name_of(other_field)} is empty",
            )

    def _validate_compare(self, compare, field, value):
        """{'type': 'dict'}"""

    def _check_with_compare(self, field, value):
        if value in (None, ""):
            return
        spec = self.schema[field].get("compare") or {}
        other_val = self.document.get(spec.get("field"))
        if other_val in (None, ""):
            return
        op = spec["op"]
        fn = _COMPARE_OPS[op]
        other = f"{self._name_of(spec['field'])} ({_format_value(other_val)})"
        try:
            ok = fn(*_comparable(value, other_val))
        except TypeError:
            # record_violations() never raises (see module docstring): a pair that
            # can't be ordered is itself a violation, not a 500.
            self._error(
                field,
                f"compare:cannot be compared with {other} because the types differ",
            )
            return
        if not ok:
            words = _COMPARE_WORDS[op]
            if isinstance(other_val, date):
                words = _COMPARE_DATE_WORDS.get(op, words)
            self._error(field, f"compare:must be {words} {other}")


def build_cerberus_schema(obj_config: dict) -> dict:
    """Build a Cerberus schema covering only attributes that declare a rule.

    Attributes with no rule keys are omitted entirely; combined with
    `allow_unknown=True` on the Validator, this keeps type/required/unique
    checks (already enforced by the database) fully out of Cerberus's scope.
    """
    schema: dict = {}
    for attr_key, attr in (obj_config.get("attributes") or {}).items():
        field_schema: dict = {}
        check_with = []

        if attr.get("min") is not None:
            field_schema["min"] = attr["min"]
        if attr.get("max") is not None:
            field_schema["max"] = attr["max"]
        if attr.get("char_class"):
            field_schema["char_class"] = attr["char_class"]
            check_with.append("char_class")
        if attr.get("forbidden_if_absent"):
            field_schema["forbidden_if_absent"] = attr["forbidden_if_absent"]
            check_with.append("forbidden_if_absent")
        if attr.get("compare"):
            field_schema["compare"] = attr["compare"]
            check_with.append("compare")

        if check_with:
            field_schema["check_with"] = check_with if len(check_with) > 1 else check_with[0]
        if field_schema:
            field_schema.setdefault("nullable", True)
            schema[attr_key] = field_schema
    return schema


def _required_if_violations(obj_config: dict, document: dict) -> list[dict]:
    violations = []
    for attr_key, attr in (obj_config.get("attributes") or {}).items():
        rule = attr.get("required_if")
        if not rule:
            continue

        other_val = document.get(rule["field"])
        other = _column_name(obj_config, rule["field"])
        if "equals" in rule:
            condition_met = other_val == rule["equals"]
            reason = f"{other} is {_format_value(rule['equals'])}"
        else:
            condition_met = other_val not in (None, "")
            reason = f"{other} is filled in"

        if condition_met and document.get(attr_key) in (None, ""):
            violations.append({
                "attribute": attr_key,
                "rule": "required_if",
                "message": f"required because {reason}",
            })
    return violations


def record_violations(obj_config: dict, document: dict) -> list[dict]:
    """Return `[{"attribute", "rule", "message"}, ...]` for every rule violated.

    `document` must be the full, merged record — existing values for an update,
    overlaid with the incoming change — not just the fields present in a given
    request, since cross-field rules (`compare`, `forbidden_if_absent`,
    `required_if`) need both sides even when only one is being edited.
    """
    violations = _required_if_violations(obj_config, document)

    schema = build_cerberus_schema(obj_config)
    if schema:
        doc = {k: (None if v == "" else v) for k, v in document.items()}
        validator = _RuleValidator(schema, allow_unknown=True, obj_config=obj_config)
        validator.validate(doc)
        for err in validator._errors:
            if err.rule == "min":
                rule, message = "min", f"must be at least {_format_value(err.constraint)}"
            elif err.rule == "max":
                rule, message = "max", f"must be at most {_format_value(err.constraint)}"
            elif err.info:
                info_msg = str(err.info[0])
                rule, message = (
                    info_msg.split(":", 1) if ":" in info_msg else ("check_with", info_msg)
                )
            else:
                rule, message = (err.rule or "rule"), str(err)
            violations.append({"attribute": err.field, "rule": rule, "message": message})

    # List them in the order the columns appear in the config, which is the order on screen.
    order = {key: i for i, key in enumerate(obj_config.get("attributes") or {})}
    return sorted(violations, key=lambda v: order.get(v["attribute"], len(order)))
