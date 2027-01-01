"""Consent + geolocation workflow tester for Chrome, Edge and Firefox (headless).
 
Run:
    py r.py --self-test          full workflow against a built-in local page
    py r.py                      run against URL below
    py r.py --browser firefox    force one browser
    py r.py --no-grant           click the buttons but keep geolocation denied
 
The JSON report goes to stdout (and REPORT_FILE); progress messages go to stderr.
Exit codes: 0 success, 1 workflow failed, 2 setup/configuration problem.
 
The tool never reads the computer's real location: coordinates are always the
simulated test profile below, and permission is granted only after the browser
has accepted that override.
"""
 
from __future__ import annotations
 
import argparse
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
 
# ============================================================================
# CONFIGURATION
# ============================================================================
URL = "https://iplogger.com/2HnWr6"
 
CONSENT_BUTTON_SELECTOR = "button.ok[name='consent'][value='1']"
 
# False: the website has no location button of its own; it asks the browser
# directly. Permission is then granted before the page opens.
# True: the website has such a button and the settings below identify it.
WEBSITE_HAS_GEO_BUTTON = False
 
# The website's own "use my location" button. Fill in at least ONE of the three.
# All the ones you fill in must match, and exactly one element may match.
# Right-click the button > Inspect > copy its HTML to find the right values.
GEO_BUTTON_SELECTOR = ""       # CSS selector, e.g. "#id-from-your-site"
GEO_BUTTON_TEXTS: tuple = ()   # exact visible text or accessible name (any of them)
GEO_BUTTON_ATTRIBUTES: dict = {}  # exact HTML attributes, e.g. {"data-action": "..."}
 
# Simulated test profile (Royal Observatory, Greenwich). NOT your location.
GEO_PROFILE_NAME = "SIMULATED-TEST-PROFILE"
GEO_LATITUDE = 51.4779
GEO_LONGITUDE = -0.0015
GEO_ACCURACY = 25.0            # metres
 
PAGE_TIMEOUT = 30              # seconds
ELEMENT_TIMEOUT = 20           # seconds
GEO_TIMEOUT = 15               # seconds
 
BROWSER_PREFERENCE = "auto"    # "auto", "chrome", "edge" or "firefox"
 
# Other origins (scheme://host[:port]) that may receive geolocation, e.g. if the
# site redirects to another domain. The origin of URL and its www. twin are
# always allowed.
EXTRA_ALLOWED_ORIGINS: tuple = ()
 
REPORT_FILE = "report.json"    # written next to this script; "" to disable
EXTRA_BROWSER_ARGS: tuple = ()  # advanced: extra command-line switches
# ============================================================================
 
os.environ.setdefault("SE_AVOID_STATS", "true")  # no Selenium Manager telemetry
 
try:
    import psutil
    from selenium import webdriver
    from selenium.common.exceptions import (
        ElementClickInterceptedException,
        ElementNotInteractableException,
        StaleElementReferenceException,
        TimeoutException,
        WebDriverException,
    )
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
except ImportError as exc:
    sys.stderr.write(
        f"Missing dependency: {exc.name}\n"
        'Install with:  py -m pip install --upgrade "selenium>=4.55,<5" psutil\n'
    )
    sys.exit(2)
 
log = logging.getLogger("r")
 
BROWSERS = {
    "chrome": {
        "exe": "chrome.exe",
        "processes": {"chrome.exe", "chrome"},
        "paths": [r"Google\Chrome\Application\chrome.exe"],
        "capability": ("chrome",),
    },
    "edge": {
        "exe": "msedge.exe",
        "processes": {"msedge.exe", "msedge"},
        "paths": [r"Microsoft\Edge\Application\msedge.exe"],
        "capability": ("msedge", "microsoftedge"),
    },
    "firefox": {
        "exe": "firefox.exe",
        "processes": {"firefox.exe", "firefox", "firefox-bin"},
        "paths": [r"Mozilla Firefox\firefox.exe"],
        "capability": ("firefox",),
    },
}
 
 
class StepError(Exception):
    """A workflow step failed; `kind` is a stable machine-readable code."""
 
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
 
 
# ----------------------------------------------------------------------------
# Browser detection and selection
# ----------------------------------------------------------------------------
def _registry_app_path(exe: str) -> list:
    try:
        import winreg
    except ImportError:
        return []
    found = []
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                found.append(winreg.QueryValue(key, None).strip('"'))
        except OSError:
            pass
    return found
 
 
