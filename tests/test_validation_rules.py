"""Config-based validation rules (v0.8.0) — see docs/reference.md's "Validation
Rules" section for the full contract, and docs/known_issues.md's Open
Issues section for what's intentionally deferred (allowed-value lists,
reference_state) and why.

The `validation_demo` object lives in tests/conftest.py's SAMPLE_CONFIG (not
here) so it's synced once by the session-scoped `client` fixture like every
other test object, and cleaned up per-test by the shared `clean_records`
fixture.
"""

import json
import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from app.api import schemas_api
from app.api.import_export import _template_example_value
from app.core.schema_loader import load_config, rule_warnings, validate_config
from app.core.validation import record_violations


def _create(client, **attrs):
    return client.post("/api/records/test/validation_demo", json=attrs)


def test_min_max_violation_requires_confirmation(client, clean_records):
    resp = _create(client, unit_price=-5)
    assert resp.status_code == 422
    body = resp.json()
    assert body["confirmation_required"] is True
    assert any(v["attribute"] == "unit_price" for v in body["validation_rule_violations"])

    resp = client.post(
        "/api/records/test/validation_demo",
        json={"unit_price": -5},
        params={"confirm_validation_override": "true"},
    )
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "invalid"


def test_char_class_alpha_allows_unicode_letters_rejects_digits(client, clean_records):
    resp = _create(client, display_name="Renée")
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    resp = _create(client, display_name="abc123")
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_char_class_alnum_rejects_special_characters(client, clean_records):
    resp = _create(client, code="AB12")
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    resp = _create(client, code="AB-12#")
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_required_if_value_scoped(client, clean_records):
    # country != US: state may be absent
    resp = _create(client, country="DE")
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    # country == US: state is now required
    resp = _create(client, country="US")
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_required_if_presence_scoped(client, clean_records):
    # contact_name absent: contact_phone may be absent
    resp = _create(client)
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    # contact_name present: contact_phone is now required
    resp = _create(client, contact_name="Alice")
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_forbidden_if_absent(client, clean_records):
    # both absent: fine
    resp = _create(client)
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    # secondary_ref present while primary_ref absent: violates the rule
    resp = _create(client, secondary_ref="X")
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_compare_field_end_date_after_start_date(client, clean_records):
    resp = _create(client, start_date="2026-01-01", end_date="2026-06-01")
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    resp = _create(client, start_date="2026-06-01", end_date="2026-01-01")
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_compare_field_checked_on_update_of_only_one_side(client, clean_records):
    """A cross-field rule must see the full merged record, not just the
    fields present in a given request — editing only end_date must still be
    checked against the record's existing start_date."""
    create_resp = _create(client, start_date="2026-01-01", end_date="2026-06-01")
    assert create_resp.status_code == 201
    record_id = create_resp.json()["_id"]

    # Only end_date is edited; start_date isn't resent — the merged record
    # (start_date=2026-01-01, end_date=2025-01-01) violates `compare`.
    resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"end_date": "2025-01-01"},
    )
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True

    resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"end_date": "2025-01-01"},
        params={"confirm_validation_override": "true"},
    )
    assert resp.status_code == 200
    assert resp.json()["_validation_status"] == "invalid"


def test_override_persists_validation_status_and_audit_event(client, clean_records):
    resp = client.post(
        "/api/records/test/validation_demo",
        json={"unit_price": -5},
        params={"confirm_validation_override": "true", "override_reason": "known bad legacy data"},
    )
    assert resp.status_code == 201
    record_id = resp.json()["_id"]

    audit_resp = client.get("/api/audit", params={"schema": "test", "obj": "validation_demo"})
    matching = [e for e in audit_resp.json()["records"] if e["record_id"] == record_id]
    actions = [e["action"] for e in matching]
    assert "VALIDATION_OVERRIDE" in actions


def test_hard_constraints_are_not_overridable(client, clean_records):
    """confirm_validation_override must never bypass required/type/unique checks."""
    resp = client.post(
        "/api/records/test/validation_demo",
        json={"unit_price": "not-a-number"},
        params={"confirm_validation_override": "true"},
    )
    assert resp.status_code == 422
    assert "confirmation_required" not in resp.json()


def test_publish_recomputes_validation_status_not_copies_it(client, clean_records):
    """publish_record never blocks on an invalid record (informational only), and
    recomputes _validation_status against the promoted data rather than copying
    the draft's stale status."""
    create_resp = client.post(
        "/api/records/test/validation_demo",
        json={"unit_price": -5},
        params={"confirm_validation_override": "true"},
    )
    assert create_resp.status_code == 201
    record_id = create_resp.json()["_id"]
    assert create_resp.json()["_validation_status"] == "invalid"

    # Editing the active record creates a draft alongside it (draft-copy-on-edit).
    fix_resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"unit_price": 100},
    )
    assert fix_resp.status_code == 200
    assert fix_resp.json()["draft"] is True
    assert fix_resp.json()["_validation_status"] == "valid"
    draft_id = fix_resp.json()["id"]

    publish_resp = client.post(f"/api/records/test/validation_demo/{draft_id}/publish")
    assert publish_resp.status_code == 200

    active = client.get(f"/api/records/test/validation_demo/{record_id}").json()
    assert active["_validation_status"] == "valid"


