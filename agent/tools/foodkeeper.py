"""Read-only FoodKeeper guidance with explicit storage/date semantics.

Pinned third-party archive attributed to USDA, not authenticated as the current
USDA release. No automatic inventory writes or safety guarantees.
"""
from calendar import monthrange
from copy import deepcopy
from datetime import date,timedelta
import hashlib
import json
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parents[2]
DIRECTORY=ROOT/'data/foodkeeper'
CONDITIONS={'pantry':'pantry','refrigerator':'refrigerate','freezer':'freeze'}
STAGES={'purchase','opened','thawed','as_listed'}
NOTICE='General storage guidance, not an expiration date or a food-safety guarantee.'


def norm(value):return re.sub(r'\s+',' ',str(value).strip().casefold())


def load_products(directory=DIRECTORY):
    directory=Path(directory)
    payload=(directory/'foodkeeper_en.json').read_bytes()
    provenance=json.loads((directory/'provenance.json').read_text())
    if hashlib.sha256(payload).hexdigest()!=provenance['sha256']:
        raise ValueError('FoodKeeper snapshot checksum mismatch.')
    data=json.loads(payload)
    products=data.get('product_data')
    if not isinstance(products,list) or any(not isinstance(p,dict) or not p.get('id') or not p.get('name') for p in products):
        raise ValueError('Unsupported FoodKeeper snapshot shape.')
    return products,provenance


def _field(condition,stage):
    prefix=CONDITIONS[condition]
    if stage=='purchase':return f'from_date_of_purchase_{prefix}_output_display_only'
    if stage=='opened':return f'{prefix}_after_opening_output_display_only'
    if stage=='thawed':return f'{prefix}_after_thawing_output_display_only'
    return f'{prefix}_output_display_only'


def _iso(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):raise ValueError('Use YYYY-MM-DD.')
    return date.fromisoformat(value)


def _add(start,quantity,unit):
    if unit=='days':return start+timedelta(days=quantity)
    if unit=='weeks':return start+timedelta(weeks=quantity)
    months=quantity*(12 if unit=='years' else 1)
    ordinal=start.year*12+start.month-1+months;year,month=divmod(ordinal,12);month+=1
    return date(year,month,min(start.day,monthrange(year,month)[1]))


def _product_names(product):
    name = norm(product["name"])
    variety = norm(product.get("name_subtitle") or "")
    if name == "oils" and variety == "olive or vegetable":
        return {name, "olive oil", "vegetable oil"}
    return {name, f"{variety} {name}", f"{name} {variety}"} if variety else {name}