def detect_browsers() -> dict:
    """Return {name: executable_path} for installed Chrome / Edge / Firefox."""
    roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    installed = {}
    for name, info in BROWSERS.items():
        candidates = _registry_app_path(info["exe"])
        candidates += [os.path.join(r, p) for r in roots if r for p in info["paths"]]
        for path in candidates:
            # The binary is set explicitly later, so Brave can never be launched.
            if os.path.isfile(path) and "brave" not in path.lower():
                installed[name] = path
                break
    return installed
 
 
def browser_usage() -> dict:
    """Process count and resident memory per supported browser."""
    usage = {name: {"processes": 0, "memory_mb": 0.0} for name in BROWSERS}
    for proc in psutil.process_iter(["name", "memory_info"]):
        pname = (proc.info.get("name") or "").lower()
        for name, info in BROWSERS.items():
            if pname in info["processes"]:
                usage[name]["processes"] += 1
                mem = proc.info.get("memory_info")
                if mem:
                    usage[name]["memory_mb"] += mem.rss / 1048576
    for item in usage.values():
        item["memory_mb"] = round(item["memory_mb"], 1)
    return usage
 
 
def rank_browsers(preference: str, installed: dict, usage: dict) -> list:
    if preference != "auto":
        if preference not in installed:
            raise StepError("browser_not_installed", f"{preference} was not found on this computer")
        return [preference]
    order = list(BROWSERS)
    return sorted(
        installed,
        key=lambda n: (usage[n]["processes"], usage[n]["memory_mb"], order.index(n)),
    )
 
 
