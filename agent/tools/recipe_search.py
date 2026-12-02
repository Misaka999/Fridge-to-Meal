"""Week 6 tools aligned with interface_alignment.md. No inventory writes."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import json
import os
import sys

from .ingredient_names import normalize_name

ROOT = Path(__file__).resolve().parents[2]
UNITS = {'g':('g',1), 'gram':('g',1), 'grams':('g',1), 'kg':('g',1000),
         'ml':('ml',1), 'l':('ml',1000), 'count':('count',1),
         'piece':('count',1), 'pieces':('count',1),
         'lb':('g',453.59237), 'oz':('g',28.349523125),
         'cup':('ml',236.5882365), 'cups':('ml',236.5882365),
         'tbsp':('ml',14.78676478125), 'tsp':('ml',4.92892159375)}
# Source-backed estimates keyed by the same canonical names used in the pantry.
INGREDIENT_MEASURES = json.loads((ROOT / 'data/ingredient_measures.json').read_text(encoding='utf-8'))


def ingredient_conversion(name, from_unit, to_unit):
    """Return a quantity multiplier, or None if the dimensions cannot be compared."""
    source, source_size = UNITS[from_unit]
    target, target_size = UNITS[to_unit]
    if source == target:
        return source_size / target_size
    measure = INGREDIENT_MEASURES.get(name)
    if measure is None or {source, target} != {'g', 'ml'}:
        return None
    density = measure['grams'] / (measure['volume'] * UNITS[measure['unit']][1])
    return source_size / target_size * (density if source == 'ml' else 1 / density)


def seasoning_teaspoons_per_unit(name, unit):
    if name in INGREDIENT_MEASURES:
        return ingredient_conversion(name, unit, 'tsp')
    return None


def ingredient_display_amount(request, item):
    """Prefer an available lot's entered unit and add a kitchen measure for seasonings."""
    name, quantity, unit = item['name'], item['quantity'], item['unit']
    available_units = dict.fromkeys(
        lot['unit'] for lot in request['pantry']
        if name != 'water' and normalize_name(lot['name']) == name and lot['quantity'] > 0
        and (not lot.get('expires_on') or lot['expires_on'] >= request['as_of_date'])
    )
    preferred_units = sorted(available_units, key=lambda candidate: UNITS[candidate][0] != UNITS[unit][0])
    for preferred in preferred_units:
        factor = ingredient_conversion(name, unit, preferred)
        if factor is not None:
            mass_volume = UNITS[unit][0] != UNITS[preferred][0]
            label = f"{'≈ ' if mass_volume else ''}{quantity * factor:.3g} {preferred}"
            break
    else:
        preferred = unit
        label = f'{quantity:.3g} {unit}'
    if preferred != 'tsp':
        factor = seasoning_teaspoons_per_unit(name, unit)
        if factor is not None:
            label += f' (≈ {quantity * factor:.3g} tsp)'
    return label


RESTRICTIONS = {
    'vegetarian': {'chicken','beef','pork','fish'},
    'vegan': {'egg','chicken','beef','pork','fish','milk','cheese','butter'},
    'egg-free': {'egg'}, 'peanut-free': {'peanut'},
    'dairy-free': {'milk','cheese','butter'}, 'soy-free': {'tofu','soy sauce'},
}


def load_recipes(request=None, recipe_file=None, *, full_index=False):
    configured=None if full_index else recipe_file or os.environ.get('FRIDGE_RECIPE_FILE')
    if not configured:
        from .recipenlg_store import matching_reviewed_records, retrieve
        if request is None:
            raise ValueError('CSV retrieval requires a request. Old fixture evaluations require an explicit FRIDGE_RECIPE_FILE.')
        raw = [] if validate_request(request) else (retrieve(request,limit=24,prefer_titles=True) if full_index else retrieve(request))
        expanded_path=ROOT/'data/recipes_expanded.json'
        reviewed_path=expanded_path if expanded_path.exists() else ROOT/'data/recipes_recipenlg.json'
        reviewed = json.loads(reviewed_path.read_text(encoding='utf-8')) if reviewed_path.exists() else []
        reviewed = matching_reviewed_records(reviewed)
        # Keep all reviewed records for strict matching; do not pre-filter the baseline.
        ids = {r['id'] for r in reviewed}
        from .recipe_parser import parse_recipe
        candidates=[]
        for record in raw:
            if record['id'] in ids:
                continue
            parsed=parse_recipe(record)
            if parsed['status']=='parsed':
                candidates.append(parsed['recipe'])
            else:
                record=deepcopy(record)
                record['parse_issue']=parsed['reason']
                candidates.append(record)
        return reviewed + candidates
    path=Path(configured).expanduser()
    recipes=json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(recipes,list) or not recipes:
        raise ValueError('Recipe collection must be a nonempty list.')
    return recipes