def test_publish_does_not_block_a_still_invalid_record(client, clean_records):
    """A publisher must be able to promote a draft that still violates a rule —
    publishing is informational only and never requires its own override/confirm
    step, per the design doc's locked decision. The promoted active record must
    correctly carry _validation_status: "invalid", not silently flip to "valid"."""
    create_resp = client.post(
        "/api/records/test/validation_demo",
        json={"unit_price": -5},
        params={"confirm_validation_override": "true"},
    )
    assert create_resp.status_code == 201
    record_id = create_resp.json()["_id"]

    # Edit some other field, leaving unit_price still invalid — no override needed
    # here because unit_price isn't part of this request, but the merged record
    # (used for validation) is still invalid, so the draft is created as invalid.
    edit_resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"code": "AB12"},
        params={"confirm_validation_override": "true"},
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["_validation_status"] == "invalid"
    draft_id = edit_resp.json()["id"]

    # Publish must succeed outright — no confirmation_required, no 422.
    publish_resp = client.post(f"/api/records/test/validation_demo/{draft_id}/publish")
    assert publish_resp.status_code == 200
    assert "confirmation_required" not in publish_resp.json()

    active = client.get(f"/api/records/test/validation_demo/{record_id}").json()
    assert active["_validation_status"] == "invalid"
    assert active["unit_price"] == -5


def test_import_never_hard_fails_on_rule_violation_but_flags_rows(client, clean_records):
    csv_content = "code,unit_price\nAB12,100\nCD34,-5\n"
    resp = client.post(
        "/api/records/test/validation_demo/import",
        files={"file": ("demo.csv", csv_content, "text/csv")},
    )
    assert resp.status_code in (200, 201)
    body = resp.json()
    assert body["imported"] == 2
    flagged = [r for r in body["rows"] if r.get("_validation_status") == "invalid"]
    assert len(flagged) == 1
    assert flagged[0]["code"] == "CD34"


def test_dangling_rule_references_are_warned_about():
    bad_config = {
        "schemas": {
            "test": {
                "objects": {
                    "widget": {
                        "attributes": {
                            "a": {
                                "name": "A",
                                "type": "string",
                                "required_if": {"field": "does_not_exist", "equals": "x"},
                            },
                            "b": {
                                "name": "B",
                                "type": "string",
                                "forbidden_if_absent": "also_missing",
                            },
                            "c": {
                                "name": "C",
                                "type": "string",
                                "compare": {"op": "bogus_op", "field": "a"},
                            },
                        }
                    }
                }
            }
        }
    }
    assert validate_config(bad_config) == []
    warnings = rule_warnings(bad_config)
    assert any("required_if.field" in w for w in warnings)
    assert any("forbidden_if_absent" in w for w in warnings)
    assert any("compare.op" in w for w in warnings)


def test_invalid_char_class_is_warned_about():
    bad_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "string", "char_class": "numeric"},
        }}}}}
    }
    assert any("char_class" in w for w in rule_warnings(bad_config))


def test_client_cannot_set_validation_status_directly(client, clean_records):
    """_validation_status is a computed system column — a caller-supplied value
    in the request body must be silently ignored, not persisted verbatim."""
    resp = _create(client, unit_price=100, _validation_status="invalid")
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    record_id = resp.json()["_id"]
    resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"unit_price": 200, "_validation_status": "invalid"},
    )
    assert resp.status_code == 200
    assert resp.json()["_validation_status"] == "valid"


def test_required_if_checked_on_update_of_only_the_triggering_field(client, clean_records):
    """Same merged-document requirement as the `compare` case, but for
    `required_if`: editing only `country` (not `state`) must still be checked
    against the record's existing (absent) `state`."""
    create_resp = _create(client, country="DE")
    assert create_resp.status_code == 201
    record_id = create_resp.json()["_id"]

    resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"country": "US"},
    )
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True

    resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"country": "US"},
        params={"confirm_validation_override": "true"},
    )
    assert resp.status_code == 200
    assert resp.json()["_validation_status"] == "invalid"


def test_validation_override_audit_event_on_update(client, clean_records):
    """The VALIDATION_OVERRIDE audit event must also fire on update, not just
    create — every update_record branch (draft-copy-on-edit, in-place) sets it
    independently and each needs its own coverage."""
    create_resp = _create(client, unit_price=100)
    assert create_resp.status_code == 201
    record_id = create_resp.json()["_id"]

    resp = client.put(
        f"/api/records/test/validation_demo/{record_id}",
        json={"unit_price": -5},
        params={"confirm_validation_override": "true", "override_reason": "known bad update"},
    )
    assert resp.status_code == 200
    draft_id = resp.json()["id"]

    audit_resp = client.get("/api/audit", params={"schema": "test", "obj": "validation_demo"})
    matching = [e for e in audit_resp.json()["records"] if e["record_id"] == draft_id]
    assert "VALIDATION_OVERRIDE" in [e["action"] for e in matching]


