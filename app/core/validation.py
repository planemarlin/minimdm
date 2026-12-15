"""Config-based "soft" validation rules — see docs/reference.md#validation-rules.

Unlike the hard `required`/`type`/`unique` constraints (enforced entirely by the
database, see app/core/table_manager.py), the rules here never block a write on
their own. `record_violations()` is a pure computation: it returns a list of
violations for the caller to act on (require confirmation, flag an import row,
etc.) and never raises.

Rules name attributes by their config key, but a `reference:` attribute is stored
in the column `<key>_id`. `_by_attribute_key()` bridges the two, so callers pass a
record keyed by column name, as it is written to the database.

`min`/`max` on number and date attributes are also checked in plain Python:
Cerberus silently passes a comparison that raises TypeError (datetime against
date, a number against a quoted bound), and comparing a Decimal with a float
bound such as 0.7 gets the boundary value wrong.

A rule that cannot work never stops the config from loading. `check_rules()`
reports it, and `record_violations()` ignores it.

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

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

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

# Attribute types that can be meaningfully compared with each other (`compare`)
# or that hold text (`char_class`).
TYPE_GROUPS = {
    "integer": "number",
    "numeric": "number",
    "date": "date",
    "string": "text",
    "text": "text",
    "email": "text",
    "boolean": "boolean",
}

_TRUE_WORDS = ("true", "1", "yes", "t")
_FALSE_WORDS = ("false", "0", "no", "f")


def _column_name(obj_config: dict, key: str) -> str:
    """The attribute's configured display name, or its key when it has none."""
    attr = (obj_config.get("attributes") or {}).get(key) or {}
    return attr.get("name") or key


def _is_reference(obj_config: dict, key: str) -> bool:
    return bool(((obj_config.get("attributes") or {}).get(key) or {}).get("reference"))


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


def parse_date_bound(value) -> date | None:
    """Read a `min`/`max` setting of a date attribute, or None if it is not a date.

    YAML gives a `date` or `datetime` for an unquoted value; a quoted value or a
    JSON config gives an ISO 8601 string.
    """
    if isinstance(value, date):  # also true for datetime
        return value
    if isinstance(value, str):
        for parse in (date.fromisoformat, datetime.fromisoformat):
            try:
                return parse(value)
            except ValueError:
                pass
    return None


def parse_number_bound(value) -> Decimal | None:
    """Read a number from the config, quoted or not, or None if it is not one.

    Going through `str` keeps 0.7 as 0.7 instead of the nearest binary float.
    """
    if isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _group(attr: dict) -> str | None:
    return TYPE_GROUPS.get(attr.get("type", "string"))


def _read_as(attr: dict, value):
    """Read `value` as what `attr`'s column holds, or None if it cannot be that."""
    if attr.get("reference"):
        try:
            return str(uuid.UUID(str(value)))
        except ValueError:
            return None
    group = _group(attr)
    if group == "date":
        return parse_date_bound(value)
    if group == "number":
        return parse_number_bound(value)
    if group == "boolean":
        word = str(value).lower()
        return True if word in _TRUE_WORDS else False if word in _FALSE_WORDS else None
    if group == "text":
        # YAML reads an unquoted yes/no as a boolean, which no text equals.
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        return str(value)
    return value


def _equals(attr: dict, actual, expected) -> bool:
    """Whether a stored or submitted value is the one `required_if.equals` names."""
    if expected is None:
        return actual is None
    if actual in (None, ""):
        return False
    wanted, found = _read_as(attr, expected), _read_as(attr, actual)
    if isinstance(found, datetime):
        # A date without a time matches any time on that day.
        if not isinstance(wanted, datetime):
            found = found.date()
        found, wanted = _comparable(found, wanted)
    return wanted is not None and found == wanted


def _rule_problem(attributes: dict, attr: dict, rule: str, setting) -> str | None:
    """Why this rule can never work as configured, or None if it can."""
    is_reference = bool(attr.get("reference"))
    group = _group(attr)

    if rule in ("min", "max"):
        if is_reference:
            return f"{rule} does not apply to reference attributes"
        if group == "date" and parse_date_bound(setting) is None:
            return f"{rule} '{setting}' is not a date (expected YYYY-MM-DD)"
        if group == "number" and parse_number_bound(setting) is None:
            return f"{rule} '{setting}' is not a number"
        if group == "text" and not isinstance(setting, str):
            return f"{rule} '{setting}' cannot be compared with text"

    elif rule == "char_class":
        if is_reference:
            return "char_class does not apply to reference attributes"
        if setting not in ("alpha", "alnum"):
            return f"char_class '{setting}' is invalid (must be alpha or alnum)"
        if group != "text":
            return "char_class only applies to string, text, or email attributes"

    elif rule == "forbidden_if_absent":
        if not isinstance(setting, str) or setting not in attributes:
            return f"forbidden_if_absent '{setting}' not found in attributes"

    elif rule == "required_if":
        field = setting.get("field") if isinstance(setting, dict) else None
        if not isinstance(field, str) or field not in attributes:
            return f"required_if.field '{field}' not found in attributes"
        expected = setting.get("equals")
        if expected is not None and _read_as(attributes[field], expected) is None:
            return f"required_if.equals '{expected}' can never match the values of '{field}'"

    elif rule == "compare":
        field = setting.get("field") if isinstance(setting, dict) else None
        if not isinstance(field, str) or field not in attributes:
            return f"compare.field '{field}' not found in attributes"
        op = setting.get("op")
        if not isinstance(op, str) or op not in _COMPARE_OPS:
            return f"compare.op '{op}' is invalid (must be gt, gte, lt, lte, eq, or ne)"
        other = attributes[field]
        if is_reference or other.get("reference"):
            if not (is_reference and other.get("reference")):
                return (
                    f"compare.field '{field}' has an incompatible type"
                    " (a reference can only be compared with a reference)"
                )
            if op not in ("eq", "ne"):
                return f"compare.op '{op}' does not apply to reference attributes (use eq or ne)"
        elif group != _group(other):
            return (
                f"compare.field '{field}' has an incompatible type"
                f" ('{other.get('type', 'string')}' vs '{attr.get('type', 'string')}')"
            )
    return None