def clarification(message, field):
    return {'status':'needs_clarification', 'recipe_ids':[], 'message':message,
            'missing_field':field}


def validate_request(request):
    """Helper for ReAct BEFORE search. Return clarification or None."""
    if not isinstance(request, dict):
        return clarification('Provide a structured request.', 'request')
    if type(request.get('servings')) is not int or request['servings'] <= 0:
        return clarification('How many servings are needed?', 'servings')
    if not isinstance(request.get('pantry'), list):
        return clarification('Provide the pantry list; [] means empty.', 'pantry')
    prefs = request.get('preferences')
    if not isinstance(prefs, dict):
        return clarification('Provide dietary_restrictions and likes arrays.', 'preferences')
    for field in ('dietary_restrictions','likes'):
        if not isinstance(prefs.get(field), list) or any(not isinstance(x,str) for x in prefs[field]):
            return clarification(f'Provide preferences.{field} as a string array.', f'preferences.{field}')
    if any(x not in RESTRICTIONS for x in prefs['dietary_restrictions']):
        return clarification('This prototype does not support one of the restrictions; clarify it.',
                             'preferences.dietary_restrictions')
    try:
        date.fromisoformat(request['as_of_date'])
    except (KeyError,TypeError,ValueError):
        return clarification('Provide a valid as_of_date in YYYY-MM-DD format.', 'as_of_date')
    return validate_pantry(request['pantry'])


def validate_pantry(pantry):
    """Validate a complete pantry for both inventory writes and recipe search."""
    if not isinstance(pantry, list):
        return clarification('Provide the pantry list; [] means empty.', 'pantry')
    for item in pantry:
        if not isinstance(item,dict) or not isinstance(item.get('name'),str) or not item['name'].strip():
            return clarification('Provide an ingredient name.', 'pantry.name')
        q = item.get('quantity')
        if type(q) not in (int,float) or not 0 <= q <= sys.float_info.max:
            return clarification(f"What quantity of {item['name']} is available?", 'pantry.quantity')
        if not isinstance(item.get('unit'), str) or item['unit'] not in UNITS:
            return clarification(f"Provide a supported unit for {item['name']}; do not assume cups-to-grams.", 'pantry.unit')
        for field, label in (("expires_on", "expiry date"), ("use_by_on", "planned use-by date")):
            value = item.get(field)
            if value is None:
                continue
            try:
                if date.fromisoformat(value).isoformat() == value:
                    continue
            except (TypeError, ValueError):
                pass
            return clarification(f"Enter a valid {label} in YYYY-MM-DD format.", f"pantry.{field}")
    return None


def get_pantry(request):
    return deepcopy(request['pantry'])


def check_recipe(request, recipe_id, recipes=None):
    """Internal diagnostic helper; search_recipes applies it before returning candidates."""
    issue = validate_request(request)
    if issue:
        return issue
    recipes = load_recipes(request) if recipes is None else recipes
    recipe = next((r for r in recipes if r['id']==recipe_id), None)
    if recipe is None:
        return {'status':'error','error_code':'UNKNOWN_RECIPE'}
    if recipe.get('quantity_verified') is False:
        return {'recipe_id':recipe_id, 'feasible':False, 'unverified':True}
    stock, banned, units_by_name = {}, set(), {}
    for item in request['pantry']:
        name = normalize_name(item['name'])
        if item.get('expires_on') and item['expires_on'] < request['as_of_date']:
            continue
        unit,factor = UNITS[item['unit']]
        stock[(name,unit)] = stock.get((name,unit),0) + item['quantity']*factor
        if item['quantity']>0:
            units_by_name.setdefault(name,set()).add(unit)
    for restriction in request['preferences']['dietary_restrictions']:
        banned.update(RESTRICTIONS[restriction])
    amounts,missing,insufficient,conflicts,conversion,unknown_diet = [],[],[],[],[],[]
    if recipe.get('source')=='RecipeNLG/Gathered':
        flags=recipe.get('dietary_compatibility',{})
        for restriction in request['preferences']['dietary_restrictions']:
            if flags.get(restriction) is False:
                conflicts.append(restriction)
            elif flags.get(restriction) is not True:
                unknown_diet.append(restriction)
    from .dietary import preparation_conflicts
    conflicts.extend(x['restriction'] for x in preparation_conflicts(recipe.get('steps',[]),request['preferences']['dietary_restrictions']))
    for item in recipe['ingredients']:
        name,unit = item['name'],item['unit']
        exact_needed=item['quantity']*request['servings']/recipe['servings']
        needed = round(exact_needed,6)
        amounts.append({'name':name,'quantity':needed,'unit':unit})
        if name == 'water':
            continue
        if name in banned:
            conflicts.append(name)
        available = 0
        for inventory_unit in units_by_name.get(name, ()):
            factor = ingredient_conversion(name, inventory_unit, unit)
            if factor is not None:
                available += stock[(name, inventory_unit)] * factor
        if available<=0:
            if name in units_by_name and unit not in units_by_name[name]:
                conversion.append(name)
            else:
                missing.append(name)
        elif available+1e-9<exact_needed:
            insufficient.append(name)
    return {'recipe_id':recipe_id,'feasible':not (missing or insufficient or conflicts or conversion or unknown_diet),
            'missing_ingredients':missing,'insufficient_quantities':insufficient,
            'dietary_conflicts':conflicts,'unknown_dietary_checks':unknown_diet,'unknown_conversions':conversion,
            'scaled_ingredients':amounts}


