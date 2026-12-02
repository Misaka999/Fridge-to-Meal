"""Local browser entry point for the Fridge-to-Meal ReAct agent."""

import argparse
import errno
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
from urllib.parse import parse_qs, urlsplit

from agent.accounts import AccountError, AccountStore, SESSION_SECONDS, session_digest
from agent.session import MealSessions
from agent.tools.cooking import deduct_usage, suggested_usage
from agent.tools.recipe_search import RESTRICTIONS, UNITS

ROOT = Path(__file__).resolve().parent
STREAM_TYPE = "application/x-ndjson"
LOGIN_COOKIE = "fridge_login"
ACCOUNT_ROUTES = {"/api/register", "/api/login", "/api/logout", "/api/fridge"}
COOK_ROUTES = {"/api/cook/preview", "/api/cook"}
INVENTORY_CONFIRM = "/api/inventory/confirm"
TURN_ERROR = "The agent could not complete this turn. Check the server logs and try again."
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


class MealServer(ThreadingHTTPServer):
    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows SO_REUSEADDR can let multiple dev servers receive traffic on this port.
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class MealHandler(BaseHTTPRequestHandler):
    def respond(self, status, body, mime="application/json", *, cookie=None):
        if mime == "application/json":
            body = json.dumps(body, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def login_token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(LOGIN_COOKIE)
        except CookieError:
            return None
        if cookie and re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie.value):
            return cookie.value
        return None

    def login_cookie(self, token, age):
        secure = "; Secure" if self.server.secure_cookies else ""
        return f"{LOGIN_COOKIE}={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"

    def account_post(self, data):
        token = self.login_token()
        if self.server.accounts is None:
            return self.respond(503, {"error": "Accounts are unavailable until the server database is configured."})
        try:
            if self.path in {"/api/fridge", "/api/logout"} and not self.check_account_context(token):
                return
            if self.path == "/api/fridge" and data.keys() in ({"pantry", "pantry_revision"}, {"pantry"}):
                revision = self.server.accounts.save_pantry(token, data["pantry"],
                                                           expected_revision=data.get("pantry_revision"))
                return self.respond(200, {"saved": True, "pantry_revision": revision})
            if self.path == "/api/logout" and not data:
                self.server.accounts.sign_out(token)
                return self.respond(200, {}, cookie=self.login_cookie("", 0))
            if self.path in {"/api/register", "/api/login"} and data.keys() == {"username", "password"}:
                new_token = self.server.accounts.sign_in(**data, create=self.path == "/api/register")
                self.server.accounts.sign_out(token)
                return self.respond(200, {}, cookie=self.login_cookie(new_token, SESSION_SECONDS))
            return self.respond(400, {"error": "Invalid account request."})
        except AccountError as exc:
            return self.respond(exc.status, {"error": str(exc), "code": exc.code})

    def cook_post(self, data):
        token = self.login_token()
        if not self.check_account_context(token):
            return
        try:
            if self.path == "/api/cook/preview" and data.keys() == {"pantry", "ingredients", "as_of_date"}:
                return self.respond(200, {"lots": suggested_usage(**data)})
            if self.path != "/api/cook" or data.keys() != {"pantry", "usage", "as_of_date", "pantry_revision"}:
                raise ValueError("Invalid cooking request.")
            expected = data.pop("pantry_revision")
            pantry = deduct_usage(**data)
            revision = self.server.accounts.save_pantry(token, pantry, expected_revision=expected) if token else None
            return self.respond(200, {"pantry": pantry, "pantry_revision": revision})
        except AccountError as exc:
            return self.respond(exc.status, {"error": str(exc), "code": exc.code})
        except ValueError as exc:
            return self.respond(400, {"error": str(exc)})

    def confirm_inventory(self, data):
        if (data.keys() != {"id", "accept", "pantry_revision"} or
                not isinstance(data["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", data["id"]) or
                type(data["accept"]) is not bool):
            return self.respond(400, {"error": "Invalid fridge confirmation."})
        token = self.login_token()
        if not self.check_account_context(token):
            return
        key = self.session(token)
        if not key:
            return

        def save(pantry):
            return self.server.accounts.save_pantry(token, pantry, expected_revision=data["pantry_revision"])

        try:
            run = self.server.sessions.confirm_inventory(key, data["id"], data["accept"], save=save if token else None)
        except AccountError as exc:
            return self.respond(exc.status, {"error": str(exc), "code": exc.code})
        except ValueError as exc:
            return self.respond(409, {"error": str(exc)})
        return self.respond(200, run)

    def check_account_context(self, token):
        expected = session_digest("page:" + token).hex() if token else "guest"
        try:
            user = self.server.accounts.user(token) if token and self.server.accounts else None
        except AccountError as exc:
            self.respond(exc.status, {"error": str(exc)})
            return False
        if token and user is None:
            self.respond(401, {"error": "Your login has expired. Reload the page to sign in again."})
            return False
        if self.headers.get("X-Fridge-Account", "guest") != expected:
            self.respond(409, {"error": "Your login changed in another tab. Reload the page to continue."})
            return False
        return True

    def session(self, token):
        key = self.headers.get("X-Meal-Session", "")
        if not re.fullmatch(r"[a-f0-9]{32}", key):
            self.respond(400, {"error": "Reload the page to start a kitchen session."})
            return None
        return session_digest(token).hex() + ":" + key if token else key

    def do_GET(self):
        if self.path.startswith("/api/storage?"):
            from agent.tools.foodkeeper import lookup_storage
            fields = parse_qs(urlsplit(self.path).query)
            parameters = {key: fields[key][0] for key in
                          ("food", "condition", "reference_date", "as_of_date", "product_id") if key in fields}
            if "food" not in parameters:
                return self.respond(400, {"error": "Enter the ingredient name."})
            try:
                result = lookup_storage(**parameters, stage="purchase", stored_as_directed=True,
                                        allow_general_guidance=True, all_conditions="condition" not in parameters)
            except (ValueError, OverflowError):
                return self.respond(400, {"error": "Enter dates within the supported calendar range."})
            return self.respond(200, result)
        if self.path in ASSETS:
            name, mime = ASSETS[self.path]
            self.respond(200, (ROOT / "web" / name).read_bytes(), mime)
        elif self.path == "/api/kitchen":
            token = self.login_token()
            try:
                user = self.server.accounts.user(token) if self.server.accounts else None
            except AccountError as exc:
                return self.respond(exc.status, {"error": str(exc)})
            key = self.session(token if user else None)
            if key:
                self.respond(200, {
                    "account": ({"username": user["username"], "context": session_digest("page:" + token).hex()}
                                if user else None),
                    "accounts_enabled": self.server.accounts is not None,
                    "pantry_revision": user["pantry_revision"] if user else None,
                    "saved_pantry": json.loads(user["pantry"]) if user and user["pantry"] is not None else None,
                    "state": self.server.sessions.get_state(key),
                    "example": json.loads((ROOT / "examples/example_request_real.json").read_text()),
                    "units": list(UNITS), "unit_conversions": UNITS, "restrictions": list(RESTRICTIONS),
                    "catalogue": self.server.catalogue,
                }, cookie=self.login_cookie("", 0) if token and not user else None)
        else:
            self.respond(404, {"error": "Page not found."})

    def do_POST(self):
        writes = ACCOUNT_ROUTES | COOK_ROUTES | {INVENTORY_CONFIRM}
        if self.path not in writes and self.path != "/api/turn":
            return self.respond(404, {"error": "Page not found."})
        if self.path in writes and (self.headers.get_content_type() != "application/json"
                                    or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            return self.respond(403, {"error": "Open the kitchen page to manage your account."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 100_000:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError()
            if self.path in ACCOUNT_ROUTES:
                return self.account_post(data)
            if self.path in COOK_ROUTES:
                return self.cook_post(data)
            if self.path == INVENTORY_CONFIRM:
                return self.confirm_inventory(data)
            if set(data) not in ({"message"}, {"update"}, {"recipe_id"}):
                raise ValueError()
            if "message" in data and (not isinstance(data["message"], str) or not data["message"].strip()):
                raise ValueError()
            if "update" in data and not isinstance(data["update"], dict):
                raise ValueError()
            if "recipe_id" in data and (not isinstance(data["recipe_id"],str) or not data["recipe_id"].strip()):
                raise ValueError()
        except (ValueError, UnicodeError):
            return self.respond(400, {"error": "Enter a meal request or a follow-up message."})
        token = self.login_token()
        if not self.check_account_context(token):
            return
        key = self.session(token)
        if not key:
            return
        if self.headers.get("Accept") == STREAM_TYPE:
            return self.stream_turn(key, data)
        try:
            run = self.server.sessions.run_turn(key, confirm_inventory_edits=True, **data)
        except Exception as exc:
            self.log_error("Meal turn failed (%s)", type(exc).__name__)
            return self.respond(502, {"error": TURN_ERROR,
                                      "state": self.server.sessions.get_state(key)})
        self.respond(200, run)


    def stream_turn(self, key, data):
        self.send_response(200)
        self.send_header("Content-Type", STREAM_TYPE + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def send(kind, value):
            event = json.dumps({"type": kind, "data": value}, allow_nan=False, ensure_ascii=False)
            self.wfile.write((event + "\n").encode("utf-8"))
            self.wfile.flush()

        try:
            send("progress", "Checking your meal request…")
            try:
                run = self.server.sessions.run_turn(key, on_event=send, confirm_inventory_edits=True, **data)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as exc:
                self.log_error("Meal turn failed (%s)", type(exc).__name__)
                send("error", TURN_ERROR)
            else:
                send("done", run)
        except (BrokenPipeError, ConnectionResetError):
            return


def make_server(port, sessions=None, *, host="127.0.0.1", recipe_source="reviewed",
                account_db=None, database_url=None):
    if recipe_source not in {"reviewed", "full"}:
        raise ValueError("Choose reviewed or full recipe search.")
    if recipe_source == "full":
        from agent.tools.full_catalogue import catalogue_info, full_search_recipes, read_source_recipe
        catalogue = catalogue_info()
        if sessions is None:
            sessions = MealSessions(search=full_search_recipes,recipe_reader=read_source_recipe,adapt_recipes=True)
    else:
        catalogue = {"mode": "reviewed", "description": "Uses the original three-recipe catalogue."}
    on_render = os.environ.get("RENDER", "").lower() in {"true", "1"}
    if account_db is None and database_url is None:
        database_url = os.environ.get("DATABASE_URL") or None
        account_db = os.environ.get("FRIDGE_ACCOUNT_DB") or None
    if account_db is None and database_url is None and not on_render:
        account_db = ROOT / "data/fridge_accounts.sqlite3"
    accounts = AccountStore(account_db, database_url=database_url) if account_db or database_url else None
    server = MealServer((host, port), MealHandler)
    server.accounts = accounts
    server.secure_cookies = on_render or os.environ.get("FRIDGE_SECURE_COOKIES", "").lower() in {"true", "1"}
    server.sessions = sessions if sessions is not None else MealSessions()
    server.catalogue = catalogue
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "8765"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--recipe-source", choices=["full", "reviewed"], default="reviewed",
                        help="Full local RecipeNLG index, or the historical three-recipe catalogue.")
    args = parser.parse_args()
    try:
        server = make_server(args.port, host=args.host, recipe_source=args.recipe_source)
    except AccountError as exc:
        raise SystemExit(str(exc)) from None
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE and getattr(exc, "winerror", None) != 10048:
            raise
        raise SystemExit(
            f"Port {args.port} is already in use. If Fridge to Meal is already running, "
            f"open http://{args.host}:{args.port}/. To start another instance, "
            "choose a free port with --port (for example, --port 8766)."
        ) from None
    with server:
        print(f"Fridge to Meal: http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
