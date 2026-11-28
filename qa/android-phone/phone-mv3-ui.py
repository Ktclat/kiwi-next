"""Drive Kiwi only through observed Android UI nodes; stop where evidence is missing."""
import csv
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET

ADB = [os.environ["ANDROID_HOME"] + "/platform-tools/adb", "-s", os.environ["KIWI_QA_SERIAL"]]
OUT = Path(os.environ["EVIDENCE_DIRECTORY"]) / "ui"
PKG = os.environ["KIWI_PACKAGE"]
DOCS = {"com.android.documentsui", "com.google.android.documentsui"}
PAGE = "http://127.0.0.1:8000/fixture.html"
FIXTURE = "Kiwi Next local extension smoke"
WAIT = "WAITING: extension has not run"
PASS = "PASS: MV3 content script ran"
WINDOW = "/sdcard/kiwi-qa-window.xml"


def adb(*args, limit=25):
    return subprocess.check_output(ADB + list(args), timeout=limit)


def ocr_nodes(png):
    """Only the allowlisted test labels, observed on actual screenshots."""
    labels = (WAIT, PASS, "Developer mode", "Load unpacked", FIXTURE, "Manage extensions",
              "Extensions", "Extensions menu")
    res = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11", "tsv"],
                         input=png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=12)
    lines = {}
    for row in csv.DictReader(StringIO(res.stdout.decode()), delimiter="\t"):
        if row["level"] == "5" and row["text"] and float(row["conf"]) >= 35:
            key = tuple(row[k] for k in ("block_num", "par_num", "line_num"))
            lines.setdefault(key, []).append(row)
    for rows in lines.values():
        for label in labels:
            words = label.split()
            for idx in range(len(rows) - len(words) + 1):
                match = rows[idx:idx + len(words)]
                if label == "Developer mode" or norm(" ".join(r["text"] for r in match)) != norm(label):
                    continue
                left = min(int(r["left"]) for r in match)
                top = min(int(r["top"]) for r in match)
                right = max(int(r["left"]) + int(r["width"]) for r in match)
                bottom = max(int(r["top"]) + int(r["height"]) for r in match)
                yield ET.Element("node", {"text": label, "bounds": f"[{left},{top}][{right},{bottom}]",
                                          "source": "screenshot-ocr"})

    # At 360 dp the screenshot renders Developer mode at <10px height;
    # whole-frame OCR split or misread it. Verify the visible control on the
    # observed 720x1280 phone layout, and tap the switch (not the tiny label).
    if png[16:24] == b"\x00\x00\x02\xd0\x00\x00\x05\x00":
        crop = subprocess.check_output(
            ["convert", "png:-", "-crop", "130x40+590+162", "+repage", "-resize", "400%", "png:-"],
            input=png, timeout=8)
        words = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7"],
                               input=crop, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               check=True, timeout=8).stdout.decode()
        if "developermode" in re.sub(r"[^a-z]", "", words.casefold()):
            yield ET.Element("node", {"text": "Developer mode", "bounds": "[692,174][712,187]",
                                      "source": "screenshot-ocr"})

        # QA v8 screenshot: this exact single-card fixture at 360 dp has its
        # switch in the lower-right corner. Require the title and both card
        # actions in the same real screenshot crop before clicking that switch.
        card = subprocess.check_output(
            ["convert", "png:-", "-crop", "300x175+60+307", "+repage", "-resize", "300%", "png:-"],
            input=png, timeout=8)
        card_words = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11"],
                                    input=card, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    check=True, timeout=8).stdout.decode()
        lines = [norm(line) for line in card_words.splitlines()]
        if any(line.startswith(norm(FIXTURE)) for line in lines) and "details" in lines and "remove" in lines:
            yield ET.Element("node", {"text": FIXTURE, "bounds": "[128,317][295,334]",
                                      "source": "screenshot-ocr"})
            yield ET.Element("node", {"text": "Kiwi QA fixture switch", "bounds": "[321,452][342,466]",
                                      "source": "screenshot-ocr"})