def lookup_storage(food,condition=None,stage=None,reference_date=None,as_of_date=None,
                   product_id=None,stored_as_directed=False,directory=DIRECTORY,*,
                   allow_general_guidance=False,all_conditions=False):
    """Exact product names first; keywords may suggest candidates, never select one."""
    def reply(status,**fields):return {'status':status,'notice':NOTICE,**fields}
    try:products,provenance=load_products(directory)
    except (OSError,ValueError,KeyError) as exc:
        return reply('error',error_code='FOODKEEPER_UNAVAILABLE',error_type=type(exc).__name__)
    if not isinstance(food,str) or not food.strip():return reply('needs_clarification',message='Provide the food name.')
    query=norm(food)
    if query=='egg':query='eggs'
    if query=='carrot':query='carrots'
    named_matches = [p for p in products if query in _product_names(p)]
    if product_id is not None:
        matches=[p for p in products if p['id']==str(product_id)]
    else:
        matches = named_matches
        if not matches:
            suggestions=[p for p in products if query in {norm(x) for x in (p.get('keywords') or '').split(',')}]
            if not suggestions:
                return reply('not_found', message='No FoodKeeper entry matches this ingredient. Check the name or enter the expiry date from the package, if available.', candidates=[])
            return reply('needs_clarification', message='Select the FoodKeeper product that matches your ingredient.',
                         candidates=[{'id':p['id'],'name':p['name'],'subtitle':p.get('name_subtitle')} for p in suggestions[:12]])
    if not matches:return reply('not_found',message='No matching product ID in the pinned snapshot.')
    if len(matches)>1:
        return reply('needs_clarification',message='Which food variety or preparation state?',
                     candidates=[{'id':p['id'],'name':p['name'],'subtitle':p.get('name_subtitle')} for p in matches])
    product=matches[0]
    keywords = {norm(x) for x in (product.get('keywords') or '').split(',')}
    if product_id is not None and query not in _product_names(product) and (named_matches or query not in keywords):
        return reply('needs_clarification', message='The selected product does not match this ingredient. Confirm the product type.',
                     candidates=[{'id': p['id'], 'name': p['name'], 'subtitle': p.get('name_subtitle')} for p in named_matches])
    identity={'id':product['id'],'name':product['name'],'subtitle':product.get('name_subtitle')}
    source={'official_catalogue':provenance['official_catalogue'],'archive':provenance['retrieved_from'],
            'snapshot_sha256':provenance['sha256'],'official_fetch_status':provenance['official_fetch_status']}
    if all_conditions:
        guidance = []
        for storage in CONDITIONS:
            for basis in ('purchase', 'opened', 'thawed', 'as_listed'):
                field = _field(storage, basis)
                text = product.get(field)
                tips = product.get(field.replace('output_display_only', 'tips'))
                if text or tips:
                    guidance.append({'condition': storage, 'stage': basis, 'guidance_text': text,
                                     'tips': tips, 'source_field': field})
        return reply('guidance_only', product=identity, source=source, guidance=guidance)
    if condition not in CONDITIONS:return reply('needs_clarification',product=identity,message='Specify pantry, refrigerator, or freezer.')
    if stage not in STAGES:return reply('needs_clarification',product=identity,message='Specify purchase, opened, thawed, or as_listed date basis.')
    flexible = allow_general_guidance and stage == "purchase"
    actual_stage = stage
    field = _field(condition, actual_stage)
    text = product.get(field)
    tips = product.get(field.replace("output_display_only", "tips"))
    if flexible and not text:
        for fallback in ("opened", "thawed", "as_listed"):
            fallback_field = _field(condition, fallback)
            fallback_text = product.get(fallback_field)
            fallback_tips = product.get(fallback_field.replace("output_display_only", "tips"))
            if fallback_text or fallback_tips:
                actual_stage, field, text, tips = fallback, fallback_field, fallback_text, fallback_tips
                break
    if not text and (not flexible or not tips):
        label = ", ".join(filter(None, (identity["name"], identity["subtitle"])))
        if flexible:
            message = f"FoodKeeper found {label}, but has no storage guidance for this storage method."
        elif stage == "purchase":
            message = f"FoodKeeper found {label}, but it has no {condition} storage guidance based on the purchase date."
        else:
            message = f"FoodKeeper found {label}, but it has no guidance for that storage method and date."
        return reply('not_available', product=identity, condition=condition, stage=stage, source=source,
                     message=message)
    output = {'product': identity, 'condition': condition, 'stage': actual_stage, 'guidance_text': text,
              'source_field': field, 'source': source, 'tips': tips}
    date_label = {'purchase': 'Purchase date', 'opened': 'Opening date',
                  'thawed': 'Thawing date', 'as_listed': 'Storage start date'}[stage]
    if reference_date is None or as_of_date is None:
        if flexible:
            return reply('guidance_only', **output)
        return reply('needs_clarification', **output, message=f'Enter the {date_label.lower()} and planning date.')
    try:
        start = _iso(reference_date)
        today = _iso(as_of_date)
    except ValueError:
        return reply('needs_clarification', **output, message=f'Enter a valid {date_label.lower()} and planning date.')
    if start > today:
        return reply('needs_clarification', **output,
                     message=f'{date_label} must be on or before the planning date.')
    if flexible and (actual_stage != stage or not text):
        return reply('guidance_only', **output)
    if stored_as_directed is not True:
        return reply('needs_clarification',**output,message='Confirm that the stated storage conditions were maintained; no dated window is inferred.')
    match=re.fullmatch(r'\s*(\d+)(?:\s*[-–]\s*(\d+))?\s+(Days?|Weeks?|Months?|Years?)\s*',text,re.I)
    if not match:return reply('guidance_only',**output,message='Qualitative guidance is retained; no numeric date is invented.')
    lower=int(match[1]);upper=int(match[2] or match[1]);unit=match[3].lower().rstrip('s')+'s'
    if upper<lower:return reply('guidance_only',**output,message='Conflicting source interval; do not compute dates.')
    first=_add(start,lower,unit);last=_add(start,upper,unit)
    return reply('found',**output,reference_date=reference_date,
                 guidance_window={'start':first.isoformat(),'end':last.isoformat(),
                                  'kind':'general storage-quality guidance, not expires_on'},
                 window_ended=today>last,
                 next_action='Ask for updated condition information; do not assert safety.' if today>last else 'May inform priority; date alone does not prove safety.')


def inspect_pantry_storage(request, *, allow_general_guidance=False):
    """Inspect supplied metadata; leave missing expiry and authoritative inventory untouched."""
    findings=[]
    for item in request.get('pantry',[]):
        if 'storage' not in item:continue
        meta=item['storage']
        if not isinstance(meta,dict):
            findings.append({'food':item.get('name'),'result':{'status':'needs_clarification','message':'Provide structured storage metadata.'}});continue
        allowed={k:meta.get(k) for k in ['condition','stage','reference_date','product_id','stored_as_directed'] if k in meta}
        result = lookup_storage(item['name'], as_of_date=request.get('as_of_date'),
                                allow_general_guidance=allow_general_guidance, **allowed)
        findings.append({'food': item['name'], 'result': result})
    return {'findings':findings,'notice':NOTICE,'inventory_changed':False}


def assess_unknown_storage(request):
    """Optional source guidance for explicit metadata; never set expires_on."""
    subset={**request,'pantry':[x for x in request.get('pantry',[]) if x.get('expires_on') is None and 'storage' in x]}
    inspection=inspect_pantry_storage(subset, allow_general_guidance=True)
    priority={};notes=[]
    for lot, item in zip(subset['pantry'], inspection['findings']):
        result=item['result'];status=result['status']
        metadata = lot['storage']
        optional_purchase = (isinstance(metadata, dict) and metadata.get('stage') == 'purchase'
                             and metadata.get('condition') in tuple(CONDITIONS))
        if status=='error':
            return {'issue':{'status':'error','candidates':[],'error_code':'FOODKEEPER_UNAVAILABLE'},'priority_dates':{},'notes':notes}
        if optional_purchase and status in {'not_available', 'not_found', 'guidance_only'}:
            continue
        if status!='found' or result.get('window_ended'):
            return {'issue':{'status':'error','candidates':[],'error_code':'INPUT_INCOMPLETE',
                             'missing_field':'pantry.storage','message':result.get('message') or result.get('next_action') or 'Confirm storage details before using this guidance.'},
                    'priority_dates':{},'notes':notes}
        from .ingredient_names import normalize_name
        name=normalize_name(item['food']);end=result['guidance_window']['end']
        priority[name]=min(priority.get(name,end),end)
        notes.append({'food':item['food'],'guidance_window':result['guidance_window'],
                      'source':result['source'],'notice':NOTICE})
    return {'issue':None,'priority_dates':priority,'notes':notes}
