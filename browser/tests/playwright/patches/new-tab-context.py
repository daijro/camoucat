"""New tabs and windows without a container can inherit the selected tab's container (#1232)."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers import Marionette, PushSite, free_port, marionette_args, marionette_env, resolve_binary

BROWSER_WINDOW = """
const win = Array.from(Services.wm.getEnumerator("navigator:browser"))
  .find(w => w.gBrowser.tabs.some(tab => tab.userContextId > 0));
// Closing the previous page can leave a default-container tab selected.
win.gBrowser.selectedTab = win.gBrowser.tabs.find(tab => tab.userContextId > 0);
const strip = win.gBrowser.tabContainer.arrowScrollbox.scrollbox;
"""
# Exercise the toolbar and keyboard commands, tab strip gestures and direct calls.
NEW_TABS = (
    'win.document.getElementById("cmd_newNavigatorTab").doCommand();',
    'win.document.getElementById("cmd_newNavigatorTabNoEvent").doCommand();',
    'strip.dispatchEvent(new win.MouseEvent("dblclick", '
    '{bubbles: true, composed: true, button: 0, detail: 2}));',
    'strip.dispatchEvent(new win.MouseEvent("click", {bubbles: true, composed: true, '
    'button: 1, clientX: win.RTL_UI ? 0 : win.innerWidth, clientY: win.innerHeight}));',
    'win.BrowserCommands.openTab({url: win.BROWSER_NEW_TAB_URL});',
    'win.BrowserCommands.openTab({url: "about:robots"});',
    'win.openTrustedLinkIn(win.BROWSER_NEW_TAB_URL, "tab");',
    'win.openTrustedLinkIn(win.BROWSER_NEW_TAB_URL, "tab", '
    '{allowThirdPartyFixup: true, resolveOnNewTabCreated() {}});',
    'win.gBrowser.addTrustedTab("about:blank");',
)


def check_new_tabs(chrome, expected):
    for action in NEW_TABS:
        try:
            with expected.expect_page(timeout=10000) as opened:
                chrome.js(BROWSER_WINDOW + action)
            opened.value.close()
        except Exception as exc:
            exc.add_note(f"New tab action: {action}")
            raise


def check_deferred_tabs(chrome):
    # A lazy tab has no Playwright page until Firefox creates its browser.
    selected, lazy, placeholder = chrome.js(BROWSER_WINDOW + """
        const browser = win.gBrowser;
        const tab = browser.addTrustedTab("about:robots", {createLazyBrowser: true});
        const restore = browser.addTrustedTab("about:blank", {skipLoad: true});
        const ids = [browser.selectedTab.userContextId, tab.userContextId, restore.userContextId];
        browser.removeTab(restore, {animate: false});
        browser.removeTab(tab, {animate: false});
        return ids;
    """)
    assert lazy == selected, f"Lazy tab opened in {lazy}, expected {selected}"
    assert placeholder == 0, f"Restore placeholder inherited container {placeholder}"


def check_explicit_container_and_opener(chrome, root):
    # Keep a default-container tab in the background as the opener. Its
    # container takes precedence over the selected tab's non-default one.
    with root.expect_page(timeout=10000) as opener:
        chrome.js(BROWSER_WINDOW + """
            win.gBrowser.addTrustedTab("about:blank", {userContextId: 0, inBackground: true});
        """)
    with root.expect_page(timeout=10000) as child:
        chrome.js(BROWSER_WINDOW + """
            const source = win.gBrowser.tabs.find(t => t.userContextId == 0);
            win.gBrowser.addTrustedTab("about:blank", {openerBrowser: source.linkedBrowser});
        """)
    child.value.close()
    opener.value.close()


def check_windows(chrome, expected):
    for action in (
        'win.document.getElementById("cmd_newNavigator").doCommand();',
        'win.openTrustedLinkIn("about:robots", "window");',
    ):
        with expected.expect_page(timeout=10000) as opened:
            chrome.js(BROWSER_WINDOW + action)
        opened.value.close()


def check_window_link(chrome, page):
    # Exercise the browser menu: a trusted link alone has no content principal.
    with PushSite() as site:
        try:
            page.goto(site.url)
            page.evaluate("""() => {
                document.cookie = "account=source";
                document.body.innerHTML = '<a href="/child">Open</a>';
            }""")
            chrome.js(BROWSER_WINDOW + """
                const menu = win.document.getElementById("contentAreaContextMenu");
                // Juggler can dismiss the popup before popupshown in headless mode.
                menu.addEventListener("popupshowing", () => {
                    win.document.getElementById("context-openlink").doCommand();
                }, {once: true});
            """)
            with page.context.expect_page(timeout=10000) as opened:
                page.locator("a").click(button="right")
            child = opened.value
            child.wait_for_url(site.url + "child", timeout=10000)
            assert child.evaluate("document.cookie") == "account=source"
            child.close()
            with page.expect_popup(timeout=10000) as popup:
                page.evaluate("() => { window.open('/popup', '_blank', 'width=420,height=320'); }")
            popup.value.wait_for_url(site.url + "popup", timeout=10000)
            assert popup.value.context == page.context
            popup.value.close()
        finally:
            site.shutdown()


def check_window_overrides(chrome, root):
    with root.expect_page(timeout=10000) as explicit:
        chrome.js(BROWSER_WINDOW + """
            win.openTrustedLinkIn("about:robots", "window", {userContextId: 0});
        """)
    explicit.value.close()
    with root.expect_page(timeout=10000) as private:
        chrome.js(BROWSER_WINDOW + "win.OpenBrowserWindow({private: true});")
    private.value.wait_for_url("about:privatebrowsing", timeout=10000)
    private.value.close()


def main():
    from playwright.sync_api import sync_playwright

    port = free_port()
    with TemporaryDirectory() as profile, sync_playwright() as pw:
        # Marionette starts before Playwright applies firefox_user_prefs.
        # Let Firefox handle clicks on the tab strip instead of the window manager.
        Path(profile, "user.js").write_text(
            f'user_pref("marionette.port", {port});\n'
            'user_pref("browser.tabs.inTitlebar", 0);\n'
            'user_pref("widget.gtk.titlebar-action-middle-click-enabled", false);\n',
            encoding="utf-8",
        )
        with pw.firefox.launch_persistent_context(
            profile, executable_path=str(resolve_binary()), headless=True,
            args=marionette_args(), env=marionette_env(),
        ) as root:
            context = root.browser.new_context(no_viewport=True)
            page = context.new_page()
            with closing(Marionette(port)) as chrome:
                check_windows(chrome, root)
                check_new_tabs(chrome, root)
                chrome.js('Services.prefs.setBoolPref("camoucat.inheritContext", true);')
                check_windows(chrome, context)
                check_window_link(chrome, page)
                check_window_overrides(chrome, root)
                check_new_tabs(chrome, context)
                check_explicit_container_and_opener(chrome, root)
                check_deferred_tabs(chrome)
                chrome.js('Services.prefs.clearUserPref("camoucat.inheritContext");')
                check_windows(chrome, root)
                check_new_tabs(chrome, root)
    print("PASS: new tabs and windows inherit the selected context only when enabled")


if __name__ == "__main__":
    main()
