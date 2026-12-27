"""Uses the running Docker stack the way a new user would, restarts it, and looks again."""

import json
import subprocess
import time
from http.cookiejar import CookieJar
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener

URL = "http://127.0.0.1:8000"
browser = build_opener(HTTPCookieProcessor(CookieJar()))


def call(method, path, body=None):
    headers = {"Content-Type": "application/json"}
    request = Request(URL + path, json.dumps(body).encode(), headers, method=method)
    with browser.open(request, timeout=10) as response:
        return json.loads(response.read() or "null")


def wait_for(what, condition, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if condition():
                print("ok:", what, flush=True)
                return
        except (URLError, ConnectionError, TimeoutError):
            pass  # still starting
        time.sleep(1)
    raise SystemExit(f"Timed out: {what}")


def totals():
    return call("GET", "/api/state")["totals"]


wait_for("the server answers", lambda: call("GET", "/health"))
call("POST", "/api/signup", {"email": "smoke@example.com", "password": "only for ci"})
profile = {"name": "Danylo", "age": 29, "city": "Lviv", "job": "designer"}
facts = {"hiking": "I walk in the Carpathians about twice a month."}
call("PUT", "/api/me", {**profile, "interests": ["hiking", "coffee"], "facts": facts})
call("PUT", "/api/mode", {"mode": "autopilot"})
call("POST", "/api/start")
wait_for("it swiped, matched and wrote", lambda: totals().get("sent"))

subprocess.run(["docker", "compose", "restart", "copilot"], check=True)
before = None


def carried_on():
    global before
    state = call("GET", "/api/state")
    before = before or state["totals"]
    return state["running"] and sum(state["totals"].values()) > sum(before.values())


wait_for("after a restart it works on by itself", carried_on)