# ----------------------------------------------------------------------------
# Browser session
# ----------------------------------------------------------------------------
class BrowserSession:
    """One headless browser with a throw-away profile."""
 
    def __init__(self, name: str, binary: str):
        self.name = name
        self.binary = binary
        self.driver = None
        self.workdir = tempfile.mkdtemp(prefix="geo-automation-")
 
    @property
    def is_firefox(self) -> bool:
        return self.name == "firefox"
 
    def _service_env(self) -> dict:
        # Keep driver/browser scratch files inside our disposable directory.
        return {**os.environ, "TMP": self.workdir, "TEMP": self.workdir, "TMPDIR": self.workdir}
 
    def start(self) -> None:
        if self.is_firefox:
            self._start_firefox()
        else:
            self._start_chromium()
        reported = str(self.driver.capabilities.get("browserName", "")).lower()
        if reported not in BROWSERS[self.name]["capability"]:
            raise StepError("browser_verification", f"expected {self.name}, driver reports {reported!r}")
        if self.driver.execute_script("return 6 * 7") != 42:
            raise StepError("browser_verification", "browser did not execute a test script")
        self.driver.set_page_load_timeout(PAGE_TIMEOUT)
        self.driver.set_script_timeout(GEO_TIMEOUT + 5)
 
    def _start_chromium(self) -> None:
        edge = self.name == "edge"
        options = webdriver.EdgeOptions() if edge else webdriver.ChromeOptions()
        options.binary_location = self.binary
        profile = os.path.join(self.workdir, "profile")
        for arg in (
            "--headless=new",
            f"--user-data-dir={profile}",
            "--window-size=1366,900",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-notifications",
            "--disable-sync",
            *EXTRA_BROWSER_ARGS,
        ):
            options.add_argument(arg)
        options.add_experimental_option(
            "prefs",
            {
                "profile.default_content_setting_values.notifications": 2,
                "profile.default_content_setting_values.media_stream_camera": 2,
                "profile.default_content_setting_values.media_stream_mic": 2,
                "profile.default_content_setting_values.clipboard": 2,
            },
        )
        service_cls = webdriver.EdgeService if edge else webdriver.ChromeService
        driver_cls = webdriver.Edge if edge else webdriver.Chrome
        # No executable_path: Selenium Manager supplies the matching driver.
        self.driver = driver_cls(options=options, service=service_cls(env=self._service_env()))
 
    def _start_firefox(self) -> None:
        options = webdriver.FirefoxOptions()
        options.binary_location = self.binary
        options.enable_bidi = True  # needed for geolocation override + permissions
        options.add_argument("-headless")
        for arg in EXTRA_BROWSER_ARGS:
            options.add_argument(arg)
        fake = json.dumps(
            {"location": {"lat": GEO_LATITUDE, "lng": GEO_LONGITUDE}, "accuracy": GEO_ACCURACY}
        )
        prefs = {
            # Defence in depth: disable every real location source.
            "geo.provider.use_winrt": False,
            "geo.provider.ms-windows-location": False,
            "geo.provider.use_corelocation": False,
            "geo.provider.use_geoclue": False,
            "geo.provider.use_gpsd": False,
            "geo.provider.network.url": "data:application/json," + fake,
            # 2 = deny
            "permissions.default.camera": 2,
            "permissions.default.microphone": 2,
            "permissions.default.desktop-notification": 2,
            "dom.events.asyncClipboard.readText": False,
            "browser.shell.checkDefaultBrowser": False,
            "app.update.disabledForTesting": True,
        }
        for key, value in prefs.items():
            options.set_preference(key, value)
        service = webdriver.FirefoxService(
            service_args=["--profile-root", self.workdir], env=self._service_env()
        )
        self.driver = webdriver.Firefox(options=options, service=service)
 
    # -- geolocation ---------------------------------------------------------
    def override_geolocation(self) -> None:
        coords = {"latitude": GEO_LATITUDE, "longitude": GEO_LONGITUDE, "accuracy": GEO_ACCURACY}
        if self.is_firefox:
            self.driver.emulation.set_geolocation_override(
                coordinates=coords, contexts=[self.driver.current_window_handle]
            )
        else:
            self.driver.execute_cdp_cmd("Emulation.setGeolocationOverride", coords)
 
    def set_geolocation_permission(self, origin: str, state: str) -> None:
        """Change ONLY the geolocation permission, for one origin."""
        if self.is_firefox:
            self.driver.permissions.set_permission("geolocation", state, origin)
        else:
            self.driver.execute_cdp_cmd(
                "Browser.setPermission",
                {"permission": {"name": "geolocation"}, "setting": state, "origin": origin},
            )
 
    def install_audit_script(self) -> None:
        """Record what the website itself receives from the Geolocation API."""
        if self.is_firefox:
            self.driver.script.pin(AUDIT_FUNCTION)
        else:
            self.driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument", {"source": f"({AUDIT_FUNCTION})()"}
            )
 
    # -- shutdown ------------------------------------------------------------
    def _own_processes(self) -> list:
        """Only processes started by this run (never the user's own browser)."""
        procs = {}
        try:
            root = psutil.Process(self.driver.service.process.pid)
            for proc in [root, *root.children(recursive=True)]:
                procs[proc.pid] = proc
        except (AttributeError, psutil.Error):
            pass
        marker = os.path.basename(self.workdir).lower()
        for proc in psutil.process_iter(["cmdline"]):
            if proc.pid != os.getpid() and marker in " ".join(proc.info.get("cmdline") or []).lower():
                procs[proc.pid] = proc
        return list(procs.values())
 
    def close(self) -> dict:
        leftovers = self._own_processes()
        if self.driver is not None:
            try:
                self.driver.quit()
            except Exception as exc:  # cleanup must continue whatever happens
                log.warning("driver.quit failed: %s", first_line(exc))
        _, alive = psutil.wait_procs(leftovers, timeout=5)
        alive = {p.pid: p for p in [*alive, *self._own_processes()]}
        for proc in alive.values():
            try:
                proc.kill()
            except psutil.Error:
                pass
        _, still_alive = psutil.wait_procs(list(alive.values()), timeout=5)
        for _ in range(20):  # Windows can hold file locks for a moment
            shutil.rmtree(self.workdir, ignore_errors=True)
            if not os.path.exists(self.workdir):
                break
            time.sleep(0.5)
        return {
            "browser_closed": not [p for p in still_alive if p.is_running()],
            "profile_removed": not os.path.exists(self.workdir),
        }
 
 
