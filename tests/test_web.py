"""Exercise the browser API with a real ReAct graph and an offline model."""

from contextlib import closing, contextmanager
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener, ProxyHandler

from langchain_core.messages import AIMessage, AIMessageChunk
from pydantic import ValidationError

from react_agent import SearchResult, parse_response
from agent.accounts import AccountStore
from agent.session import MealSessions
from test_session import SessionModel
from web_app import make_server


class WebTests(unittest.TestCase):
    def test_web_meal_then_follow_up_and_separate_kitchen(self):
        with make_server(0, MealSessions(model=SessionModel())) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            base = f"http://127.0.0.1:{server.server_port}"
            client = build_opener(ProxyHandler({}))

            def api(path, data=None, key="a"*32):
                request = Request(base + path, data=None if data is None else json.dumps(data).encode(),
                                  headers={"X-Meal-Session": key, "Content-Type": "application/json"})
                with client.open(request, timeout=5) as response:
                    return json.load(response)

            try:
                with client.open(base, timeout=5) as response:
                    self.assertIn(b"Find recipes", response.read())
                example = api("/api/kitchen")["example"]
                storage_query = ("/api/storage?food=eggs&condition=refrigerator"
                                 "&reference_date=2026-11-01&as_of_date=2026-11-16")
                matches = api(storage_query)
                self.assertIn("21", [item["id"] for item in matches["candidates"]])
                guidance = api(storage_query + "&product_id=21")
                self.assertEqual(guidance["guidance_text"], "3 - 5 Weeks")
                self.assertEqual(guidance["guidance_window"]["end"], "2026-12-06")
                sugar = api("/api/storage?food=brown%20sugar&condition=pantry")
                self.assertEqual(sugar["status"], "guidance_only")
                self.assertEqual(sugar["stage"], "opened")
                self.assertNotIn("guidance_window", sugar)
                oil = api("/api/storage?food=vegetable%20oil")
                self.assertEqual(oil["product"]["id"], "227")
                self.assertEqual(
                    [(entry["condition"], entry["stage"], entry["guidance_text"]) for entry in oil["guidance"]],
                    [("pantry", "purchase", "6 - 12 Months"), ("pantry", "opened", "3 - 5 Months"),
                     ("refrigerator", "opened", "4 Months")],
                )
                self.assertNotIn("guidance_window", oil)
                self.assertTrue(oil["source"]["archive"])
                self.assertIn("21", [item["id"] for item in api("/api/storage?food=eggs")["candidates"]])
                eggs = api("/api/storage?food=eggs&product_id=21")
                self.assertTrue(any(entry["condition"] == "refrigerator" for entry in eggs["guidance"]))
                next(lot for lot in example["pantry"] if lot["name"] == "brown sugar")["storage"] = {
                    "stage": "purchase", "condition": "pantry", "reference_date": None,
                    "stored_as_directed": True,
                }
                example["pantry"].append({
                    "name": "eggs", "quantity": 4, "unit": "count", "expires_on": None,
                    "storage": {"condition": "refrigerator", "stage": "purchase",
                                "reference_date": "2026-11-01", "stored_as_directed": True,
                                "product_id": "21"},
                })
                first = api("/api/turn", {"update": example})
                self.assertEqual(first["request"]["pantry"][-1]["storage"], example["pantry"][-1]["storage"])
                self.assertIsNone(first["request"]["pantry"][-1]["expires_on"])
                match = first["tool_trace"][0]["result"]["candidates"][0]
                self.assertEqual(match["storage_guidance"][0]["guidance_window"]["end"], "2026-12-06")
                self.assertEqual(first["result"]["recipe_ids"], ["recipenlg_68810"])
                call = first["tool_trace"][0]
                self.assertEqual(call["tool"], "search_recipes")
                self.assertEqual(call["result"]["candidates"][0]["source_url"],
                                 "www.cookbooks.com/Recipe-Details.aspx?id=260993")
                self.assertFalse(first["follow_up_processed"])
                follow = api("/api/turn", {"message": "also no eggs"})
                self.assertEqual(follow["request"]["pantry"], example["pantry"])
                self.assertTrue(follow["follow_up_processed"])
                self.assertIn("egg-free", follow["request"]["preferences"]["dietary_restrictions"])
                self.assertIsNone(api("/api/kitchen", key="b"*32)["state"]["pantry"])
                with patch.object(SessionModel, "invoke", side_effect=[
                    AIMessage(content="", tool_calls=[{"id": "search", "name": "search_recipes", "args": {}}]),
                    AIMessage(content='{"status":"no_feasible_recipe","recipe_ids":[]}'),
                ]):
                    empty = api("/api/turn", {"update": {"pantry": []}})
                self.assertEqual(empty["metrics"]["model_calls"], 2)
                self.assertEqual(empty["result"]["recipe_ids"], [])
                self.assertIn("searched catalogue", empty["result"]["message"])
                self.assertEqual(empty["result"]["status"], "no_feasible_recipe")
            finally:
                server.shutdown()
                worker.join()

    def test_stream_sends_recipe_text_before_model_finishes(self):
        finish = Event()

        class StreamingModel(SessionModel):
            def stream(self, messages):
                yield AIMessageChunk(content='{"status":"recommended","recipe_ids":["recipenlg_68810"],'
                                             '"message":"Try Glazed Carrots')
                if not finish.wait(5):
                    raise TimeoutError("Client did not receive the first chunk.")
                yield AIMessageChunk(content=' for four."}')

        with make_server(0, MealSessions(model=StreamingModel())) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            client = build_opener(ProxyHandler({}))
            url = f"http://127.0.0.1:{server.server_port}"
            headers = {"X-Meal-Session": "c" * 32, "Content-Type": "application/json"}
            try:
                with client.open(Request(url + "/api/kitchen", headers=headers), timeout=5) as response:
                    example = json.load(response)["example"]
                headers["Accept"] = "application/x-ndjson"
                request = Request(url + "/api/turn", json.dumps({"update": example}).encode(), headers)
                with client.open(request, timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(), "application/x-ndjson")
                    while True:
                        event = json.loads(response.readline())
                        if event["type"] != "progress":
                            break
                    self.assertEqual(event, {"type": "text", "data": "Try Glazed Carrots"})
                    finish.set()
                    remaining = [json.loads(line) for line in response]
                self.assertEqual(remaining[0], {"type": "text", "data": " for four."})
                self.assertEqual(remaining[1]["type"], "done")
                run = remaining[1]["data"]
                self.assertEqual(run["result"]["message"], "Try Glazed Carrots for four.")
                self.assertEqual(run["metrics"]["model_calls"], 2)
                self.assertEqual(run["tool_trace"][0]["tool"], "search_recipes")
            finally:
                finish.set()
                server.shutdown()
                worker.join()

    def test_single_match_does_not_stream_an_incorrect_date_comparison(self):
        from react_agent import run_agent

        wrong = 'Carrots expire before the eggs.'

        class StreamingModel(SessionModel):
            def stream(self, messages):
                yield AIMessageChunk(content=json.dumps({
                    'status': 'recommended', 'recipe_ids': ['recipenlg_68810'], 'message': wrong,
                }))

        request = json.loads(Path('examples/example_request_real.json').read_text(encoding='utf-8'))
        request['as_of_date'] = '2026-12-02'
        request['pantry'][0]['expires_on'] = '2027-02-11'
        request['pantry'].append({'name': 'egg', 'unit': 'count', 'quantity': 2, 'use_by_on': '2026-12-22'})
        events = []
        run = run_agent(request, model=StreamingModel(), on_event=lambda kind, data: events.append((kind, data)))
        message = run['result']['message']
        self.assertEqual(run['result']['recipe_ids'], ['recipenlg_68810'])
        self.assertIn('one feasible recipe', message)
        self.assertIn('egg has an earlier planned use-by date (2026-12-22)', message)
        self.assertNotIn(wrong, message)
        self.assertEqual([data for kind, data in events if kind == 'text'], [message])

    def test_render_without_database_does_not_create_ephemeral_accounts(self):
        with patch.dict(os.environ, {"RENDER": "true", "DATABASE_URL": "", "FRIDGE_ACCOUNT_DB": ""}):
            with make_server(0) as server:
                self.assertIsNone(server.accounts)
                self.assertTrue(server.secure_cookies)

    def test_account_fridge_survives_restart_and_is_isolated(self):
        @contextmanager
        def serve(database):
            with make_server(0, MealSessions(model=SessionModel()), account_db=database) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    yield f"http://127.0.0.1:{server.server_port}"
                finally:
                    server.shutdown()
                    worker.join()

        def browser():
            return build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

        def api(client, base, path, body=None, *, account_context="guest"):
            request = Request(base + path, None if body is None else json.dumps(body).encode(),
                              {"X-Meal-Session": "a" * 32, "X-Fridge-Account": account_context,
                               "Content-Type": "application/json"})
            with client.open(request, timeout=5) as response:
                return json.load(response), response.headers.get("Set-Cookie")

        pantry = [{"name": "eggs", "quantity": 4, "unit": "count", "expires_on": None,
                   "use_by_on": "2026-11-15",
                   "storage": {"condition": "refrigerator", "stage": "purchase", "reference_date": "2026-11-01",
                               "stored_as_directed": True, "product_id": "21"}}]
        alice_credentials = {"username": "alice", "password": "a unique test password"}
        alice = browser()
        with TemporaryDirectory() as directory:
            database = Path(directory) / "accounts.sqlite3"
            with serve(database) as base:
                _, cookie = api(alice, base, "/api/register", alice_credentials)
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Strict", cookie)
                kitchen, _ = api(alice, base, "/api/kitchen")
                alice_context = kitchen["account"]["context"]
                self.assertIsNone(kitchen["saved_pantry"])
                self.assertEqual(kitchen["pantry_revision"], 0)
                saved, _ = api(alice, base, "/api/fridge",
                               {"pantry": pantry, "pantry_revision": kitchen["pantry_revision"]},
                               account_context=alice_context)
                revision = saved["pantry_revision"]
                preview, _ = api(alice, base, "/api/cook/preview", {
                    "pantry": pantry, "as_of_date": "2026-11-16",
                    "ingredients": [{"name": "egg", "quantity": 2, "unit": "piece"}],
                }, account_context=alice_context)
                self.assertEqual(preview["lots"], [{"index": 0, "quantity": 2}])
                self.assertEqual(api(alice, base, "/api/kitchen")[0]["saved_pantry"], pantry)
                cooking = {"pantry": pantry, "usage": [{"index": 0, "quantity": 5}],
                           "as_of_date": "2026-11-16", "pantry_revision": revision}
                with self.assertRaises(HTTPError) as overdraw:
                    api(alice, base, "/api/cook", cooking, account_context=alice_context)
                self.assertEqual(overdraw.exception.code, 400)
                cooking["usage"][0]["quantity"] = 1
                cooked, _ = api(alice, base, "/api/cook", cooking, account_context=alice_context)
                # The actual amount differs from the recipe suggestion; all lot metadata is preserved.
                pantry = [{**pantry[0], "quantity": 3}]
                self.assertEqual(cooked["pantry"], pantry)
                with self.assertRaises(HTTPError) as repeated:
                    api(alice, base, "/api/cook", cooking, account_context=alice_context)
                self.assertEqual(repeated.exception.code, 409)
                guest_result, _ = api(browser(), base, "/api/cook", cooking)
                self.assertEqual(guest_result["pantry"], pantry)
                with self.assertRaises(HTTPError) as anonymous_save:
                    api(browser(), base, "/api/fridge", {"pantry": []})
                self.assertEqual(anonymous_save.exception.code, 401)

            with serve(database) as base:
                kitchen, _ = api(alice, base, "/api/kitchen")
                self.assertEqual(kitchen["saved_pantry"], pantry)
                self.assertIsNone(kitchen["state"]["pantry"])
                other_browser = browser()
                with self.assertRaises(HTTPError) as wrong_password:
                    api(other_browser, base, "/api/login", {**alice_credentials, "password": "incorrect"})
                self.assertEqual(wrong_password.exception.code, 401)
                api(other_browser, base, "/api/login", alice_credentials)
                second_kitchen, _ = api(other_browser, base, "/api/kitchen")
                self.assertEqual(second_kitchen["saved_pantry"], pantry)
                second_context = second_kitchen["account"]["context"]
                self.assertNotEqual(second_context, alice_context)
                # Both devices have the same revision after loading. The first save wins.
                current_revision = second_kitchen["pantry_revision"]
                edited_pantry = [{**pantry[0], "quantity": 2}]
                first_save, _ = api(alice, base, "/api/fridge",
                                    {"pantry": edited_pantry, "pantry_revision": current_revision},
                                    account_context=alice_context)
                conflict_body = {"pantry": [], "pantry_revision": current_revision}
                with self.assertRaises(HTTPError) as stale_device:
                    api(other_browser, base, "/api/fridge", conflict_body, account_context=second_context)
                self.assertEqual(stale_device.exception.code, 409)
                self.assertEqual(json.load(stale_device.exception)["code"], "fridge_conflict")
                latest, _ = api(other_browser, base, "/api/kitchen")
                self.assertEqual(latest["saved_pantry"], edited_pantry)
                self.assertEqual(latest["pantry_revision"], first_save["pantry_revision"])
                restored, _ = api(other_browser, base, "/api/fridge",
                                  {"pantry": pantry, "pantry_revision": latest["pantry_revision"]},
                                  account_context=second_context)
                self.assertGreater(restored["pantry_revision"], current_revision)
                with self.assertRaises(HTTPError) as stale_after_restore:
                    api(alice, base, "/api/fridge", conflict_body, account_context=alice_context)
                self.assertEqual(stale_after_restore.exception.code, 409)
                api(other_browser, base, "/api/logout", {}, account_context=second_context)
                guest, _ = api(other_browser, base, "/api/kitchen")
                self.assertIsNone(guest["account"])
                self.assertIsNone(guest["saved_pantry"])
                api(other_browser, base, "/api/register",
                    {"username": "bob", "password": "another test password"})
                bob, _ = api(other_browser, base, "/api/kitchen")
                self.assertEqual(bob["account"]["username"], "bob")
                self.assertIsNone(bob["saved_pantry"])
                with self.assertRaises(HTTPError) as stale_tab:
                    api(other_browser, base, "/api/fridge", {"pantry": pantry}, account_context=second_context)
                self.assertEqual(stale_tab.exception.code, 409)
                self.assertIsNone(api(other_browser, base, "/api/kitchen")[0]["saved_pantry"])
                self.assertEqual(api(alice, base, "/api/kitchen")[0]["saved_pantry"], pantry)
                request_state = {"pantry": pantry, "servings": 1, "as_of_date": "2026-11-16",
                                 "preferences": {"dietary_restrictions": [], "likes": []}}
                api(alice, base, "/api/turn", {"update": request_state}, account_context=alice_context)
                lookup, _ = api(alice, base, "/api/kitchen")
                revision = lookup["pantry_revision"]
                edits = AIMessage(content='{"inventory_updates":[{"op":"add","name":"tofu","quantity":300,"unit":"g"}]}')
                with patch.object(SessionModel, "invoke", return_value=edits):
                    proposal, _ = api(alice, base, "/api/turn", {"message": "Add 300 g of tofu to my fridge"},
                                      account_context=alice_context)
                    token = proposal["inventory_preview"]["id"]
                    self.assertEqual(proposal["request"]["pantry"], pantry)
                    self.assertEqual(api(alice, base, "/api/kitchen")[0]["saved_pantry"], pantry)
                    cancelled, _ = api(alice, base, "/api/inventory/confirm",
                                       {"id": token, "accept": False, "pantry_revision": revision},
                                       account_context=alice_context)
                    self.assertEqual(cancelled["request"]["pantry"], pantry)
                    proposal, _ = api(alice, base, "/api/turn", {"message": "Add 300 g of tofu to my fridge"},
                                      account_context=alice_context)
                token = proposal["inventory_preview"]["id"]
                confirmation = {"id": token, "accept": True, "pantry_revision": revision}
                with self.assertRaises(HTTPError) as different_account:
                    api(other_browser, base, "/api/inventory/confirm", confirmation,
                        account_context=bob["account"]["context"])
                self.assertEqual(different_account.exception.code, 409)
                confirmed, _ = api(alice, base, "/api/inventory/confirm", confirmation, account_context=alice_context)
                self.assertEqual(confirmed["metrics"]["model_calls"], 0)
                self.assertTrue(confirmed["inventory_applied"])
                self.assertEqual(api(alice, base, "/api/kitchen")[0]["saved_pantry"][-1]["quantity"], 300)
                with self.assertRaises(HTTPError) as replay:
                    api(alice, base, "/api/inventory/confirm", confirmation, account_context=alice_context)
                self.assertEqual(replay.exception.code, 409)
                api(alice, base, "/api/fridge", {"pantry": [], "pantry_revision": confirmed["pantry_revision"]},
                    account_context=alice_context)
                self.assertEqual(api(alice, base, "/api/kitchen")[0]["saved_pantry"], [])

    def test_accounts_migrate_existing_sqlite_fridge(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "legacy.sqlite3"
            store = AccountStore(database)
            token = store.sign_in("legacy", "a legacy test password", create=True)
            pantry = [{"name": "tofu", "quantity": 300, "unit": "g", "expires_on": None}]
            store.save_pantry(token, pantry, expected_revision=0)
            # Reconstruct the previous schema in this disposable test database.
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("ALTER TABLE users DROP COLUMN pantry_revision")
            upgraded = AccountStore(database)
            user = upgraded.user(token)
            self.assertEqual(json.loads(user["pantry"]), pantry)
            self.assertEqual(user["pantry_revision"], 0)
            self.assertEqual(upgraded.save_pantry(token, pantry, expected_revision=0), 1)

    def test_no_match_fallback_is_limited_to_missing_message(self):
        answer = {"status": "no_feasible_recipe", "recipe_ids": []}
        for status, fields in [
            ("error", {}), ("no_match", {"status": "recommended"}),
            ("no_match", {"recipe_ids": ["unknown"]}), ("no_match", {"message": ""}),
        ]:
            with self.subTest(status=status, fields=fields), self.assertRaises(ValidationError):
                parse_response({
                    "messages": [AIMessage(content=json.dumps({**answer, **fields}))],
                    "search_result": SearchResult(status=status, candidates=[], error_code=None),
                })
