"""The record page's notice naming the columns and rules that make a record Invalid."""
import os

import pytest
from playwright.sync_api import expect
from sqlalchemy import text

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL not set – skipping browser tests",
)

_BANNER = "#validation-banner"
_ROWS = "#validation-banner tbody tr"


def _rule_item(api_client, **attrs):
    res = api_client.post(
        "/api/records/browser/rule_item",
        json=attrs,
        params={"confirm_validation_override": "true"},
    )
    res.raise_for_status()
    return res.json()["id"]


def test_each_broken_rule_is_listed_with_its_column(logged_in_page, api_client):
    page = logged_in_page
    rid = _rule_item(
        api_client, code="A-1", credit_limit=250000, country="SE",
        start_date="2026-03-01", end_date="2026-01-01",
    )
    page.goto(f"/browser/rule_item/{rid}")

    expect(page.locator(_BANNER)).to_contain_text("this record breaks 4 validation rules")
    # One row per rule, in the same order as the columns on the page.
    expect(page.locator(f"{_ROWS} td.val-column")).to_have_text(
        ["Code", "Credit limit", "End date", "VAT number"]
    )
    for column, problem in (
        ("Code", "must contain only letters and digits"),
        ("Credit limit", "must be at most 100000"),
        ("End date", "must be after Start date (2026-03-01)"),
        ("VAT number", "required because Country is SE"),
    ):
        row = page.locator(_ROWS).filter(has=page.locator("td.val-column", has_text=column))
        expect(row).to_contain_text(problem)


def test_valid_record_has_no_notice(logged_in_page, api_client):
    page = logged_in_page
    rid = _rule_item(api_client, code="A1")
    page.goto(f"/browser/rule_item/{rid}")
    expect(page.locator("#detail-container .mdm-attrs")).to_be_visible()
    expect(page.locator(_BANNER)).to_be_hidden()


def test_invalid_record_that_passes_current_rules(logged_in_page, api_client, _db_engine):
    page = logged_in_page
    rid = _rule_item(api_client, code="A1")
    with _db_engine.begin() as conn:
        conn.execute(
            text(
                'UPDATE "browser"."rule_item" SET _validation_status = \'invalid\''
                " WHERE _id = :id"
            ),
            {"id": rid},
        )
    page.goto(f"/browser/rule_item/{rid}")
    expect(page.locator(_BANNER)).to_contain_text("but it passes the current rules")
    expect(page.locator(_BANNER)).to_contain_text("cleared the next time the record is saved")
    expect(page.locator(_ROWS)).to_have_count(0)