# ----------------------------------------------------------------------------
# Page scripts
# ----------------------------------------------------------------------------
AUDIT_FUNCTION = r"""() => {
  if (!window.Geolocation || !navigator.geolocation || window.__geoOriginal) return;
  const proto = window.Geolocation.prototype;
  const original = { get: proto.getCurrentPosition, watch: proto.watchPosition };
  window.__geoOriginal = original.get;
  const record = (entry) => {
    try {
      const list = JSON.parse(sessionStorage.getItem('__geoAudit') || '[]');
      if (list.length < 50) list.push(entry);
      sessionStorage.setItem('__geoAudit', JSON.stringify(list));
    } catch (e) {}
  };
  const wrap = (method, name) => function (success, failure, options) {
    record({ method: name, event: 'requested' });
    const ok = typeof success !== 'function' ? success : (pos) => {
      record({ method: name, event: 'success', latitude: pos.coords.latitude,
               longitude: pos.coords.longitude, accuracy: pos.coords.accuracy });
      return success(pos);
    };
    const bad = (err) => {
      record({ method: name, event: 'error', code: err.code, message: err.message });
      if (typeof failure === 'function') failure(err);
    };
    return method.call(this, ok, bad, options);
  };
  proto.getCurrentPosition = wrap(original.get, 'getCurrentPosition');
  proto.watchPosition = wrap(original.watch, 'watchPosition');
}"""
 
PROBE_SCRIPT = r"""
const done = arguments[arguments.length - 1];
const timeout = arguments[0];
if (!navigator.geolocation) { done({ok: false, message: 'Geolocation API unavailable'}); return; }
const get = window.__geoOriginal || window.Geolocation.prototype.getCurrentPosition;
get.call(navigator.geolocation,
  (p) => done({ok: true, latitude: p.coords.latitude, longitude: p.coords.longitude,
               accuracy: p.coords.accuracy}),
  (e) => done({ok: false, code: e.code, message: e.message}),
  {timeout: timeout, maximumAge: 0});
"""
 
PERMISSION_SCRIPT = r"""
const done = arguments[arguments.length - 1];
const names = ['geolocation', 'camera', 'microphone', 'notifications', 'clipboard-read'];
Promise.all(names.map((name) => navigator.permissions.query({name})
  .then((s) => [name, s.state], () => [name, 'unsupported'])))
  .then((entries) => done(Object.fromEntries(entries)));
"""
 
 
# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def first_line(exc: BaseException) -> str:
    text = str(getattr(exc, "msg", None) or exc).strip()
    return text.splitlines()[0][:300] if text else type(exc).__name__
 
 
