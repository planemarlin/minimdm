import os
import re

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL not set – skipping browser tests",
)


def test_history_page_shows_insert_version(logged_in_page, api_client):
    """A newly created record has a single Version 1 INSERT entry in its history."""
    r = api_client.post(
        "/api/records/browser/company",
        json={"code": "HIST-1", "name": "History Co"},
    )
    r.raise_for_status()
    record_id = r.json()["id"]

    logged_in_page.goto(f"/browser/company/{record_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")
    history_text = logged_in_page.locator("#history-container").inner_text()
    assert "v1" in history_text
    assert "INSERT" in history_text


def test_history_shows_reason_from_edit(logged_in_page, api_client):
    """A reason supplied during an edit appears in the history entry."""
    r = api_client.post(
        "/api/records/browser/company",
        json={"code": "REASON-HIST", "name": "Before"},
    )
    r.raise_for_status()
    record_id = r.json()["id"]
    # Edit via API with a reason — creates a draft alongside the active record.
    api_client.put(
        f"/api/records/browser/company/{record_id}",
        json={"name": "After", "_reason": "Correcting the name"},
    )

    # The draft has a different ID; view history on the original active record.
    logged_in_page.goto(f"/browser/company/{record_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")
    # The INSERT entry for the active record should show the initial creation.
    # The draft has its own history (INSERT with the reason).
    # Fetch the draft ID from the API so we can check its history.
    drafts = api_client.get(
        "/api/records/browser/company",
        params={"state": "draft"},
    )
    drafts.raise_for_status()
    draft_records = drafts.json().get("records", [])
    assert draft_records, "Expected a draft record to exist"
    draft_id = draft_records[0]["_id"]

    logged_in_page.goto(f"/browser/company/{draft_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")
    assert "Correcting the name" in logged_in_page.locator("#history-container").inner_text()


def test_revert_to_version_restores_values(logged_in_page, api_client):
    """Reverting to an earlier version restores the original attribute values."""
    r = api_client.post(
        "/api/records/browser/company",
        json={"code": "REVERT-ME", "name": "Original Name"},
    )
    r.raise_for_status()
    record_id = r.json()["id"]
    # Edit via API to produce version 2 on the active record (direct update since state is draft).
    # Actually, editing an active record creates a separate draft. Use the draft flow
    # then publish to get the edit applied to the active record, creating a v2.
    edit_r = api_client.put(
        f"/api/records/browser/company/{record_id}",
        json={"name": "Edited Name"},
    )
    edit_r.raise_for_status()
    draft_id = edit_r.json().get("id") or edit_r.json().get("_id")
    # Publish the draft so the active record has version 2.
    api_client.post(f"/api/records/browser/company/{draft_id}/publish")

    # Now on the active record at version 2 ("Edited Name"). Revert to version 1.
    logged_in_page.goto(f"/browser/company/{record_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")

    # revertToVersion uses window.prompt() for the reason — accept it via dialog handler.
    logged_in_page.on("dialog", lambda d: d.accept("restoring original"))
    # Click the Revert button for the earliest version (last in the list, desc order).
    revert_buttons = logged_in_page.locator("button:has-text('Revert')")
    revert_buttons.last.click()
    # After revert, navigates back to the detail page.
    logged_in_page.wait_for_url(re.compile(rf"/{record_id}$"))
    logged_in_page.wait_for_selector("#detail-container .mdm-attrs")
    assert "Original Name" in logged_in_page.locator("#detail-container").inner_text()


def _draft_with_two_versions(api_client, code):
    """A draft whose name was edited once: v1 INSERT (name 'Before'), v2 UPDATE (name 'After')."""
    r = api_client.post("/api/records/browser/company", json={"code": code, "name": "Before"})
    r.raise_for_status()
    active_id = r.json()["id"]
    d = api_client.put(f"/api/records/browser/company/{active_id}", json={"name": "Edited"})
    d.raise_for_status()
    draft_id = d.json().get("id") or d.json().get("_id")
    u = api_client.put(
        f"/api/records/browser/company/{draft_id}",
        json={"name": "After", "_reason": "Second thoughts"},
    )
    u.raise_for_status()
    return draft_id


