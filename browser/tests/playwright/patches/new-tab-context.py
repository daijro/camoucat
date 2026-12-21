"""New tabs without a container can inherit the selected tab's container (#1232)."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary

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
            context.new_page()
            with closing(Marionette(port)) as chrome:
                check_new_tabs(chrome, root)
                chrome.js('Services.prefs.setBoolPref("camoucat.tabs.inheritContext", true);')
                check_new_tabs(chrome, context)
                check_explicit_container_and_opener(chrome, root)
                check_deferred_tabs(chrome)
                chrome.js('Services.prefs.clearUserPref("camoucat.tabs.inheritContext");')
                check_new_tabs(chrome, root)
    print("PASS: native new tabs inherit the selected context only when enabled")


if __name__ == "__main__":
    main()
