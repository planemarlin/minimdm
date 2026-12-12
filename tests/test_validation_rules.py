"""Config-based validation rules (v0.8.0) — see docs/reference.md's "Validation
Rules" section for the full contract, and docs/known_issues.md's Open
Issues section for what's intentionally deferred (allowed-value lists,
reference_state) and why.

The `validation_demo` object lives in tests/conftest.py's SAMPLE_CONFIG (not
here) so it's synced once by the session-scoped `client` fixture like every
other test object, and cleaned up per-test by the shared `clean_records`
fixture.
"""

import os
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text

from app.core.schema_loader import validate_config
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


def test_validate_config_rejects_dangling_rule_references():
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
    errors = validate_config(bad_config)
    assert any("required_if.field" in e for e in errors)
    assert any("forbidden_if_absent" in e for e in errors)
    assert any("compare.op" in e for e in errors)


def test_validate_config_rejects_invalid_char_class():
    bad_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "string", "char_class": "numeric"},
        }}}}}
    }
    errors = validate_config(bad_config)
    assert any("char_class" in e for e in errors)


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


def test_validate_config_rejects_compare_across_incompatible_types():
    bad_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "date", "compare": {"op": "gt", "field": "b"}},
            "b": {"name": "B", "type": "integer"},
        }}}}}
    }
    errors = validate_config(bad_config)
    assert any("compare.field" in e and "incompatible type" in e for e in errors)


def test_validate_config_allows_compare_between_integer_and_numeric():
    ok_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "numeric", "compare": {"op": "gte", "field": "b"}},
            "b": {"name": "B", "type": "integer"},
        }}}}}
    }
    assert validate_config(ok_config) == []


def test_validate_config_rejects_char_class_on_non_text_attribute():
    bad_config = {
        "schemas": {"test": {"objects": {"widget": {"attributes": {
            "a": {"name": "A", "type": "integer", "char_class": "alnum"},
        }}}}}
    }
    errors = validate_config(bad_config)
    assert any("char_class only applies to" in e for e in errors)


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
    attributes = {"a": {"min": 0}, "b": {"required_if": {"field": "a"}}, "c": {"max": 0}}
    assert list(_messages(attributes, {"a": -1, "c": 1})) == ["a", "b", "c"]


def test_messages_fall_back_to_the_key_without_a_name():
    attributes = {"state": {"required_if": {"field": "country", "equals": True}}, "country": {}}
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