def origin_of(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    default = {"http": 80, "https": 443}.get(parts.scheme)
    port = f":{parts.port}" if parts.port and parts.port != default else ""
    return f"{parts.scheme}://{host}{port}"
 
 
def allowed_origins(url: str) -> set:
    base = origin_of(url)
    scheme, rest = base.split("://", 1)
    twin = rest[4:] if rest.startswith("www.") else f"www.{rest}"
    return {base, f"{scheme}://{twin}", *(origin_of(o) for o in EXTRA_ALLOWED_ORIGINS)}
 
 
def normalize(text) -> str:
    return " ".join(str(text or "").split()).casefold()
 
 
def coordinates_match(reading: dict) -> bool:
    try:
        return (
            abs(reading["latitude"] - GEO_LATITUDE) < 1e-4
            and abs(reading["longitude"] - GEO_LONGITUDE) < 1e-4
            and abs(reading["accuracy"] - GEO_ACCURACY) < 1.0
        )
    except (KeyError, TypeError):
        return False
 
 
def wait_page_loaded(driver) -> None:
    try:
        WebDriverWait(driver, PAGE_TIMEOUT).until(
            lambda d: d.execute_script("return document.readyState") == "complete"
        )
    except TimeoutException:
        raise StepError("page_timeout", f"page did not finish loading in {PAGE_TIMEOUT}s")
 
 
def wait_in_frames(driver, action, timeout: float):
    """Call action() in the main document and each top-level iframe until truthy.
 
    The driver is left inside the frame where action() succeeded.
    """
 
    def attempt(d):
        d.switch_to.default_content()
        result = action(d)
        if result:
            return result
        for frame in d.find_elements(By.CSS_SELECTOR, "iframe, frame"):
            try:
                d.switch_to.default_content()
                d.switch_to.frame(frame)
                result = action(d)
                if result:
                    return result
            except WebDriverException:
                continue
        d.switch_to.default_content()
        return False
 
    return WebDriverWait(
        driver,
        timeout,
        poll_frequency=0.3,
        ignored_exceptions=(
            StaleElementReferenceException,
            ElementClickInterceptedException,
            ElementNotInteractableException,
        ),
    ).until(attempt)
 
 
def click_consent(driver, report: dict) -> None:
    def click(d):
        for element in d.find_elements(By.CSS_SELECTOR, CONSENT_BUTTON_SELECTOR):
            if element.is_displayed() and element.is_enabled():
                element.click()  # a native click, like a real user
                return element
        return False
 
    try:
        button = wait_in_frames(driver, click, ELEMENT_TIMEOUT)
    except TimeoutException:
        report["steps"]["consent_button_clicked"] = False
        raise StepError(
            "consent_button_not_found",
            f"no clickable element matched {CONSENT_BUTTON_SELECTOR!r} within {ELEMENT_TIMEOUT}s",
        )
    report["steps"]["consent_button_clicked"] = True
 
    def gone(_):
        try:
            return not button.is_displayed()
        except WebDriverException:
            return True  # stale or navigated away
 
    try:
        WebDriverWait(driver, min(ELEMENT_TIMEOUT, 10)).until(gone)
        report["steps"]["consent_dismissed"] = True
    except TimeoutException:
        report["steps"]["consent_dismissed"] = False
        report["warnings"].append("consent button is still visible after the click")
    driver.switch_to.default_content()
    wait_page_loaded(driver)
 
 
def describe_candidates(driver) -> list:
    """HTML of visible button-like elements, to help configure the selector."""
    driver.switch_to.default_content()
    script = r"""
    return Array.from(document.querySelectorAll(
        'button, [role="button"], input[type="button"], input[type="submit"], a[href="#"]'))
      .filter((e) => e.getClientRects().length > 0).slice(0, 25)
      .map((e) => { const c = e.cloneNode(false);
        c.textContent = (e.innerText || '').trim().slice(0, 60);
        return c.outerHTML.slice(0, 300); });
    """
    try:
        return driver.execute_script(script)
    except WebDriverException:
        return []
 
 
def find_geo_button(driver):
    texts = {normalize(t) for t in GEO_BUTTON_TEXTS if normalize(t)}
    selector = GEO_BUTTON_SELECTOR.strip() or (
        "button, [role='button'], input[type='button'], input[type='submit'], a"
    )
 
    def matches(element) -> bool:
        if not (element.is_displayed() and element.is_enabled()):
            return False
        for key, value in GEO_BUTTON_ATTRIBUTES.items():
            if element.get_dom_attribute(key) != value:
                return False
        if texts:
            names = (element.text, element.accessible_name, element.get_dom_attribute("value"))
            return any(normalize(n) in texts for n in names)
        return True
 
    def find(d):
        found = [e for e in d.find_elements(By.CSS_SELECTOR, selector) if matches(e)]
        if len(found) > 1:
            raise StepError(
                "geo_button_ambiguous",
                f"{len(found)} elements match the geolocation button settings; make them stricter",
            )
        return found[0] if found else False
 
    return wait_in_frames(driver, find, ELEMENT_TIMEOUT)
 
 
def read_audit(driver) -> list:
    try:
        driver.switch_to.default_content()
        return json.loads(driver.execute_script("return sessionStorage.getItem('__geoAudit')") or "[]")
    except (WebDriverException, ValueError):
        return []
 
 
# ----------------------------------------------------------------------------
# Workflow
# ----------------------------------------------------------------------------
def run_workflow(session: BrowserSession, url: str, grant: bool, report: dict) -> None:
    driver, steps = session.driver, report["steps"]
    allowed = allowed_origins(url)
 
    # Fail closed: if the override is rejected, nothing is ever granted.
    try:
        session.override_geolocation()
    except WebDriverException as exc:
        raise StepError("geolocation_override_failed", first_line(exc))
    try:
        session.install_audit_script()
    except WebDriverException as exc:
        raise StepError("audit_script_failed", first_line(exc))
 
    if grant and not WEBSITE_HAS_GEO_BUTTON:
        # The page may ask as soon as it loads, so the permission must be ready.
        for origin in sorted(allowed):
            try:
                session.set_geolocation_permission(origin, "granted")
            except WebDriverException as exc:
                if origin == origin_of(url):
                    raise StepError("permission_failed", first_line(exc))
                # the www. twin is not always a valid address (e.g. for an IP)
 
    log.info("Opening %s", url)
    try:
        driver.get(url)
    except TimeoutException:
        raise StepError("page_timeout", f"page did not load in {PAGE_TIMEOUT}s")
    except WebDriverException as exc:
        raise StepError("navigation_failed", first_line(exc))
    wait_page_loaded(driver)
    status = driver.execute_script(
        "const n = performance.getEntriesByType('navigation')[0];"
        "return n && n.responseStatus || null"
    )
    report["http_status"] = status
    # Browser error pages can keep the requested address in current_url.
    location = driver.execute_script("return location.href")
    if not location.startswith(("http://", "https://")):
        steps["page_loaded"] = False
        raise StepError("navigation_failed", f"the browser showed an error page for {url}")
    if status and status >= 400:
        steps["page_loaded"] = False
        raise StepError("page_error", f"HTTP status {status}, URL {driver.current_url}")
    steps["page_loaded"] = True
 
    log.info("Clicking the consent button")
    click_consent(driver, report)
 
    def require_safe_origin() -> str:
        driver.switch_to.default_content()
        origin = origin_of(driver.current_url)
        if origin not in allowed:
            raise StepError(
                "unexpected_origin",
                f"now on {origin}; add it to EXTRA_ALLOWED_ORIGINS if you trust it",
            )
        if not driver.execute_script("return window.isSecureContext"):
            raise StepError("insecure_context", "geolocation requires HTTPS (or localhost)")
        return origin
 
    # The website's own button (an HTML element). Errors are recorded so the
    # permission and API checks can still run and report separately.
    button = None
    configured = GEO_BUTTON_SELECTOR.strip() or GEO_BUTTON_TEXTS or GEO_BUTTON_ATTRIBUTES
    if not WEBSITE_HAS_GEO_BUTTON:
        log.info("No website button expected")
    elif not configured:
        steps["geo_button_detected"] = False
        time.sleep(2)  # give late buttons a chance to appear in the candidate list
        add_error(report, "geo_button", "geo_button_not_configured",
                  "set GEO_BUTTON_SELECTOR / GEO_BUTTON_TEXTS / GEO_BUTTON_ATTRIBUTES; "
                  "see geo_button_candidates")
    else:
        log.info("Waiting for the website's geolocation button")
        try:
            button = find_geo_button(driver)
            steps["geo_button_detected"] = True
        except TimeoutException:
            steps["geo_button_detected"] = False
            add_error(report, "geo_button", "geo_button_not_found",
                      f"no matching element within {ELEMENT_TIMEOUT}s")
        except StepError as exc:
            steps["geo_button_detected"] = False
            add_error(report, "geo_button", exc.kind, str(exc))
    if button is None and WEBSITE_HAS_GEO_BUTTON:
        report["geo_button_candidates"] = describe_candidates(driver)
 
    # Browser permission: separate from the button above. The button may live in
    # an iframe, so remember that element, switch out to check the origin, and
    # locate it again before clicking.
    origin = require_safe_origin()
    state = "granted" if grant else "denied"
    log.info("Setting browser geolocation permission to %s for %s", state, origin)
    try:
        session.set_geolocation_permission(origin, state)
    except WebDriverException as exc:
        steps["browser_permission_granted"] = False
        raise StepError("permission_failed", first_line(exc))
 
    events_before_click = len(read_audit(driver))
    if button is not None:
        log.info("Clicking the website's geolocation button")
 
        def click(_):
            element = find_geo_button(driver)
            element.click()
            return True
 
        try:
            click(driver)
            steps["website_geo_button_clicked"] = True
        except (TimeoutException, WebDriverException, StepError) as exc:
            steps["website_geo_button_clicked"] = False
            add_error(report, "geo_button", "geo_button_click_failed", first_line(exc))
    elif WEBSITE_HAS_GEO_BUTTON:
        steps["website_geo_button_clicked"] = False
 
    # Did the WEBSITE's own code get coordinates?
    def answered(d) -> bool:
        events = read_audit(d)
        if grant:  # an earlier, pre-permission error must not end the wait
            return any(e["event"] == "success" and coordinates_match(e) for e in events)
        return any(e["event"] != "requested" for e in events[events_before_click:])
 
    if steps["website_geo_button_clicked"] or not WEBSITE_HAS_GEO_BUTTON:
        try:
            WebDriverWait(driver, GEO_TIMEOUT).until(answered)
        except TimeoutException:
            pass
    audit = read_audit(driver)
    report["geolocation"]["website_api_events"] = audit
    received = any(e["event"] == "success" and coordinates_match(e) for e in audit)
    # null = the website had no chance to ask (button not clicked, no API call).
    asked = not WEBSITE_HAS_GEO_BUTTON or steps["website_geo_button_clicked"] or bool(audit)
    steps["website_received_coordinates"] = received if grant and asked else None
 
    # Independent verification of permission state and API result.
    require_safe_origin()
    permissions = driver.execute_async_script(PERMISSION_SCRIPT)
    report["permissions"] = permissions
    steps["browser_permission_granted"] = permissions.get("geolocation") == "granted"
    unrelated = [k for k, v in permissions.items() if k != "geolocation" and v == "granted"]
    if unrelated:
        add_error(report, "permissions", "unrelated_permission_granted", ", ".join(unrelated))
 
    if not grant:
        return
    try:
        probe = driver.execute_async_script(PROBE_SCRIPT, GEO_TIMEOUT * 1000)
    except TimeoutException:
        probe = {"ok": False, "message": "no answer from the Geolocation API"}
    report["geolocation"]["api_probe"] = probe
    steps["api_returned_coordinates"] = bool(probe.get("ok")) and coordinates_match(probe)
    if not steps["api_returned_coordinates"]:
        add_error(report, "geolocation_api", "coordinates_not_verified", json.dumps(probe))
    if (steps["website_geo_button_clicked"] or not WEBSITE_HAS_GEO_BUTTON) and not received:
        add_error(report, "website", "website_did_not_receive_coordinates",
                  "the page's own code got no matching position; see website_api_events")
 
 
def add_error(report: dict, step: str, kind: str, message: str) -> None:
    report["errors"].append({"step": step, "type": kind, "message": message})
    log.error("%s: %s", kind, message)
 
 
def new_report(url: str, grant: bool, self_test: bool) -> dict:
    return {
        "status": "failed",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "url": url,
        "final_url": None,
        "http_status": None,
        "mode": "geolocation_test" if grant else "click_only",
        "self_test": self_test,
        "browser": None,
        "steps": {
            key: None
            for key in (
                "browser_started", "page_loaded", "consent_button_clicked", "consent_dismissed",
                "geo_button_detected", "website_geo_button_clicked",
                "browser_permission_granted", "api_returned_coordinates",
                "website_received_coordinates",
            )
        },
        "geolocation": {
            "simulated": True,
            "profile": GEO_PROFILE_NAME,
            "configured": {"latitude": GEO_LATITUDE, "longitude": GEO_LONGITUDE,
                           "accuracy": GEO_ACCURACY},
            "api_probe": None,
            "website_api_events": [],
        },
        "permissions": None,
        "cleanup": None,
        "warnings": [],
        "errors": [],
    }
 
 
def succeeded(report: dict, grant: bool) -> bool:
    required = ["browser_started", "page_loaded", "consent_button_clicked"]
    if WEBSITE_HAS_GEO_BUTTON:
        required.append("website_geo_button_clicked")
    if grant:
        required += ["browser_permission_granted", "api_returned_coordinates",
                     "website_received_coordinates"]
    return not report["errors"] and all(report["steps"][k] is True for k in required)
 
 
def start_browser(preference: str, report: dict) -> BrowserSession:
    installed = detect_browsers()
    if not installed:
        raise StepError("no_browser", "Chrome, Edge and Firefox were not found")
    usage = browser_usage()
    ranked = rank_browsers(preference, installed, usage)
    failures = []
    for name in ranked:
        log.info("Starting headless %s", name)
        session = BrowserSession(name, installed[name])
        try:
            session.start()
        except Exception as exc:
            failures.append(f"{name}: {first_line(exc)}")
            report["warnings"].append(f"could not start {failures[-1]}")
            session.close()
            continue
        except BaseException:
            session.close()
            raise
        report["browser"] = {
            "name": name,
            "version": session.driver.capabilities.get("browserVersion"),
            "binary": session.binary,
            "headless": True,
            "preference": preference,
            "usage_at_selection": {n: usage[n] for n in installed},
        }
        report["steps"]["browser_started"] = True
        return session
    report["steps"]["browser_started"] = False
    raise StepError("browser_start_failed", " | ".join(failures))
 
 
def run(url: str, preference: str, grant: bool, self_test: bool) -> dict:
    report = new_report(url, grant, self_test)
    clock = time.monotonic()
    session = None
    try:
        session = start_browser(preference, report)
        run_workflow(session, url, grant, report)
    except StepError as exc:
        add_error(report, "workflow", exc.kind, str(exc))
    except KeyboardInterrupt:
        add_error(report, "workflow", "interrupted", "stopped by the user")
    except Exception as exc:
        add_error(report, "workflow", type(exc).__name__, first_line(exc))
    finally:
        if session is not None:
            try:
                report["final_url"] = session.driver.current_url
            except Exception:
                pass
            report["cleanup"] = session.close()
            if not all(report["cleanup"].values()):
                report["warnings"].append("cleanup was incomplete; see 'cleanup'")
    report["duration_seconds"] = round(time.monotonic() - clock, 2)
    report["status"] = "success" if succeeded(report, grant) else "failed"
    return report
 
 
# ----------------------------------------------------------------------------
# Built-in local test page (--self-test)
# ----------------------------------------------------------------------------
CONSENT_PAGE = """<!doctype html><meta charset="utf-8"><title>Self test</title>
<form method="get" action="/site">
  <button class="ok" name="consent" value="1">Agree &amp; Continue</button>
</form>"""
 
SITE_PAGE = """<!doctype html><meta charset="utf-8"><title>Self test</title>
<button id="unrelated">Subscribe</button>
<p id="out">waiting</p>
<script>
setTimeout(() => {
  const b = document.createElement('button');
  b.id = 'enable-location';
  b.textContent = 'Enable location';
  b.onclick = () => navigator.geolocation.getCurrentPosition(
    (p) => { out.textContent = p.coords.latitude + ', ' + p.coords.longitude; },
    (e) => { out.textContent = 'error ' + e.code; });
  document.body.appendChild(b);
}, 700);
</script>"""
 
 
class SelfTestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        page = SITE_PAGE if self.path.startswith("/site") else CONSENT_PAGE
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
 
    def log_message(self, *args):
        pass
 
 
# ----------------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------------
def validate_config(url: str, preference: str) -> None:
    problems = []
    if not url.startswith(("http://", "https://")):
        problems.append("URL must start with http:// or https://")
    if preference not in ("auto", *BROWSERS):
        problems.append("browser preference must be auto, chrome, edge or firefox")
    if not -90 <= GEO_LATITUDE <= 90:
        problems.append("GEO_LATITUDE must be between -90 and 90")
    if not -180 <= GEO_LONGITUDE <= 180:
        problems.append("GEO_LONGITUDE must be between -180 and 180")
    if GEO_ACCURACY <= 0:
        problems.append("GEO_ACCURACY must be positive")
    if min(PAGE_TIMEOUT, ELEMENT_TIMEOUT, GEO_TIMEOUT) <= 0:
        problems.append("timeouts must be positive")
    if not isinstance(GEO_BUTTON_TEXTS, (tuple, list)):
        problems.append('GEO_BUTTON_TEXTS must be a tuple, e.g. ("Enable location",)')
    if problems:
        sys.stderr.write("Configuration error: " + "; ".join(problems) + "\n")
        sys.exit(2)
 
 
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Headless consent + geolocation workflow test")
    parser.add_argument("--url", default=URL, help="override URL")
    parser.add_argument("--browser", default=BROWSER_PREFERENCE, choices=["auto", *BROWSERS])
    parser.add_argument("--no-grant", action="store_true", help="keep geolocation denied")
    parser.add_argument("--self-test", action="store_true", help="use the built-in local page")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s", stream=sys.stderr)
 
    server = None
    url = args.url
    if args.self_test:
        global WEBSITE_HAS_GEO_BUTTON, GEO_BUTTON_SELECTOR, GEO_BUTTON_TEXTS, GEO_BUTTON_ATTRIBUTES, CONSENT_BUTTON_SELECTOR
        server = ThreadingHTTPServer(("127.0.0.1", 0), SelfTestHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"
        CONSENT_BUTTON_SELECTOR = "button.ok[name='consent'][value='1']"
        GEO_BUTTON_SELECTOR, GEO_BUTTON_ATTRIBUTES = "#enable-location", {}
        GEO_BUTTON_TEXTS = ("Enable location",)
        WEBSITE_HAS_GEO_BUTTON = True
 
    try:
        validate_config(url, args.browser)
        report = run(url, args.browser, not args.no_grant, args.self_test)
    finally:
        if server:
            server.shutdown()
            server.server_close()
 
    if REPORT_FILE:
        path = Path(__file__).resolve().with_name(REPORT_FILE)
        try:
            path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.warning("could not write %s: %s", path, exc)
    print(json.dumps(report, indent=2))  # ASCII-escaped: safe in any Windows console
    return 0 if report["status"] == "success" else 1
 
 
if __name__ == "__main__":
    sys.exit(main())
 