UNDATED_PRIORITY = ("9999-12-31", 3)


def lot_date_priority(item):
    """Use the real expiry if available, otherwise sort by the reminder date."""
    if expiry := item.get('expires_on'):
        return expiry, 0
    if reminder := item.get('use_by_on'):
        return reminder, 1
    return UNDATED_PRIORITY


def pantry_date_priorities(request):
    priorities = {}
    for item in request['pantry']:
        expiry = item.get('expires_on')
        if item['quantity'] <= 0 or (expiry and expiry < request['as_of_date']):
            continue
        priority = lot_date_priority(item)
        if priority != UNDATED_PRIORITY:
            name = normalize_name(item['name'])
            priorities[name] = min(priorities.get(name, UNDATED_PRIORITY), priority)
    return priorities


def prioritize_recipes(request, recipe_ids, recipes=None, quality_priority=None):
    recipes = load_recipes(request) if recipes is None else recipes
    priorities = pantry_date_priorities(request)
    for name,value in (quality_priority or {}).items():
        priorities.setdefault(name, (value, 2))
    likes={normalize_name(x) for x in request['preferences']['likes']}
    ranked=[]
    for rid in recipe_ids:
        check=check_recipe(request,rid,recipes)
        if not check.get('feasible'):
            continue
        names = {x['name'] for x in check['scaled_ingredients']} - {'water'}
        earliest = min((priorities.get(name, UNDATED_PRIORITY) for name in names), default=UNDATED_PRIORITY)
        main_names = names - {'oil', 'salt', 'soy sauce'}
        ranked.append((earliest, -len(main_names & likes), rid))
    return [rid for _,_,rid in sorted(ranked)]


