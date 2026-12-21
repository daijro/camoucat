"""The native New Tab commands can keep the selected tab's container (#1232)."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary

# The + button and the keyboard shortcut dispatch different commands.
COMMANDS = ("cmd_newNavigatorTab", "cmd_newNavigatorTabNoEvent")
BROWSER_WINDOW = """
const win = Array.from(Services.wm.getEnumerator("navigator:browser"))
  .find(w => w.gBrowser.selectedTab.userContextId > 0);
"""
OPEN_TAB = BROWSER_WINDOW + "win.document.getElementById(arguments[0]).doCommand();"
# Explicit URLs, ordinary links, clipboard loads and explicit containers
# keep Firefox's choice even while a container tab is selected.
OTHER_LOADS = (
    'win.BrowserCommands.openTab({url: win.BROWSER_NEW_TAB_URL});',
    'win.BrowserCommands.openTab({url: "about:robots"});',
    'win.openTrustedLinkIn(win.BROWSER_NEW_TAB_URL, "tab");',
    'win.openTrustedLinkIn(win.BROWSER_NEW_TAB_URL, "tab", '
    '{allowThirdPartyFixup: true, resolveOnNewTabCreated() {}});',
    'win.openTrustedLinkIn(win.BROWSER_NEW_TAB_URL, "tab", '
    '{userContextId: 0, resolveOnNewTabCreated() {}});',
)


def check_commands(chrome, expected):
    for command in COMMANDS:
        with expected.expect_page(timeout=10000) as opened:
            chrome.call("WebDriver:ExecuteScript", {"script": OPEN_TAB, "args": [command]})
        opened.value.close()


def main():
    from playwright.sync_api import sync_playwright

    port = free_port()
    with TemporaryDirectory() as profile, sync_playwright() as pw:
        # Marionette starts before Playwright applies firefox_user_prefs.
        Path(profile, "user.js").write_text(f'user_pref("marionette.port", {port});\n', encoding="utf-8")
        with pw.firefox.launch_persistent_context(
            profile, executable_path=str(resolve_binary()), headless=True,
            args=marionette_args(), env=marionette_env(),
        ) as root:
            context = root.browser.new_context(no_viewport=True)
            context.new_page()
            with closing(Marionette(port)) as chrome:
                check_commands(chrome, root)
                chrome.js('Services.prefs.setBoolPref("camoucat.tabs.inheritContext", true);')
                check_commands(chrome, context)
                for load in OTHER_LOADS:
                    with root.expect_page(timeout=10000) as opened:
                        chrome.js(BROWSER_WINDOW + load)
                    opened.value.close()
                chrome.js('Services.prefs.clearUserPref("camoucat.tabs.inheritContext");')
                check_commands(chrome, root)
    print("PASS: native new tabs inherit the selected context only when enabled")


if __name__ == "__main__":
    main()