def screen(png=None):
    adb("shell", "uiautomator", "dump", WINDOW, limit=12)
    raw = adb("exec-out", "cat", WINDOW)
    nodes = list(ET.fromstring(raw).iter("node"))
    if any(n.get("content-desc") == "Web View" or n.get("class") == "android.webkit.WebView" for n in nodes):
        if png is None:
            png = adb("exec-out", "screencap", "-p")
        for visual in ocr_nodes(png):
            if named(visual, "Developer mode", "Kiwi QA fixture switch", FIXTURE) and not any(
                (n.get("text") or "").startswith("chrome://extensions") for n in nodes
            ):
                continue
            if not any(named(existing, visual.get("text")) for existing in nodes):
                nodes.append(visual)
    return raw, nodes


def foreground():
    lines = adb("shell", "dumpsys", "activity", "activities").decode()
    return set(re.findall(r"(?:topResumedActivity|mResumedActivity)[^\n]*?\bu\d+ ([\w.]+)/", lines))


def snapshot(label, expected=None):
    before = foreground()
    png = adb("exec-out", "screencap", "-p")
    (OUT / f"{label}.png").write_bytes(png)
    (OUT / f"{label}.foreground.txt").write_text("\n".join(sorted(before)) + "\n")
    raw, nodes = screen(png)
    (OUT / f"{label}.ocr.txt").write_text("\n".join(
        n.get("text") for n in nodes if n.get("source") == "screenshot-ocr"))
    (OUT / f"{label}.xml").write_bytes(raw)
    if expected is not None and (before != {expected} or foreground() != {expected}):
        raise AssertionError(f"Unexpected foreground for {label}: {before}")
    return nodes


