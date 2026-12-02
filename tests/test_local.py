import json
import os
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch
from agent.tools import recipe_search as tools
from agent.tools.recipe_search import check_recipe,load_recipes,prioritize_recipes,search_recipes,validate_request,make_tool_registry
from eval.grading import grade
from eval.evaluate import load_tasks,reliability,run_one
ROOT=Path(__file__).resolve().parents[1]
TASKS=load_tasks(ROOT/'tests/fixtures/tasks_yangyang.jsonl')


def search(request,recipes=None):
    return search_recipes(**{k:request[k] for k in ('pantry','servings','preferences','as_of_date')},recipes=recipes)


class TestLocal(unittest.TestCase):
    def setUp(self):
        fixture=Path(__file__).resolve().parents[1]/"tests/fixtures/recipes.json"
        patcher=patch.dict(os.environ,{"FRIDGE_RECIPE_FILE":str(fixture)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_manual_references_against_tools(self):
        for task in TASKS:
            with self.subTest(task=task['id']):
                req,expected=task['request'],task['expected']
                issue=validate_request(req)
                if expected['status']=='needs_clarification':
                    if issue:
                        self.assertEqual(issue['status'],'needs_clarification')
                    else:
                        self.assertEqual(search(req)['error_code'],'INPUT_INCOMPLETE')
                    continue
                self.assertIsNone(issue)
                result=search(req)
                actual={r['recipe_id'] for r in result['candidates']}
                self.assertEqual(actual,set(expected['allowed_recipe_ids']))
                self.assertEqual(result['status'],'found' if actual else 'no_match')
                if expected.get('top_recipe_ids'):
                    self.assertIn(prioritize_recipes(req,list(actual))[0],expected['top_recipe_ids'])

    def test_exact_interface_example(self):
        req=json.loads((ROOT/'tests/fixtures/example_request.json').read_text())
        result=search(req)
        self.assertEqual(result['status'],'found')
        self.assertIsNone(result['error_code'])
        r=result['candidates'][0]
        self.assertEqual(r['recipe_id'],'r_spinach_tofu_01')
        self.assertEqual([x['quantity'] for x in r['ingredients']],[150,250,15])
        req['servings']=1
        self.assertEqual([x['quantity'] for x in search(req)['candidates'][0]['ingredients']],[75,125,7.5])

    def test_condiment_mass_volume_conversion_and_pantry_units(self):
        from agent.tools.cooking import suggested_usage

        pantry = [{'name': name, 'unit': unit, 'quantity': quantity} for name, unit, quantity in [
            ('carrots', 'lb', 1), ('vegetable oil', 'ml', 20),
            ('brown sugar', 'g', 30), ('table salt', 'g', 5),
        ]]
        amounts = [('carrot', 'g', 226.796185), ('oil', 'ml', 14.786765),
                   ('brown sugar', 'ml', 14.786765), ('salt', 'ml', 0.616115)]
        recipe = {'id': 'glazed', 'title': 'Glazed Carrots', 'servings': 2, 'steps': [],
                  'ingredients': [{'name': name, 'unit': unit, 'quantity': quantity}
                                  for name, unit, quantity in amounts]}
        request = {'pantry': pantry, 'servings': 2, 'as_of_date': '2026-11-16',
                   'preferences': {'dietary_restrictions': [], 'likes': []}}
        result = search(request, recipes=[recipe])
        self.assertEqual(result['status'], 'found')
        ingredients = result['candidates'][0]['ingredients']
        self.assertEqual([item['display_amount'] for item in ingredients], [
            '0.5 lb', '14.8 ml (≈ 3 tsp)', '≈ 13.8 g (≈ 3 tsp)', '≈ 0.75 g (≈ 0.125 tsp)',
        ])
        lots = suggested_usage(pantry, ingredients, request['as_of_date'])
        self.assertAlmostEqual(lots[2]['quantity'], 13.75, places=5)
        self.assertAlmostEqual(lots[3]['quantity'], .75, places=5)
        self.assertNotIn('teaspoons_per_unit', lots[0])
        for lot, teaspoons in zip(lots[1:], (3, 3, .125)):
            self.assertAlmostEqual(lot['quantity'] * lot['teaspoons_per_unit'], teaspoons, places=6)
        pantry[2]['quantity'] = 10
        self.assertFalse(check_recipe(request, 'glazed', [recipe])['feasible'])
        self.assertIsNone(tools.ingredient_conversion('flour', 'g', 'tsp'))

    def test_ingredient_measures_keep_forms_distinct_and_allow_other_recipes(self):
        from agent.tools.cooking import suggested_usage

        for name, measure in tools.INGREDIENT_MEASURES.items():
            with self.subTest(measure=name):
                self.assertEqual(tools.normalize_name(name), name)
                self.assertTrue(measure['form'])
                self.assertTrue(measure['source'].startswith('https://'))
                self.assertEqual(tools.UNITS[measure['unit']][0], 'ml')
                self.assertGreater(measure['volume'], 0)
                self.assertGreater(measure['grams'], 0)
        self.assertAlmostEqual(tools.ingredient_conversion('pepper', 'tsp', 'g'), 2.3)
        self.assertAlmostEqual(tools.ingredient_conversion('black peppercorns', 'tsp', 'g'), 2.9)
        stock = [{'name': 'garlic powder', 'quantity': 4, 'unit': 'g'},
                 {'name': 'cumin', 'quantity': 8, 'unit': 'g'}]
        request = {'pantry': stock, 'servings': 1, 'as_of_date': '2026-11-16',
                   'preferences': {'dietary_restrictions': [], 'likes': []}}
        recipe = {'id': 'known', 'title': 'Garlic seasoning', 'servings': 1, 'steps': [],
                  'ingredients': [{'name': 'garlic powder', 'unit': 'ml', 'quantity': tools.UNITS['tsp'][1]}]}
        unconfirmed = {**recipe, 'id': 'unknown', 'ingredients': [{**recipe['ingredients'][0], 'name': 'cumin'}]}
        candidates = search(request, recipes=[unconfirmed, recipe])['candidates']
        self.assertEqual([candidate['recipe_id'] for candidate in candidates], ['known'])
        self.assertEqual(candidates[0]['ingredients'][0]['display_amount'], '≈ 3 g (≈ 1 tsp)')
        self.assertAlmostEqual(suggested_usage(stock, candidates[0]['ingredients'], request['as_of_date'])[0]['quantity'], 3, places=5)
        result = search(request, recipes=[unconfirmed])
        self.assertEqual(result['error_code'], 'INPUT_INCOMPLETE')
        self.assertEqual(set(result['conversion_details']), {'cumin'})

    def test_planned_use_by_ranks_without_expiring_ingredients(self):
        pantry = [
            {'name': 'carrot', 'quantity': 100, 'unit': 'g', 'use_by_on': '2026-11-15'},
            {'name': 'tofu', 'quantity': 100, 'unit': 'g', 'expires_on': '2026-11-17',
             'use_by_on': '2026-11-14'},
            {'name': 'spinach', 'quantity': 100, 'unit': 'g', 'use_by_on': '2026-11-17'},
            {'name': 'potato', 'quantity': 100, 'unit': 'g', 'expires_on': '2026-11-15',
             'use_by_on': '2026-11-20'},
        ]
        recipes = [
            {'id': lot['name'], 'title': lot['name'], 'servings': 1, 'steps': [],
             'ingredients': [{'name': lot['name'], 'unit': 'g', 'quantity': 50}]}
            for lot in reversed(pantry)
        ]
        request = {'pantry': pantry, 'servings': 1, 'as_of_date': '2026-11-16',
                   'preferences': {'dietary_restrictions': [], 'likes': ['spinach']}}
        result = search(request, recipes=recipes)
        self.assertEqual([recipe['recipe_id'] for recipe in result['candidates']], ['carrot', 'tofu', 'spinach'])
        pantry[0]['use_by_on'] = '2026-11-31'
        self.assertEqual(validate_request(request)['missing_field'], 'pantry.use_by_on')

    def test_null_fields_clarify_not_no_match(self):
        req=deepcopy(TASKS[1]['request']);req['servings']=None
        self.assertEqual(validate_request(req)['status'],'needs_clarification')
        result=search(req)
        self.assertEqual(result['error_code'],'INPUT_INCOMPLETE')
        self.assertNotEqual(result['status'],'no_match')

    def test_exception_is_tool_failure_not_no_match(self):
        with patch.object(tools,'load_recipes',side_effect=OSError('fixture read failure')):
            result=search(TASKS[1]['request'])
        self.assertEqual(result,{'status':'error','candidates':[],'error_code':'RECIPE_SEARCH_FAILED'})

    def test_grader_rejects_invalid_ids_duplicates_and_wrong_status(self):
        e=TASKS[0]['expected']
        good={'status':'recommended','recipe_ids':['R01'],'message':'Recipe with amounts and steps.'}
        self.assertTrue(grade(good,e)['passed'])
        for ids in [['R01','R01'],['unknown'],[]]:
            self.assertFalse(grade({**good,'recipe_ids':ids},e)['passed'])
        self.assertFalse(grade({**good,'status':'needs_clarification'},e)['passed'])

    def test_state_isolation_and_inventory_cannot_be_invented(self):
        request=deepcopy(TASKS[1]['request']);before=deepcopy(request)
        funcs,_=make_tool_registry(request,{'recipes':load_recipes()})
        supplied={k:deepcopy(request[k]) for k in ('pantry','servings','preferences','as_of_date')}
        self.assertEqual(funcs['search_recipes'](**supplied)['status'],'found')
        supplied['pantry'][0]['quantity']=9999
        self.assertEqual(funcs['search_recipes'](**supplied)['error_code'],'REQUEST_STATE_MISMATCH')
        self.assertEqual(request,before)

    def test_reliability(self):
        tasks=[{'id':'A'},{'id':'B'},{'id':'C'}]
        rows=[{'task_id':key,'passed':x} for key,vals in
              [('A',[True,False,True]),('B',[True]*3),('C',[False]*3)] for x in vals]
        result=reliability(rows,tasks,3)
        self.assertAlmostEqual(result['pass@3'],2/3)
        self.assertAlmostEqual(result['pass^3'],1/3)
        self.assertEqual(result['flipping_tasks'],['A'])

    def test_runner_inputs_are_copied(self):
        def changes(request,context):
            request['pantry'].clear();context['recipes'].clear()
            return {'answer':{},'metrics':{},'trace':[]}
        request=deepcopy(TASKS[0]['request']);context={'recipes':load_recipes()}
        run_one(changes,request,context)
        self.assertTrue(request['pantry']);self.assertTrue(context['recipes'])

if __name__=='__main__':unittest.main()