def test_upsert_import_flags_violation_without_hard_failing(client, clean_records):
    """The upsert import codepath (_upsert_row) has its own separate
    violation-check-and-set wiring from plain import (_import_row) — covers
    both the fresh-insert and update-existing-active-record branches."""
    _create(client, code="AB12", unit_price=100)

    csv_content = "code,unit_price\nAB12,-5\nCD34,50\n"
    resp = client.post(
        "/api/records/test/validation_demo/import?upsert_key=code",
        files={"file": ("demo.csv", csv_content, "text/csv")},
    )
    assert resp.status_code in (200, 201)
    body = resp.json()
    assert body["updated"] == 1
    assert body["inserted"] == 1
    by_code = {r["code"]: r for r in body["rows"]}
    assert by_code["AB12"]["_validation_status"] == "invalid"
    assert by_code["CD34"]["_validation_status"] == "valid"


def test_inbound_push_flags_violation_without_hard_failing(client, clean_records, inbound_key):
    """_inbound_upsert has its own separate violation-check-and-set wiring from
    both _import_row and _upsert_row — a rule violation on a pushed record
    must not reject the webhook call, and must still stamp _validation_status
    on the resulting draft."""
    res = client.post(
        "/api/inbound/test/validation_demo",
        json={"erp_id": "ERP-1", "item_code": "AB12", "price": -5},
        headers={"X-Api-Key": inbound_key},
    )
    assert res.status_code == 201
    draft_id = res.json()["id"]

    record = client.get(f"/api/records/test/validation_demo/{draft_id}").json()
    assert record["_validation_status"] == "invalid"
    assert record["unit_price"] == -5


def test_publish_new_record_draft_recomputes_validation_status(client, clean_records):
    """The "brand new draft, no master record" branch of publish_record (used
    by requires_draft: true objects) recomputes _validation_status the same
    way as the draft-of-an-existing-active-record branch — a separate code
    path in objects.py that needs its own test."""
    resp = client.post(
        "/api/records/test/governed_item",
        json={"code": "GOV-VAL-1", "unit_price": -5},
        params={"confirm_validation_override": "true"},
    )
    assert resp.status_code == 201
    draft_id = resp.json()["_id"]
    assert resp.json()["_validation_status"] == "invalid"

    publish_resp = client.post(f"/api/records/test/governed_item/{draft_id}/publish")
    assert publish_resp.status_code == 200

    active = client.get(f"/api/records/test/governed_item/{draft_id}").json()
    assert active["_state"] == "active"
    assert active["_validation_status"] == "invalid"


# ---------------------------------------------------------------------------
# Robustness: rules must flag, never crash (pre-v0.8.0 security review)
# ---------------------------------------------------------------------------

def test_compare_handles_naive_vs_timezone_aware_dates(client, clean_records):
    """`date` columns are naive but an API client may send a `Z`/offset timestamp for one
    side. Comparing naive with aware datetimes raises TypeError — it must be handled as
    a normal comparison (or flagged), never an uncaught 500."""
    resp = _create(client, start_date="2026-01-01", end_date="2026-06-01T00:00:00Z")
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    resp = _create(client, start_date="2026-06-01", end_date="2026-01-01T00:00:00Z")
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_compare_naive_vs_aware_on_update_of_only_one_side(client, clean_records):
    created = _create(client, start_date="2026-01-01", end_date="2026-06-01").json()
    resp = client.put(
        f"/api/records/test/validation_demo/{created['id']}",
        json={"end_date": "2025-01-01T00:00:00+02:00"},
    )
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_char_class_accepts_native_json_number_for_string_attribute(client, clean_records):
    """Only Integer/Numeric/DateTime/Boolean columns are coerced, so a JSON number
    can reach a string attribute's `char_class` check — it must be evaluated as text."""
    resp = _create(client, code=12345)  # alnum → valid
    assert resp.status_code == 201
    assert resp.json()["_validation_status"] == "valid"

    resp = _create(client, display_name=12345)  # alpha → violation, not a 500
    assert resp.status_code == 422
    assert resp.json()["confirmation_required"] is True


def test_record_violations_never_raises_on_incomparable_types():
    """Direct contract test: a pair that can't be ordered is a violation, not an exception."""
    from app.core.validation import record_violations

    cfg = {"attributes": {"a": {"compare": {"field": "b", "op": "gt"}}, "b": {}}}
    violations = record_violations(cfg, {"a": "x", "b": 5})
    assert len(violations) == 1
    assert violations[0]["attribute"] == "a"
    assert violations[0]["rule"] == "compare"


def test_compare_across_incompatible_types_is_warned_about():
    bad_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "date", "compare": {"op": "gt", "field": "b"}},
            "b": {"name": "B", "type": "integer"},
        }}}}}
    }
    warnings = rule_warnings(bad_config)
    assert any("compare.field" in w and "incompatible type" in w for w in warnings)


def test_compare_between_integer_and_numeric_is_not_warned_about():
    ok_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "numeric", "compare": {"op": "gte", "field": "b"}},
            "b": {"name": "B", "type": "integer"},
        }}}}}
    }
    assert rule_warnings(ok_config) == []


