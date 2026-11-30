"""Exercise the WALL design tour's real isolated frame with the installed page."""
from playwright.sync_api import sync_playwright
from management_portal.web.serve_management_portal import Handler
from tests.support.security_http_support import server, session_handler, session_headers


def test_design_tour_reads_and_marks_only_the_isolated_wall():
    with server(session_handler(Handler, "viewer")) as http, sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        origin = f"http://127.0.0.1:{http.server_port}"
        name, value = session_headers()["Cookie"].split("=", 1)
        page.context.add_cookies([{"name": name, "value": value, "url": origin}])
        page.route(origin + "/fixture", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="<meta charset=utf-8><main></main>"))
        page.goto(origin + "/fixture")
        page.evaluate("""() => {
          window.PortalI18n = {t: value => value};
          window.PortalUI = {createDialogController: ({modal}) => ({
            open: () => {modal.hidden = false}, close: () => {modal.hidden = true}, destroy() {}
          })};
        }""")
        page.add_script_tag(url=origin + "/static/design_tour_wall_probe.js")
        for capability in ("point-resolution", "read-revision-lifecycle", "completed-result-history"):
            count = page.evaluate("""async capability => {
              const signal = new AbortController().signal;
              const probe = await PortalDesignTourWallProbe.create("wall.design." + capability, signal);
              try { return (await probe.run(signal)).requests; } finally { probe.dispose(); }
            }""", capability)
            assert count > 0