def check_rules(obj_config: dict) -> tuple[dict, list[tuple[str, str]]]:
    """Separate an object's rules that can work from those that cannot.

    Returns the attributes with the unusable rules removed, and one
    `(attribute key, problem)` pair for each rule that was removed.
    """
    attributes = obj_config.get("attributes") or {}
    usable, problems = {}, []
    for attr_key, attr in attributes.items():
        usable[attr_key] = dict(attr)
        for rule in ("min", "max", "char_class", "required_if", "forbidden_if_absent", "compare"):
            setting = attr.get(rule)
            if setting is None:
                continue
            problem = _rule_problem(attributes, attr, rule, setting)
            if problem:
                problems.append((attr_key, problem))
                del usable[attr_key][rule]
    return usable, problems


def _canonical_id(value):
    """One spelling for a referenced record's ID.

    A record read from the database holds a UUID object, a request holds a string
    in whatever case the client used, and the config holds a string.
    """
    if value in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return str(value)


def _by_attribute_key(obj_config: dict, document: dict) -> dict:
    """Return the record with each reference value also under its attribute key."""
    result = dict(document)
    for attr_key, attr in (obj_config.get("attributes") or {}).items():
        if attr.get("reference"):
            result[attr_key] = _canonical_id(document.get(f"{attr_key}_id"))
    return result


def _bound_violations(obj_config: dict, document: dict) -> list[dict]:
    """`min`/`max` on number and date attributes."""
    violations = []
    for attr_key, attr in (obj_config.get("attributes") or {}).items():
        group = _group(attr)
        value = document.get(attr_key)
        if group not in ("number", "date") or value in (None, ""):
            continue
        for rule, is_broken in (("min", lambda v, b: v < b), ("max", lambda v, b: v > b)):
            if attr.get(rule) is None:
                continue
            if group == "number":
                bound = parse_number_bound(attr[rule])
                words = "at least" if rule == "min" else "at most"
                try:
                    number = Decimal(str(value))
                except InvalidOperation:
                    continue
                broken = number.is_nan() or is_broken(number, bound)
            else:
                bound = parse_date_bound(attr[rule])
                words = "on or after" if rule == "min" else "on or before"
                if not isinstance(value, datetime):
                    continue
                # A bound without a time covers the whole of that day.
                if isinstance(bound, datetime):
                    broken = is_broken(*_comparable(value, bound))
                else:
                    broken = is_broken(value.date(), bound)
            if broken:
                violations.append({
                    "attribute": attr_key,
                    "rule": rule,
                    "message": f"must be {words} {_format_value(bound)}",
                })
    return violations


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
        other = self._name_of(spec["field"])
        # A referenced record's ID means nothing to a reader, so leave it out.
        if not _is_reference(self._config["obj_config"], spec["field"]):
            other = f"{other} ({_format_value(other_val)})"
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

        # Number and date bounds are checked by `_bound_violations`.
        if _group(attr) not in ("number", "date"):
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
            expected = rule["equals"]
            other_attr = obj_config["attributes"][rule["field"]]
            condition_met = _equals(other_attr, other_val, expected)
            if other_attr.get("reference"):
                reason = f"of the selected {other}"
            else:
                shown = expected if expected is None else _read_as(other_attr, expected)
                reason = f"{other} is {_format_value(shown)}"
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

    `document` is keyed by column name, and must be the full, merged record —
    existing values for an update, overlaid with the incoming change — not just the
    fields present in a given request, since cross-field rules (`compare`,
    `forbidden_if_absent`, `required_if`) need both sides even when only one is
    being edited.
    """
    obj_config = {**obj_config, "attributes": check_rules(obj_config)[0]}
    document = _by_attribute_key(obj_config, document)
    violations = _required_if_violations(obj_config, document)
    violations += _bound_violations(obj_config, document)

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