def test_char_class_on_non_text_attribute_is_warned_about():
    bad_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "integer", "char_class": "alnum"},
        }}}}}
    }
    assert any("char_class only applies to" in w for w in rule_warnings(bad_config))


def test_revert_recomputes_validation_status(client, clean_records):
    """Revert is one more write path: it must recompute _validation_status against the
    restored values instead of leaving whatever the record had before."""
    rec = client.post(
        "/api/records/test/validation_demo",
        json={"unit_price": -5},
        params={"confirm_validation_override": "true"},
    ).json()
    assert rec["_validation_status"] == "invalid"  # version 1

    base = f"/api/records/test/validation_demo/{rec['id']}"
    draft = client.put(base, json={"unit_price": 50}).json()
    published = client.post(f"/api/records/test/validation_demo/{draft['id']}/publish")
    assert published.status_code == 200
    now = client.get(f"/api/records/test/validation_demo/{rec['id']}").json()
    assert (float(now["unit_price"]), now["_validation_status"]) == (50.0, "valid")  # version 2

    assert client.post(f"/api/records/test/validation_demo/{rec['id']}/revert/1").status_code == 200
    back = client.get(f"/api/records/test/validation_demo/{rec['id']}").json()
    assert float(back["unit_price"]) == -5.0
    assert back["_validation_status"] == "invalid"

    assert client.post(f"/api/records/test/validation_demo/{rec['id']}/revert/2").status_code == 200
    fwd = client.get(f"/api/records/test/validation_demo/{rec['id']}").json()
    assert fwd["_validation_status"] == "valid"


def test_inbound_push_accepts_native_json_boolean(client, clean_records, inbound_key):
    res = client.post(
        "/api/inbound/test/validation_demo",
        json={"erp_id": "ERP-B1", "item_code": "AB12", "approved_flag": True},
        headers={"X-Api-Key": inbound_key},
    )
    assert res.status_code == 201
    record = client.get(f"/api/records/test/validation_demo/{res.json()['id']}").json()
    assert record["approved"] is True


def test_inbound_push_with_uncoercible_value_returns_422(client, clean_records, inbound_key):
    res = client.post(
        "/api/inbound/test/validation_demo",
        json={"erp_id": "ERP-B2", "item_code": "AB12", "price": "not-a-number"},
        headers={"X-Api-Key": inbound_key},
    )
    assert res.status_code == 422
    assert "not a valid number" in res.json()["detail"]


# ---------------------------------------------------------------------------
# Why a record is invalid: message wording and the single-record response
# ---------------------------------------------------------------------------

def _messages(attributes, document):
    return {
        v["attribute"]: v["message"]
        for v in record_violations({"attributes": attributes}, document)
    }


def test_messages_use_column_names_and_plain_words():
    attributes = {
        "price": {"name": "Unit Price", "type": "numeric", "min": 0, "max": 100000},
        "low": {"name": "Lowest", "type": "numeric", "max": 2.0},
        "code": {"name": "Code", "char_class": "alnum"},
        "label": {"name": "Label", "char_class": "alpha"},
        "country": {"name": "Country"},
        "state": {"name": "State", "required_if": {"field": "country", "equals": "US"}},
        "contact": {"name": "Contact Name"},
        "phone": {"name": "Contact Phone", "required_if": {"field": "contact"}},
        "first_ref": {"name": "Primary Ref"},
        "second_ref": {"name": "Secondary Ref", "forbidden_if_absent": "first_ref"},
    }
    document = {
        "price": -5, "low": Decimal("3"), "code": "A-1", "label": "a1",
        "country": "US", "contact": "Anna", "second_ref": "x",
    }
    assert _messages(attributes, document) == {
        "price": "must be at least 0",
        "low": "must be at most 2",
        "code": "must contain only letters and digits",
        "label": "must contain only letters",
        "state": "required because Country is US",
        "phone": "required because Contact Name is filled in",
        "second_ref": "must be empty because Primary Ref is empty",
    }


@pytest.mark.parametrize("op, value, other, expected", [
    ("gt", date(2026, 1, 1), date(2026, 3, 1), "must be after Start (2026-03-01)"),
    ("gte", datetime(2026, 1, 1), datetime(2026, 3, 1),
     "must be on or after Start (2026-03-01)"),
    ("lt", datetime(2026, 3, 2), datetime(2026, 3, 1, 14, 30),
     "must be before Start (2026-03-01 14:30)"),
    ("lte", datetime(2026, 3, 2), datetime(2026, 3, 1),
     "must be on or before Start (2026-03-01)"),
    ("gt", 1, Decimal("5.000000"), "must be greater than Start (5)"),
    ("gte", 1, Decimal("1000"), "must be at least Start (1000)"),
    ("lt", 9, 5, "must be less than Start (5)"),
    ("lte", 9, 5, "must be at most Start (5)"),
    ("eq", "a", "b", "must be equal to Start (b)"),
    ("ne", "b", "b", "must be different from Start (b)"),
])
def test_compare_messages(op, value, other, expected):
    attributes = {
        "end": {"name": "End", "compare": {"op": op, "field": "start"}},
        "start": {"name": "Start"},
    }
    assert _messages(attributes, {"end": value, "start": other}) == {"end": expected}


