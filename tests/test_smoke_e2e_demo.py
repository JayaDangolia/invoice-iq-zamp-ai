import time
from playwright.sync_api import sync_playwright


def assert_no_streamlit_error(page, context_label: str):
    errors = page.locator('[data-testid="stException"]').count()
    if errors > 0:
        err_text = page.locator('[data-testid="stException"]').first.text_content()
        page.screenshot(path="tests/screenshots/smoke_error.png", full_page=True)
        raise AssertionError(f"Streamlit exception on {context_label}: {err_text}")


def run_smoke_test():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        print("1. Loading Dashboard at http://localhost:8501 ...")
        page.goto("http://localhost:8501", wait_until="networkidle", timeout=30000)
        page.wait_for_selector(".dashboard-header-container", timeout=15000)
        time.sleep(1.0)
        assert_no_streamlit_error(page, "Initial Dashboard")
        page.screenshot(path="tests/screenshots/smoke_01_dashboard.png", full_page=True)

        # 2. Click Buyer View 'Review' button on Dashboard
        print("2. Testing Buyer View 'Review' button -> Review Queue...")
        review_btns = page.locator("div[class*='st-key-btn_act_'] button", has_text="Review")
        assert review_btns.count() > 0, "Expected at least one Review button on Dashboard"
        review_btns.first.click()
        page.wait_for_selector(".app-header-bar", timeout=15000)
        time.sleep(1.0)
        assert_no_streamlit_error(page, "Dashboard Review Click -> Review Queue")
        body_text = page.locator('[data-testid="stAppViewContainer"]').text_content()
        assert "Active Review Workspace" in body_text or "Review Queue" in body_text, "Failed to open Review Queue workspace"
        page.screenshot(path="tests/screenshots/smoke_02_review_queue.png", full_page=True)
        print("   PASS: Review button navigated to Review Queue with zero widget errors.")

        # 3. Click Back to Overview
        print("3. Clicking '← Back to Overview'...")
        back_ov = page.locator("button", has_text="Back to Overview").first
        back_ov.click()
        page.wait_for_selector(".dashboard-header-container", timeout=15000)
        time.sleep(1.0)
        assert_no_streamlit_error(page, "Back to Overview from Review Queue")
        print("   PASS: Back to Overview works cleanly.")

        # 4. Click Buyer View 'View' button -> History
        print("4. Testing Buyer View 'View' button -> Invoices & History...")
        view_btns = page.locator("div[class*='st-key-btn_act_'] button", has_text="View")
        assert view_btns.count() > 0, "Expected at least one View button on Dashboard"
        view_btns.first.click()
        page.wait_for_selector(".app-header-bar", timeout=15000)
        time.sleep(1.0)
        assert_no_streamlit_error(page, "Dashboard View Click -> Invoices & History")
        body_text = page.locator('[data-testid="stAppViewContainer"]').text_content()
        assert "Invoices & History" in body_text and "11-Stage Pipeline Execution Performance" in body_text
        print("   PASS: View button opened expanded run in Invoices & History.")

        # 5. Back to Overview, toggle Seller View, click Open Collaboration Hub ->
        print("5. Returning to Overview and testing Seller View portal & Collaboration Hub button...")
        page.locator("button", has_text="Back to Overview").first.click()
        page.wait_for_selector(".dashboard-header-container", timeout=15000)
        time.sleep(1.0)
        page.locator("div[class*='st-key-btn_view_seller'] button").click()
        time.sleep(1.5)
        assert_no_streamlit_error(page, "Seller View Toggle")
        assert "Vendor Settlement" in page.locator(".headline-main").text_content()
        page.screenshot(path="tests/screenshots/smoke_03_seller_view.png", full_page=True)

        page.locator("div[class*='st-key-btn_nav_collab_hub'] button").click()
        page.wait_for_selector(".app-header-bar", timeout=15000)
        time.sleep(1.0)
        assert_no_streamlit_error(page, "Open Collaboration Hub ->")
        assert "Seller Responses" in page.locator('[data-testid="stAppViewContainer"]').text_content()
        print("   PASS: Seller View & Collaboration Hub navigation work without errors.")

        # 6. Return to Overview via Sidebar Logo, switch back to Buyer View, and walk all Sidebar pages
        print("6. Testing Logo Home & All Sidebar Navigation Pages...")
        page.locator("div[class*='st-key-btn_logo_home'] button").click()
        page.wait_for_selector(".dashboard-header-container", timeout=15000)
        time.sleep(1.0)
        assert_no_streamlit_error(page, "Logo Home Click")

        # Return toggle to Buyer View
        page.locator("div[class*='st-key-btn_view_buyer'] button").click()
        time.sleep(1.2)

        sidebar_items = [
            "Process Invoice",
            "Review Queue",
            "Invoices & History",
            "Vendor Network",
            "PO Management",
            "Policies & Master Data",
            "Seller Responses",
            "Disputes & Resolutions",
            "Overview",
        ]
        for item in sidebar_items:
            radio_label = page.locator('[data-testid="stSidebar"] [role="radiogroup"] label', has_text=item).first
            radio_label.click()
            time.sleep(1.2)
            assert_no_streamlit_error(page, f"Sidebar -> {item}")
            print(f"   PASS: Sidebar -> {item}")

        # 7. Test KPI Card Drilldown ("Auto-Approved" -> History filtered APPROVED)
        print("7. Testing KPI Card Drilldown (Auto-Approved -> Invoices & History)...")
        page.locator("div[class*='st-key-kpi_card_ov_approved'] button").click()
        page.wait_for_selector(".app-header-bar", timeout=15000)
        time.sleep(1.0)
        assert_no_streamlit_error(page, "KPI Auto-Approved -> History")
        hist_text = page.locator('[data-testid="stAppViewContainer"]').text_content()
        assert "Invoices & History" in hist_text
        print("   PASS: KPI Drilldown works with zero exceptions.")

        browser.close()
        print("\nALL END-TO-END SMOKE CHECKS PASSED WITH ZERO EXCEPTIONS!")


if __name__ == "__main__":
    run_smoke_test()