def test_history_highlights_values_that_changed(logged_in_page, api_client):
    """Only the cells that differ from the version before are highlighted; v1 has none."""
    draft_id = _draft_with_two_versions(api_client, "HL-1")

    logged_in_page.goto(f"/browser/company/{draft_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")

    rows = logged_in_page.locator("#history-container tr:not(.hist-reason)")
    rows = rows.filter(has_text="UPDATE")
    changed = rows.first.locator("td.hist-changed")
    assert changed.count() == 1
    assert changed.first.inner_text() == "After"
    # The code did not change, and the first version highlights nothing.
    assert "HL-1" not in changed.first.inner_text()
    v1 = logged_in_page.locator("#history-container tr").filter(has_text="INSERT")
    assert v1.locator("td.hist-changed").count() == 0


def test_history_marks_current_version_and_hides_its_revert(logged_in_page, api_client):
    """The newest version is labelled Current and offers no Revert; older ones do."""
    draft_id = _draft_with_two_versions(api_client, "HL-2")

    logged_in_page.goto(f"/browser/company/{draft_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")

    assert logged_in_page.locator("#history-container .hist-current").count() == 1
    newest = logged_in_page.locator("#history-container tr").filter(has_text="UPDATE").first
    assert "current" in newest.inner_text().lower()
    assert newest.locator("button:has-text('Revert')").count() == 0
    oldest = logged_in_page.locator("#history-container tr").filter(has_text="INSERT").first
    assert oldest.locator("button:has-text('Revert')").count() == 1


def test_history_shows_reason_under_its_version_and_counts_versions(logged_in_page, api_client):
    """The reason is its own line under the version row, and the header counts versions."""
    draft_id = _draft_with_two_versions(api_client, "HL-3")

    logged_in_page.goto(f"/browser/company/{draft_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")

    reason_row = logged_in_page.locator("#history-container tr.hist-reason")
    assert reason_row.count() == 1
    assert "Second thoughts" in reason_row.inner_text()
    # It sits directly under the UPDATE row, not under the INSERT row.
    previous = reason_row.locator("xpath=preceding-sibling::tr[1]")
    assert "UPDATE" in previous.inner_text()
    assert "2 versions" in logged_in_page.locator("#history-page-sub").inner_text()


def test_history_offers_no_revert_on_a_delete(logged_in_page, api_client):
    """A deleted record's DELETE entry is the current version and has no Revert."""
    r = api_client.post("/api/records/browser/company", json={"code": "HL-4", "name": "Gone"})
    r.raise_for_status()
    record_id = r.json()["id"]
    api_client.delete(f"/api/records/browser/company/{record_id}").raise_for_status()

    logged_in_page.goto(f"/browser/company/{record_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")

    delete_row = logged_in_page.locator("#history-container tr").filter(has_text="DELETE").first
    assert delete_row.locator("button:has-text('Revert')").count() == 0
    # The version before the delete can still be restored.
    assert logged_in_page.locator("#history-container button:has-text('Revert')").count() == 1


def test_cancelling_the_revert_prompt_does_not_revert(logged_in_page, api_client):
    """Cancel on the reason prompt stops the revert: the record keeps its current values."""
    r = api_client.post(
        "/api/records/browser/company", json={"code": "CANCEL-REV", "name": "Original"}
    )
    r.raise_for_status()
    record_id = r.json()["id"]
    edit = api_client.put(f"/api/records/browser/company/{record_id}", json={"name": "Edited"})
    edit.raise_for_status()
    draft_id = edit.json().get("id") or edit.json().get("_id")
    api_client.post(f"/api/records/browser/company/{draft_id}/publish").raise_for_status()

    logged_in_page.goto(f"/browser/company/{record_id}/history")
    logged_in_page.wait_for_selector("#history-container .hist-table")

    dialogs = []
    logged_in_page.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
    logged_in_page.locator("button:has-text('Revert')").last.click()
    logged_in_page.wait_for_timeout(500)

    assert dialogs == ["prompt"]
    assert logged_in_page.url.endswith("/history")
    record = api_client.get(f"/api/records/browser/company/{record_id}").json()
    assert record["name"] == "Edited"
    history = api_client.get(f"/api/records/browser/company/{record_id}/history").json()
    assert "REVERT" not in {h["_action"] for h in history}