def test_violations_are_listed_in_column_order():
    attributes = {
        "a": {"type": "integer", "min": 0},
        "b": {"required_if": {"field": "a"}},
        "c": {"type": "integer", "max": 0},
    }
    assert list(_messages(attributes, {"a": -1, "c": 1})) == ["a", "b", "c"]


def test_messages_fall_back_to_the_key_without_a_name():
    attributes = {
        "state": {"required_if": {"field": "country", "equals": True}},
        "country": {"type": "boolean"},
    }
    assert _messages(attributes, {"country": True}) == {
        "state": "required because country is true"
    }


def _save_invalid(client, **attrs):
    resp = client.post(
        "/api/records/test/validation_demo",
        json=attrs,
        params={"confirm_validation_override": "true"},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


def test_get_record_lists_every_broken_rule(client, clean_records):
    rid = _save_invalid(
        client, unit_price=-5, code="A-1", start_date="2026-03-01", end_date="2026-01-01"
    )
    record = client.get(f"/api/records/test/validation_demo/{rid}").json()
    assert {(v["attribute"], v["message"]) for v in record["validation_rule_violations"]} == {
        ("unit_price", "must be at least 0"),
        ("code", "must contain only letters and digits"),
        ("end_date", "must be after Start Date (2026-03-01)"),
    }


def test_get_record_omits_violations_for_a_valid_record(client, clean_records):
    resp = _create(client, unit_price=5)
    record = client.get(f"/api/records/test/validation_demo/{resp.json()['id']}").json()
    assert "validation_rule_violations" not in record


@pytest.mark.parametrize("stored, price", [("invalid", 5), ("valid", -5)])
def test_get_record_follows_the_stored_status(client, clean_records, stored, price):
    """Rules can change after a save: the reasons must never disagree with the pill."""
    rid = _save_invalid(client, unit_price=-5)
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    with engine.begin() as conn:
        conn.execute(
            text(
                'UPDATE "test"."validation_demo" SET _validation_status = :s, unit_price = :p'
                " WHERE _id = :id"
            ),
            {"s": stored, "p": price, "id": rid},
        )
    engine.dispose()

    record = client.get(f"/api/records/test/validation_demo/{rid}").json()
    if stored == "invalid":
        assert record["validation_rule_violations"] == []
    else:
        assert "validation_rule_violations" not in record


# ---------------------------------------------------------------------------
# `min`/`max` on date attributes
# ---------------------------------------------------------------------------

def _date_rules(**bounds):
    return {"attributes": {"d": {"name": "Day", "type": "date", **bounds}}}


@pytest.mark.parametrize("bound", [date(2026, 1, 1), "2026-01-01"])
def test_date_min_is_inclusive(bound):
    cfg = _date_rules(min=bound)
    assert record_violations(cfg, {"d": datetime(2026, 1, 1)}) == []
    assert record_violations(cfg, {"d": datetime(2025, 12, 31, 23, 59)}) == [
        {"attribute": "d", "rule": "min", "message": "must be on or after 2026-01-01"}
    ]


def test_date_max_without_a_time_includes_the_whole_day():
    cfg = _date_rules(max=date(2026, 12, 31))
    assert record_violations(cfg, {"d": datetime(2026, 12, 31, 18, 30)}) == []
    assert record_violations(cfg, {"d": datetime(2027, 1, 1)}) == [
        {"attribute": "d", "rule": "max", "message": "must be on or before 2026-12-31"}
    ]


def test_date_bound_with_a_time_and_a_timezone_aware_value():
    cfg = _date_rules(min=datetime(2026, 1, 1, 12, 0))
    aware = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
    assert [v["rule"] for v in record_violations(cfg, {"d": aware})] == ["min"]
    assert record_violations(cfg, {"d": datetime(2026, 1, 1, 13, 0)}) == []


def test_date_bounds_ignore_an_empty_value():
    cfg = _date_rules(min=date(2026, 1, 1), max=date(2026, 12, 31))
    assert record_violations(cfg, {"d": None}) == []
    assert record_violations(cfg, {}) == []


def test_date_bounds_through_the_api(client, clean_records):
    resp = _create(client, review_date="2025-06-01")
    assert resp.status_code == 422
    assert resp.json()["validation_rule_violations"] == [
        {"attribute": "review_date", "rule": "min", "message": "must be on or after 2026-01-01"}
    ]
    assert _create(client, review_date="2027-01-01").status_code == 422
    for day in ("2026-01-01", "2026-12-31"):
        assert _create(client, review_date=day).json()["_validation_status"] == "valid"


def test_date_bounds_flag_an_imported_row(client, clean_records):
    resp = client.post(
        "/api/records/test/validation_demo/import",
        files={"file": ("d.csv", "review_date\n2025-06-01\n2026-06-01\n", "text/csv")},
    )
    assert resp.status_code == 200
    assert [r["_validation_status"] for r in resp.json()["rows"]] == ["invalid", "valid"]


@pytest.mark.parametrize("rule", ["min", "max"])
def test_a_date_bound_that_is_not_a_date_is_warned_about_and_ignored(rule):
    config = {"schemas": {"test": {"objects": {"widget": _date_rules(**{rule: "soon"})}}}}
    assert validate_config(config) == []
    assert rule_warnings(config) == [
        f"[test.widget.d] {rule} 'soon' is not a date (expected YYYY-MM-DD); the rule is ignored"
    ]
    assert record_violations(_date_rules(**{rule: "soon"}), {"d": datetime(2026, 1, 1)}) == []


def test_load_config_keeps_date_settings_json_serialisable(tmp_path):
    """The record pages embed the config as JSON, and YAML reads 2026-01-01 as a date."""
    path = tmp_path / "config.yaml"
    path.write_text("""
minimdm:
  schemas:
    test:
      objects:
        widget:
          attributes:
            d: {type: date, min: 2026-01-01, max: 2026-12-31 12:00:00}
            n: {required_if: {field: d, equals: 2026-06-01}}
""")
    config = load_config(str(path))
    json.dumps(config)
    attrs = config["schemas"]["test"]["objects"]["widget"]["attributes"]
    assert (attrs["d"]["min"], attrs["d"]["max"]) == ("2026-01-01", "2026-12-31T12:00:00")
    assert validate_config(config) == []
    assert rule_warnings(config) == []


def test_import_template_example_date_is_within_the_bounds():
    past = {"type": "date", "max": date(2000, 1, 1)}
    future = {"type": "date", "min": "2999-01-01"}
    assert _template_example_value("d", past) == "2000-01-01"
    assert _template_example_value("d", future) == "2999-01-01"


# ---------------------------------------------------------------------------
# Rules on and against `reference:` attributes (stored in `<key>_id`)
# ---------------------------------------------------------------------------

_LINKS = "/api/records/test/link_demo"


def _company(client, code):
    res = client.post("/api/records/test/company", json={"code": code, "name": code})
    assert res.status_code == 201, res.text
    return res.json()["id"]


@pytest.fixture
def companies(client, clean_records):
    return _company(client, "LINK-A"), _company(client, "LINK-B")


def _rules_broken(violations):
    return {(v["attribute"], v["rule"]) for v in violations}


def test_filled_reference_satisfies_required_if(client, companies):
    owner, backup = companies
    res = client.post(_LINKS, json={
        "label": "x", "owner_id": owner, "owner_note": "n", "backup_id": backup,
    })
    assert res.status_code == 201, res.text
    assert res.json()["_validation_status"] == "valid"


def test_empty_reference_breaks_required_if(client, companies):
    res = client.post(_LINKS, json={"label": "x"})
    assert _rules_broken(res.json()["validation_rule_violations"]) == {("owner", "required_if")}


def test_rules_pointing_at_a_reference_see_its_value(client, companies):
    owner, backup = companies
    # `owner` filled in: its note is now required.
    res = client.post(_LINKS, json={"owner_id": owner})
    assert _rules_broken(res.json()["validation_rule_violations"]) == {
        ("owner_note", "required_if")
    }
    # `owner` empty: `backup` must be empty too.
    res = client.post(_LINKS, json={"backup_id": backup})
    assert _rules_broken(res.json()["validation_rule_violations"]) == {
        ("backup", "forbidden_if_absent")
    }


def test_compare_between_references(client, companies):
    owner, _ = companies
    # The same record written in another case is still the same record.
    res = client.post(_LINKS, json={
        "owner_id": owner, "owner_note": "n", "backup_id": owner.upper(),
    })
    assert res.json()["validation_rule_violations"] == [
        {"attribute": "backup", "rule": "compare", "message": "must be different from Owner"}
    ]


def test_required_if_equals_on_a_reference():
    owner = "6f1c2a9e-0000-4000-8000-00000000000a"
    cfg = {"attributes": {
        "owner": {"name": "Owner", "reference": "company"},
        "note": {"name": "Note", "required_if": {"field": "owner", "equals": owner.upper()}},
    }}
    assert record_violations(cfg, {"owner_id": uuid.UUID(owner)}) == [
        {"attribute": "note", "rule": "required_if",
         "message": "required because of the selected Owner"}
    ]
    assert record_violations(cfg, {"owner_id": str(uuid.uuid4())}) == []


def test_reference_rules_on_the_stored_record(client, companies):
    """Reading, editing, publishing and reverting all start from database values."""
    owner, backup = companies
    rec = client.post(_LINKS, json={
        "label": "x", "owner_id": owner, "owner_note": "n", "backup_id": backup,
    }).json()
    base = f"{_LINKS}/{rec['id']}"

    # Edit: the draft copy mixes database UUIDs with the request's string.
    res = client.put(base, json={"backup_id": owner})
    assert _rules_broken(res.json()["validation_rule_violations"]) == {("backup", "compare")}

    res = client.put(base, json={"backup_id": owner},
                     params={"confirm_validation_override": "true"})
    draft_id = res.json()["id"]
    shown = client.get(f"{_LINKS}/{draft_id}").json()
    assert _rules_broken(shown["validation_rule_violations"]) == {("backup", "compare")}

    assert client.post(f"{_LINKS}/{draft_id}/publish").status_code == 200
    assert client.get(base).json()["_validation_status"] == "invalid"

    assert client.post(f"{base}/revert/1").status_code == 200
    assert client.get(base).json()["_validation_status"] == "valid"


def test_reference_rules_on_import_upsert_and_inbound(client, companies, inbound_key):
    owner, backup = companies
    csv = f"label,owner_id,owner_note,backup_id\nimp,{owner},n,{backup}\n"
    res = client.post(f"{_LINKS}/import", files={"file": ("l.csv", csv, "text/csv")})
    assert res.json()["rows"][0]["_validation_status"] == "valid"

    res = client.post(
        f"{_LINKS}/import",
        params={"upsert_key": "label"},
        files={"file": ("l.csv", f"label,backup_id\nimp,{owner}\n", "text/csv")},
    )
    assert res.json()["rows"][0]["_validation_status"] == "invalid"

    res = client.post(f"{_LINKS}/import", files={"file": ("l.csv", csv.replace("imp", "in"),
                                                          "text/csv")})
    assert res.status_code == 200
    res = client.post(
        "/api/inbound/test/link_demo",
        json={"erp_id": "ERP-L1", "title": "in"},
        headers={"X-Api-Key": inbound_key},
    )
    assert res.status_code == 200, res.text  # matched on `label`, so an update
    draft = client.get(f"{_LINKS}/{res.json()['id']}").json()
    assert draft["owner_id"] == owner
    assert draft["_validation_status"] == "valid"


@pytest.mark.parametrize("attr, expected", [
    ({"reference": "company", "min": 1}, "min does not apply to reference attributes"),
    ({"reference": "company", "max": 1}, "max does not apply to reference attributes"),
    ({"reference": "company", "char_class": "alnum"},
     "char_class does not apply to reference attributes"),
    ({"reference": "company", "compare": {"op": "gt", "field": "other"}},
     "compare.op 'gt' does not apply to reference attributes (use eq or ne)"),
    ({"reference": "company", "compare": {"op": "eq", "field": "text"}},
     "compare.field 'text' has an incompatible type"),
    ({"type": "string", "compare": {"op": "eq", "field": "other"}},
     "compare.field 'other' has an incompatible type"),
])
def test_rules_a_reference_cannot_follow_are_warned_about(attr, expected):
    config = {"schemas": {"test": {"objects": {
        "company": {"attributes": {}},
        "widget": {"attributes": {
            "subject": attr,
            "other": {"reference": "company"},
            "text": {"type": "string"},
        }},
    }}}}
    assert validate_config(config) == []
    warnings = rule_warnings(config)
    assert len(warnings) == 1 and expected in warnings[0], warnings


# ---------------------------------------------------------------------------
# `required_if.equals` is read as the type of the column it is compared with
# ---------------------------------------------------------------------------

def _equals_rule(field_type, expected):
    return {"attributes": {
        "f": {"name": "F", "type": field_type},
        "n": {"name": "N", "required_if": {"field": "f", "equals": expected}},
    }}


@pytest.mark.parametrize("field_type, expected, stored", [
    ("date", "2026-06-01", datetime(2026, 6, 1)),
    ("date", "2026-06-01", datetime(2026, 6, 1, 15, 30)),  # no time set: the whole day
    ("date", date(2026, 6, 1), datetime(2026, 6, 1)),  # config not run through load_config
    ("date", "2026-06-01T15:30:00", datetime(2026, 6, 1, 15, 30)),
    ("date", "2026-06-01T15:30:00", datetime(2026, 6, 1, 15, 30, tzinfo=timezone.utc)),
    ("numeric", 0.7, Decimal("0.70")),
    ("numeric", "5", Decimal("5")),
    ("integer", "5", 5),
    ("boolean", "true", True),
    ("boolean", False, False),
    ("string", 1, "1"),
    ("string", "1", 1),  # a JSON number sent to a string attribute
])
def test_required_if_equals_matches_the_column_type(field_type, expected, stored):
    cfg = _equals_rule(field_type, expected)
    assert rule_warnings({"schemas": {"s": {"objects": {"o": cfg}}}}) == []
    assert [v["attribute"] for v in record_violations(cfg, {"f": stored})] == ["n"]


@pytest.mark.parametrize("field_type, expected, stored", [
    ("date", "2026-06-01", datetime(2026, 6, 2)),
    ("date", "2026-06-01T15:30:00", datetime(2026, 6, 1, 15, 31)),
    ("date", "2026-06-01", None),
    ("numeric", 0.7, Decimal("0.71")),
    ("boolean", "false", True),
])
def test_required_if_equals_another_value(field_type, expected, stored):
    assert record_violations(_equals_rule(field_type, expected), {"f": stored}) == []


@pytest.mark.parametrize("field_type, expected", [
    ("date", "June"), ("integer", "five"), ("boolean", "maybe"), ("string", True),
])
def test_required_if_equals_that_can_never_match_is_warned_about(field_type, expected):
    cfg = _equals_rule(field_type, expected)
    warnings = rule_warnings({"schemas": {"s": {"objects": {"o": cfg}}}})
    assert len(warnings) == 1 and "can never match" in warnings[0], warnings
    assert record_violations(cfg, {"f": None}) == []


def test_required_if_equals_date_through_the_api(client, clean_records):
    """The value the API coerces and the one read back from the database both match."""
    cfg = {"attributes": {
        "start_date": {"type": "date"},
        "n": {"required_if": {"field": "start_date", "equals": "2026-06-01"}},
    }}
    rec = _create(client, start_date="2026-06-01").json()
    stored = client.get(f"/api/records/test/validation_demo/{rec['id']}").json()["start_date"]
    for value in (datetime.fromisoformat("2026-06-01"), datetime.fromisoformat(stored)):
        assert [v["attribute"] for v in record_violations(cfg, {"start_date": value})] == ["n"]


# ---------------------------------------------------------------------------
# Number bounds
# ---------------------------------------------------------------------------

def _number_rules(**bounds):
    return {"attributes": {"n": {"name": "N", "type": "numeric", **bounds}}}


def test_quoted_number_bounds_work():
    cfg = _number_rules(min="0", max="10")
    assert [v["message"] for v in record_violations(cfg, {"n": Decimal("-1")})] == [
        "must be at least 0"
    ]
    assert [v["message"] for v in record_violations(cfg, {"n": 11})] == ["must be at most 10"]
    assert record_violations(cfg, {"n": Decimal("5")}) == []


@pytest.mark.parametrize("bound", [0.1, 0.7, "0.7"])
def test_a_fractional_bound_accepts_the_bound_itself(bound):
    """Decimal("0.7") is larger than the float 0.7, so they must not be compared as such."""
    exact = Decimal(str(bound))
    assert record_violations(_number_rules(min=bound, max=bound), {"n": exact}) == []


def test_not_a_number_breaks_a_bound_instead_of_raising():
    assert [v["rule"] for v in record_violations(_number_rules(min=0), {"n": Decimal("NaN")})] == [
        "min"
    ]


@pytest.mark.parametrize("attr, expected", [
    ({"type": "numeric", "min": "none"}, "min 'none' is not a number"),
    ({"type": "integer", "max": True}, "max 'True' is not a number"),
    ({"type": "string", "min": 3}, "min '3' cannot be compared with text"),
])
def test_an_unusable_bound_is_warned_about(attr, expected):
    cfg = {"schemas": {"s": {"objects": {"o": {"attributes": {"n": attr}}}}}}
    warnings = rule_warnings(cfg)
    assert len(warnings) == 1 and expected in warnings[0], warnings


@pytest.mark.parametrize("attr, expected", [
    ({"type": "integer", "min": "3"}, 3),
    ({"type": "integer", "min": 0.5}, 1),
    ({"type": "integer", "max": "-2.5"}, -3),
    ({"type": "numeric", "min": "0.5"}, 0.5),
    ({"type": "integer", "min": "none"}, 1),
])
def test_import_template_example_number_is_within_the_bounds(attr, expected):
    assert _template_example_value("n", attr) == expected


# ---------------------------------------------------------------------------
# A rule that cannot work is ignored; it never breaks a save or the config load
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("broken", [
    {"compare": {"field": "b", "op": "bogus"}},
    {"compare": {"field": "b"}},
    {"compare": "b"},
    {"compare": {"field": ["b"], "op": "gt"}},
    {"required_if": {"equals": "x"}},
    {"required_if": "b"},
    {"required_if": {"field": "missing"}},
    {"forbidden_if_absent": "missing"},
    {"forbidden_if_absent": ["b"]},
    {"char_class": "digits"},
    {"char_class": ["alpha"]},
])
def test_a_broken_rule_is_ignored_and_the_others_still_apply(broken):
    cfg = {"attributes": {"a": {"name": "A", **broken}, "b": {"name": "B", "char_class": "alpha"}}}
    assert len(rule_warnings({"schemas": {"s": {"objects": {"o": cfg}}}})) == 1
    violations = record_violations(cfg, {"a": "1-2", "b": "3"})
    assert [(v["attribute"], v["rule"]) for v in violations] == [("b", "char_class")]


def test_reload_returns_rule_warnings(monkeypatch, tmp_path):
    """The reload endpoint is called directly so the app under test keeps its config."""
    path = tmp_path / "config.yaml"
    path.write_text("""
minimdm:
  schemas:
    s:
      objects:
        o:
          attributes:
            n: {type: integer, min: none}
""")
    synced = []
    monkeypatch.setattr(schemas_api.settings, "config_file", str(path))
    monkeypatch.setattr(schemas_api.duplicates_svc, "start_auto_rescan", lambda *a, **k: None)
    request = SimpleNamespace(
        state=SimpleNamespace(current_user={"is_admin": True}),
        app=SimpleNamespace(state=SimpleNamespace(
            table_manager=SimpleNamespace(engine=None, sync_schema=synced.append),
        )),
    )
    result = schemas_api.reload_config(request)
    assert result["status"] == "ok"
    assert result["warnings"] == ["[s.o.n] min 'none' is not a number; the rule is ignored"]
    assert len(synced) == 1