def search_recipes(pantry, servings, preferences, as_of_date, *, recipes=None):
    """Official interface: fully matched, scaled found/no_match/error candidates."""
    request={'pantry':pantry,'servings':servings,'preferences':preferences,'as_of_date':as_of_date}
    issue=validate_request(request)
    if issue:
        # Guard only: the ReAct should call validate_request before matching.
        # It must map INPUT_INCOMPLETE to needs_clarification, not tool_error.
        return {'status':'error','candidates':[], 'error_code':'INPUT_INCOMPLETE',
                'message':issue['message'],'missing_field':issue['missing_field']}
    try:
        from .foodkeeper import assess_unknown_storage
        storage=assess_unknown_storage(request)
        if storage['issue']:return storage['issue']
        recipes=load_recipes(request) if recipes is None else recipes
        unverified=[r for r in recipes if r.get('quantity_verified') is False]
        recipes=[r for r in recipes if r.get('quantity_verified') is not False]
        found=[]
        possible_unknown=[]
        conversion_details={}
        dietary_unknown=[]
        for recipe in recipes:
            check=check_recipe(request,recipe['id'],recipes)
            if check['feasible']:
                candidate={'recipe_id':recipe['id'],'title':recipe['title'],
                    'servings':servings,'ingredients':check['scaled_ingredients'],
                    'steps':deepcopy(recipe['steps'])}
                for ingredient in candidate['ingredients']:
                    ingredient['display_amount'] = ingredient_display_amount(request, ingredient)
                if recipe.get('source_url'):
                    candidate['source_url'] = recipe['source_url']
                if recipe.get('parser_version'):
                    candidate.update(original_servings=recipe['servings'],
                        verification='Automatically source-parsed; not human-reviewed.',
                        steps_note='Original directions are preserved. The ingredient amounts above are scaled; original yield and piece counts in the directions must not be presented as the requested yield.')
                found.append(candidate)
            elif (check.get('unknown_dietary_checks') and not check['missing_ingredients']
                  and not check['insufficient_quantities'] and not check['dietary_conflicts']):
                dietary_unknown.extend(check['unknown_dietary_checks'])
            elif (check['unknown_conversions'] and not check['missing_ingredients']
                  and not check['insufficient_quantities'] and not check['dietary_conflicts']):
                possible_unknown.extend(check['unknown_conversions'])
                for name in check['unknown_conversions']:
                    required=sorted({i['unit'] for i in recipe['ingredients'] if i['name']==name})
                    recorded=sorted({i['unit'] for i in request['pantry'] if normalize_name(i['name'])==name})
                    conversion_details[name]={'recipe_units':required,'inventory_units':recorded}
        if not found and dietary_unknown:
            return {'status':'error','candidates':[], 'error_code':'INPUT_INCOMPLETE',
                    'message':'Check packaged ingredient labels for: '+', '.join(sorted(set(dietary_unknown))),
                    'missing_field':'pantry.dietary_labels'}
        if not found and possible_unknown:
            mismatches = '; '.join(
                f"{name} (recipe requires {', '.join(detail['recipe_units'])}; "
                f"inventory records {', '.join(detail['inventory_units'])})"
                for name, detail in sorted(conversion_details.items())
            )
            return {'status':'error','candidates':[], 'error_code':'INPUT_INCOMPLETE',
                    'message':f'No matching conversion is recorded for {mismatches}. '
                              'Enter the available quantity in the recipe unit if you can measure it or use the product label.',
                    'conversion_details':conversion_details,
                    'missing_field':'pantry.unit'}
        if found:
            order=prioritize_recipes(request,[r['recipe_id'] for r in found],recipes,quality_priority=storage['priority_dates'])
            if storage['notes']:
                for candidate in found:candidate['storage_guidance']=deepcopy(storage['notes'])
            found=sorted(found,key=lambda r:order.index(r['recipe_id']))
            return {'status':'found','candidates':found,'error_code':None}
        if unverified:
            return {'status':'error','candidates':[], 'error_code':'RECIPE_DETAILS_UNVERIFIED',
                    'message':'No reviewed match. Raw retrieval hits require verification of yield, all ingredients and dietary suitability; do not guess.',
                    'retrieved_candidates':deepcopy(unverified)}
        if not os.environ.get('FRIDGE_RECIPE_FILE') and not recipes:
            return {'status':'error','candidates':[], 'error_code':'NO_RETRIEVAL_MATCH',
                    'message':'Retrieval produced no records; this is not proof no feasible recipe exists.'}
        if not os.environ.get('FRIDGE_RECIPE_FILE') and recipes:
            return {'status':'no_match','candidates':[], 'error_code':None,
                    'scope':'Reviewed local subset only; not an exhaustive search of RecipeNLG.'}
        return {'status':'no_match','candidates':[], 'error_code':None}
    except Exception:
        return {'status':'error','candidates':[],'error_code':'RECIPE_SEARCH_FAILED'}


def make_tool_registry(request, context):
    """Search accepts the agreed four fields; enforce the authoritative current state."""
    def bound_search(pantry, servings, preferences, as_of_date):
        supplied={'pantry':pantry,'servings':servings,'preferences':preferences,'as_of_date':as_of_date}
        if any(supplied[k]!=request.get(k) for k in supplied):
            return {'status':'error','candidates':[],'error_code':'REQUEST_STATE_MISMATCH',
                    'message':'Use the unchanged current request fields; do not invent inventory.'}
        return search_recipes(**supplied, recipes=context['recipes'])
    schemas=[{'type':'function','function':{'name':'search_recipes',
        'description':'Match the current pantry, servings and dietary restrictions. Returns found with scaled candidates, no_match, or error. Validate missing inputs before calling. RECIPE_DETAILS_UNVERIFIED returns raw retrieved_candidates; ask for recipe detail verification, never claim these are feasible. NO_RETRIEVAL_MATCH is not proof of infeasibility.',
        'parameters':{'type':'object','properties':{
            'pantry':{'type':'array','items':{'type':'object','properties':{
                'name':{'type':'string'},'quantity':{'type':'number'},'unit':{'type':'string'},
                'expires_on':{'type':['string','null']},'use_by_on':{'type':['string','null']}},'required':['name','quantity','unit']}},
            'servings':{'type':'integer','minimum':1},
            'preferences':{'type':'object','properties':{
                'dietary_restrictions':{'type':'array','items':{'type':'string'}},
                'likes':{'type':'array','items':{'type':'string'}}},'required':['dietary_restrictions','likes']},
            'as_of_date':{'type':'string'}},
            'required':['pantry','servings','preferences','as_of_date'],'additionalProperties':False}}}]
    return {'search_recipes':bound_search},schemas