def eventually(probe, description, limit=35):
    until = time.monotonic() + limit
    while time.monotonic() < until:
        try:
            result = probe()
            if result:
                return result
        except (ET.ParseError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    raise AssertionError(f"Couldn't observe {description}")


def norm(text):
    return (text or "").strip().casefold()


def named(node, *options):
    wanted = {norm(option) for option in options}
    return any(norm(node.get(key)) in wanted for key in ("text", "content-desc"))


def affordance(nodes, predicate, description):
    matches = [node for node in nodes if predicate(node)]
    # WebView accessibility may expose the label in a child as well.
    keyed = {node.get("bounds"): node for node in matches if node.get("bounds")}
    if len(keyed) != 1:
        raise AssertionError(f"Expected one visible {description}; got {len(keyed)}")
    return next(iter(keyed.values()))


def tap(node):
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds", "")))
    if x1 >= x2 or y1 >= y2:
        raise AssertionError("Control has no visible bounds")
    adb("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))


def wait_nodes(predicate, note):
    return eventually(lambda: [node for node in screen()[1] if predicate(node)], note)


def url_field(node):
    return node.get("resource-id", "").endswith(("/url_bar", "/search_box_text"))


def press(key):
    adb("shell", "input", "keyevent", key)


def settle_reboot_prompt(nodes, handled):
    permission_ui = "com.android.permissioncontroller"
    # Inspect the topmost window only; System UI can overlay the role prompt.
    for label, owner, title_id, title, button_id, button in (
        ("12a-system-ui-wait", "android", "android:id/alertTitle",
         "System UI isn't responding", "android:id/aerr_wait", "Wait"),
        ("12b-default-browser-cancel", permission_ui, permission_ui + ":id/title",
         "Set Chromium as your default browser app?", "android:id/button2", "Cancel"),
    ):
        if not any(n.get("package") == owner and n.get("resource-id") == title_id
                   and named(n, title) for n in nodes):
            continue
        if label in handled:
            # Wait without an extra tap. A persistent prompt must still fail.
            return True
        choice = affordance(nodes, lambda n: n.get("package") == owner
                            and n.get("resource-id") == button_id and named(n, button), button)
        snapshot(label)
        tap(choice)
        handled.add(label)
        return True
    return False


def open_url(url, *, reboot_prompts=None):
    def address_bar():
        _, nodes = screen()
        if reboot_prompts is not None and settle_reboot_prompt(nodes, reboot_prompts):
            return []
        if foreground() != {PKG}:
            return []
        return [n for n in nodes if url_field(n) and n.get("package") == PKG]

    controls = eventually(address_bar, "Kiwi address bar")
    tap(affordance(controls, url_field, "address bar"))
    adb("shell", "input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
    adb("shell", "input", "text", url)
    press("KEYCODE_ENTER")
    if url == "chrome://extensions":
        # After reboot the IME can consume Enter and leave the genuine
        # exact URL suggestion open. Select that visible row if necessary.
        time.sleep(1)
        _, after = screen()
        exact = [n for n in after if n.get("package") == PKG
                 and n.get("resource-id") == PKG + ":id/line_1" and named(n, url)]
        if exact:
            tap(affordance(exact, lambda n: True, "exact chrome://extensions suggestion"))


def launch(*, reboot_prompts=None):
    result = adb("shell", "cmd", "package", "resolve-activity", "--brief",
                 "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", PKG).decode().strip()
    component = result.splitlines()[-1]
    if not re.fullmatch(re.escape(PKG) + r"/[.\w]+", component):
        raise AssertionError(f"Not a Kiwi launcher component: {component}")
    adb("shell", "am", "start", "-W", "-n", component)
    def browser_resumed():
        if foreground() == {PKG}:
            return True
        if reboot_prompts is not None:
            settle_reboot_prompt(screen()[1], reboot_prompts)
        return False

    eventually(browser_resumed, "Kiwi foreground")


def first_run(*, reboot_prompts=None):
    recovered_launcher = False
    foreground_lost_at = None
    deadline = time.monotonic() + 85
    while time.monotonic() < deadline:
        _, nodes = screen()
        if reboot_prompts is not None and settle_reboot_prompt(nodes, reboot_prompts):
            time.sleep(2)
            continue
        if foreground() != {PKG}:
            # Foreground can change between the UiAutomator dump and dumpsys.
            # Allow a short observed role-prompt transition only after reboot.
            if reboot_prompts is None:
                raise AssertionError("Kiwi left foreground before its address bar was ready")
            if foreground_lost_at is None:
                foreground_lost_at = time.monotonic()
            if time.monotonic() - foreground_lost_at >= 15:
                raise AssertionError("Kiwi did not recover foreground after Android reboot")
            time.sleep(1)
            continue
        foreground_lost_at = None
        if not recovered_launcher and any(
            node.get("resource-id") == "android:id/alertTitle" and named(node, "Quickstep isn't responding")
            for node in nodes
        ):
            # QA v5 evidence: a guest-launcher ANR obscured the Kiwi welcome.
            # This is a disposable AVD; only dismiss the exact non-Kiwi dialog,
            # and never dismiss a Kiwi ANR or repeat a failed dismissal.
            snapshot("01b-guest-launcher-anr")
            tap(affordance(nodes, lambda n: n.get("resource-id") == "android:id/aerr_close"
                           and named(n, "Close app"), "Quickstep-only Close app"))
            recovered_launcher = True
            time.sleep(2)
            continue
        if any(url_field(node) for node in nodes):
            return
        buttons = [node for node in nodes if node.get("package") == PKG and node.get("clickable") == "true"
                   and named(node, "Use without an account", "Continue without an account", "No thanks",
                             "Accept & continue", "Got it", "Not now")]
        if not buttons and any(named(node, "Welcome to Chrome") for node in nodes):
            # Observed on the exact Chromium build on the isolated API 35 AVD.
            buttons = [node for node in nodes if node.get("package") == PKG and node.get("clickable") == "true"
                       and node.get("resource-id") == PKG + ":id/signin_fre_continue_button"
                       and named(node, "Continue")]
        if len({node.get("bounds") for node in buttons}) == 1:
            tap(buttons[0])
        time.sleep(2)
    raise AssertionError("First-run UI blocked access to address bar")


def fixture_page(marker, label, *, reboot_prompts=None):
    # Each case fetches a fresh URL, rather than restoring a previous tab/DOM.
    open_url(f"{PAGE}?case={label}", reboot_prompts=reboot_prompts)
    request = f'"GET /fixture.html?case={label} HTTP/1.1" 200 '
    eventually(lambda: request in (OUT.parent / "http.txt").read_text(), f"fresh HTTP 200 for {label}")
    wait_nodes(lambda node: named(node, marker), marker)
    nodes = snapshot(label, PKG)
    assert any(named(node, marker) for node in nodes)
    print(f"{label}: {marker}")


def manage_page():
    open_url("chrome://extensions")
    return wait_nodes(lambda node: named(node, "Developer mode"), "Developer mode on extensions page")


def picker():
    active = eventually(lambda: foreground() & DOCS, "system DocumentsUI folder picker")
    if len(active) != 1:
        raise AssertionError("Ambiguous Android picker foreground")
    package = next(iter(active))
    wait_nodes(lambda n: n.get("package") == package and n.get("resource-id") == "android:id/button1",
               "rendered DocumentsUI folder picker")
    nodes = snapshot("06-picker-open", package)
    if not any(named(n, "KiwiMv3Fixture") for n in nodes):
        # Actual AOSP DocumentsUI starts at the internal storage root; its
        # Download directory exists as a visible grid item (not drawer root).
        local_download = [n for n in nodes if n.get("package") == package
                          and n.get("resource-id") == "android:id/title" and named(n, "Download")]
        if local_download:
            tap(affordance(local_download, lambda n: True, "internal Download folder"))
        else:
            roots = [n for n in nodes if named(n, "Show roots", "Open navigation drawer")]
            if roots:
                tap(affordance(roots, lambda n: True, "document roots control"))
                downloads = wait_nodes(lambda n: named(n, "Downloads", "Download"), "Downloads root")
                tap(affordance(downloads, lambda n: True, "Downloads root"))
    directory = wait_nodes(lambda n: named(n, "KiwiMv3Fixture"), "fixture folder under Downloads")
    tap(affordance(directory, lambda n: True, "fixture folder"))
    wait_nodes(lambda n: named(n, "manifest.json", "KiwiMv3Fixture")
               and n.get("package") == package and (
                   named(n, "manifest.json") or n.get("resource-id", "").endswith("/breadcrumb_text")
               ), "opened fixture folder")
    nodes = snapshot("07-selected-fixture-folder", package)
    tap(affordance(nodes, lambda n: named(n, "Use this folder", "Select this folder"), "folder confirmation"))
    time.sleep(2)
    if foreground() == {package}:
        nodes = screen()[1]
        tap(affordance(nodes, lambda n: named(n, "Allow"), "Android picker permission"))
    eventually(lambda: foreground() == {PKG}, "return from picker to Kiwi")


def menu_check():
    nodes = screen()[1]
    menu = [n for n in nodes if n.get("resource-id", "").endswith("/menu_button")
            or named(n, "More options")]
    if not menu:
        print("Normal menu: control not observed")
        return False
    tap(affordance(menu, lambda n: True, "normal Chrome menu"))
    time.sleep(1)
    nodes = snapshot("04-menu", PKG)
    for attempt in range(4):
        manage = [n for n in nodes if named(n, "Manage extensions")]
        entry = [n for n in nodes if named(n, "Open extensions menu")]
        if manage or entry:
            break
        lists = [n for n in nodes if n.get("resource-id") == PKG + ":id/app_menu_list"
                 and n.get("scrollable") == "true"]
        if len(lists) != 1:
            break
        x0, y0, x1, y1 = map(int, re.findall(r"\d+", lists[0].get("bounds", "")))
        x = str((x0 + x1) // 2)
        adb("shell", "input", "swipe", x, str(y0 + (y1 - y0) * 4 // 5),
            x, str(y0 + (y1 - y0) // 5), "420")
        time.sleep(.8)
        nodes = snapshot(f"04-menu-scroll-{attempt + 1}", PKG)
    manage = [n for n in nodes if named(n, "Manage extensions")]
    if not manage:
        entry = [n for n in nodes if named(n, "Open extensions menu")]
        if entry:
            print("Normal menu includes the Open extensions menu entry; checking its destination.")
            tap(affordance(entry, lambda n: True, "Open extensions menu"))
            time.sleep(2)
            nodes = snapshot("04c-native-extension-popup", PKG)
            manage = [n for n in nodes if named(n, "Manage extensions")]
            if not manage and any(named(n, "Developer mode") for n in nodes):
                print("Normal menu directly opened extension management.")
                return True
        if not manage:
            if any(n.get("resource-id", "").endswith(("/app_menu_list", "/extensions_menu"))
                   for n in nodes):
                press("KEYCODE_BACK")
            print("Normal menu: Manage extensions destination not observed")
            return False
    tap(affordance(manage, lambda n: True, "Manage extensions menu item"))
    wait_nodes(lambda n: named(n, "Developer mode"), "extensions management through regular menu")
    snapshot("04b-menu-management", PKG)
    print("Normal menu opened extension management")
    return True


def toggle_fixture():
    def fixture_controls():
        # A one-off host OCR timeout is retried within the existing bounded wait.
        if foreground() != {PKG}:
            return None
        _, nodes = screen()
        if foreground() != {PKG} or not any(
            n.get("package") == PKG and url_field(n)
            and (n.get("text") or "").startswith("chrome://extensions") for n in nodes
        ):
            return None
        return nodes if any(named(n, FIXTURE) for n in nodes) else None

    nodes = eventually(fixture_controls, "fixture controls in Kiwi extension management")
    candidates = [n for n in nodes if FIXTURE.casefold() in norm(n.get("content-desc")) and
                  any(x in norm(n.get("content-desc")) for x in ("enable", "disable"))]
    if not candidates:
        candidates = [n for n in nodes if named(n, "Kiwi QA fixture switch")]
    if not candidates:
        candidates = [n for n in nodes if n.get("checkable") == "true" and
                      not named(n, "Developer mode") and n.get("enabled") == "true"]
    tap(affordance(candidates, lambda n: True, "fixture-only extension toggle"))


def boot_count():
    value = adb("shell", "settings", "get", "global", "boot_count").strip()
    if not value.isdigit():
        raise AssertionError("Cannot verify Android boot count")
    return int(value)


def main():
    # All test pages use adb reverse; no account, telemetry or internet is needed.
    adb("shell", "cmd", "connectivity", "airplane-mode", "enable")
    launch()
    snapshot("01-first-launch", PKG)
    first_run()
    snapshot("02-browser-ready", PKG)
    fixture_page(WAIT, "03-baseline")
    if not menu_check():
        raise AssertionError("The patched APK did not open extension management from the native menu.")
    print("Patched APK opened extension management from the native menu before any reboot.")
    nodes = snapshot("05-extension-management", PKG)
    load = lambda n: named(n, "Load unpacked")
    if not any(load(n) for n in nodes):
        tap(affordance(nodes, lambda n: named(n, "Developer mode"), "Developer mode"))
    tap(affordance(wait_nodes(load, "Load unpacked"), lambda n: True, "Load unpacked"))
    picker()
    snapshot("08-post-picker", PKG)
    fixture_page(PASS, "09-enabled")
    manage_page()
    wait_nodes(lambda n: named(n, FIXTURE), "installed fixture listed in extensions")
    snapshot("09b-fixture-installed", PKG)
    toggle_fixture()
    fixture_page(WAIT, "10-disabled")
    manage_page()
    toggle_fixture()
    snapshot("10b-reenabled-card", PKG)
    fixture_page(PASS, "10c-reenabled-before-restart")
    press("KEYCODE_HOME")
    time.sleep(5)  # Let the normal background lifecycle flush state.
    adb("shell", "am", "force-stop", PKG)
    launch()
    try:
        fixture_page(PASS, "11-after-app-restart")
    except AssertionError:
        snapshot("11b-after-app-restart-page", PKG)
        manage_page()
        snapshot("11c-after-app-restart-card", PKG)
        raise
    count = boot_count()
    adb("reboot")
    eventually(lambda: adb("shell", "getprop", "sys.boot_completed").strip() == b"1" and
               boot_count() > count and adb("shell", "pm", "path", "android"), "full Android reboot", 300)
    print(f"Android boot count increased from {count} to {boot_count()}.")
    press("KEYCODE_MENU")
    adb("reverse", "tcp:8000", "tcp:8000")
    time.sleep(12)  # Give guest System UI time to settle after boot_completed.
    reboot_prompts = set()
    launch(reboot_prompts=reboot_prompts)
    first_run(reboot_prompts=reboot_prompts)
    fixture_page(PASS, "12-after-android-reboot", reboot_prompts=reboot_prompts)
    manage_page()
    wait_nodes(lambda n: named(n, FIXTURE), "fixture still installed after Android reboot")
    snapshot("13-reboot-extension-list", PKG)
    fixture_page(PASS, "14-recheck-after-android-reboot")
    print("Local MV3 load, disable and persistence passed.")



try:
    if __name__ == "__main__":
        main()
except Exception:
    try:
        nodes = snapshot("99-blocked")
        for node in nodes:
            values = [node.get(key, "") for key in ("package", "resource-id", "text", "content-desc")]
            if any(values[1:]):
                print("Blocked UI:", values)
    except Exception:
        pass
    raise
