"""Validate explicit user-language edit proposals; never invent stock amounts."""
from copy import deepcopy
from .ingredient_names import normalize_name
from .inventory import edit_pantry


def apply_language_edits(pantry, proposals):
    """Return (pantry, pending edits, question). Batch edits are atomic."""
    if not isinstance(proposals,list) or not 1<=len(proposals)<=12:
        raise ValueError('Use 1-12 explicit ingredient edits.')
    edits=deepcopy(proposals);rows=deepcopy(pantry)
    questions=[]
    original_indices = list(range(len(pantry or [])))
    for edit in edits:
        if not isinstance(edit,dict) or edit.get('op') not in {'add','update','delete'}:
            raise ValueError('Invalid inventory edit action.')
        if set(edit)-{'op','name','quantity','unit','expires_on','index'}:
            raise ValueError('Unexpected inventory edit field.')
        if not isinstance(edit.get('name'),str) or not edit['name'].strip():
            raise ValueError('An ingredient name is required.')
        edit['name']=normalize_name(edit['name'])
        if edit['op']=='add':
            name=edit['name']
            if edit.get('quantity') is None:
                questions.append('How many tomatoes do you have (or what weight)?' if name=='tomato'
                                 else f'How much {name} do you have'+(' (for example, in ml or tbsp)?' if name=='oil' else ', and in what unit?'))
                continue
            if edit.get('unit') is None:
                questions.append(f'What unit is the amount of {name} in?')
                continue
        clean={k:v for k,v in edit.items() if v is not None or k=='expires_on'}
        if edit["op"] != "add":
            matches = [i for i, lot in enumerate(rows or []) if normalize_name(lot["name"]) == edit["name"]]
            if "index" in edit:
                requested = edit["index"]
                matches = [i for i in matches if type(requested) is int and original_indices[i] == requested]
            if len(matches) > 1:
                labels = []
                for i in matches:
                    lot = rows[i]
                    expiry = f" (expires {lot['expires_on']})" if lot.get("expires_on") else ""
                    label = f"{lot['quantity']:g} {lot['unit']}{expiry}"
                    if original_indices[i] is not None:
                        label += f" in fridge row {original_indices[i] + 1}"
                    labels.append(label)
                return pantry, edits, f"Which batch of {edit['name']}? " + "; ".join(labels) + "."
            if not matches:
                return pantry, edits, f"I could not identify that batch of {edit['name']}. Which batch did you mean?"
            index = matches[0]
            clean.update(name=rows[index]["name"], index=index)
        rows,issue=edit_pantry(rows,clean)
        if issue:
            return pantry,edits,issue['message']+' You can reply in normal language.'
        if edit["op"] == "delete":
            original_indices.pop(index)
        elif edit["op"] == "add":
            original_indices.append(None)
    if questions:
        return pantry,edits,' '.join(questions)+' You can reply in normal language.'
    return rows,[],None
