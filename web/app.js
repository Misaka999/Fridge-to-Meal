"use strict";
const el = id => document.getElementById(id);
const fridgeKey = "fridge-to-meal.pantry.v1";
const key = sessionStorage.mealKey || crypto.randomUUID().replaceAll("-", "");
sessionStorage.mealKey = key;
let config, busy = true, ready = false, dirty = false;

async function api(path, body, onEvent) {
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: {"X-Meal-Session": key, "X-Fridge-Account": config?.account?.context || "guest",
      "Content-Type": "application/json",
      Accept: onEvent ? "application/x-ndjson" : "application/json"},
    body: body && JSON.stringify(body)
  });
  if (response.ok && onEvent && response.headers.get("Content-Type")?.startsWith("application/x-ndjson")) {
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) throw new Error("The response was interrupted. Please try again.");
        const lines = (pending + value).split("\n");
        pending = lines.pop();
        for (const line of lines) {
          if (!line) continue;
          const event = JSON.parse(line);
          if (event.type === "done") return event.data;
          if (event.type === "error") throw new Error(event.data);
          onEvent(event);
        }
      }
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || "Request failed.");
    error.code = data.code;
    throw error;
  }
  return data;
}
function controls() {
  el("fields").disabled = busy;
  el("open-login").disabled = el("open-register").disabled = el("logout").disabled = busy;
  el("message").disabled = el("send").disabled = busy || !ready || dirty;
  el("message").placeholder = busy ? "Please wait for the current request…"
    : !ready ? "Select Find recipes first…"
    : dirty ? "Select Find recipes to apply your changes…"
    : "Make it for two people…";
}

function sameMealRequest(a, b) {
  if (!a || !b) return false;
  const values = request => [
    request.pantry?.map(item => [item.name, item.quantity, item.unit, item.expires_on ?? null, item.use_by_on ?? null,
      item.storage && [item.storage.condition, item.storage.stage, item.storage.reference_date,
        item.storage.stored_as_directed, item.storage.product_id ?? null]]),
    request.servings, request.preferences?.dietary_restrictions,
    request.preferences?.likes, request.as_of_date
  ];
  return JSON.stringify(values(a)) === JSON.stringify(values(b));
}
function edited() {
  dirty = true;
  controls();
  el("status").textContent = "Select Find recipes to apply your changes.";
}
function showFridgeConflict(error) {
  if (error.code !== "fridge_conflict") return;
  el("load-latest-fridge").hidden = false;
  el("fridge-status").textContent = "Your edits are still here. Load latest fridge to replace them with the saved version.";
}

function today() {
  const now = new Date();
  return new Date(now - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}
function displayDate(iso) {
  if (!iso) return "";
  const [year, month, day] = iso.split("-");
  return `${month}/${day}/${year}`;
}
function isoDate(value) {
  const match = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(value.trim());
  if (!match || match[3] === "0000") return null;
  const [, month, day, year] = match;
  const iso = `${year}-${month}-${day}`;
  return new Date(iso).toJSON()?.slice(0, 10) === iso ? iso : null;
}
function validateFields(fields) {
  for (const field of fields) {
    if (field.disabled) continue;
    field.setCustomValidity("");
    if (field.matches(".qty, #servings")) {
      const amount = field.valueAsNumber;
      const portions = field.id === "servings";
      if (portions ? !Number.isInteger(amount) || amount < 1 : !Number.isFinite(amount) || amount < 0)
        field.setCustomValidity(portions ? "Enter a whole number of servings greater than zero." : "Enter an amount of zero or more.");
    } else if (field.matches(".name") && !field.value.trim()) {
      field.setCustomValidity("Enter an ingredient name.");
    } else if (field.matches(".expiry, .use-by, #date") && (field.required || field.value.trim()) && !isoDate(field.value)) {
      field.setCustomValidity("Enter a valid date in mm/dd/yyyy format, for example 11/23/2026.");
    }
    if (!field.reportValidity()) return false;
  }
  return true;
}
function markExpiry(row) {
  const expiryInput = row.querySelector(".expiry");
  const expiry = isoDate(expiryInput.value);
  const storage = row.querySelector(".storage-details");
  const reminder = row.querySelector(".use-by-field");
  storage.hidden = reminder.hidden = Boolean(expiry);
  for (const control of storage.querySelectorAll("input, select, button")) control.disabled = storage.hidden;
  for (const control of reminder.querySelectorAll("input, button")) control.disabled = reminder.hidden;
  const planningDate = isoDate(el("date").value);
  row.querySelector(".expired").hidden = !expiry || !planningDate || expiry >= planningDate;
  const useBy = isoDate(reminder.querySelector(".use-by").value);
  row.querySelector(".reminder-overdue").hidden = !useBy || !planningDate || useBy >= planningDate;
}
function fridgeEdited() {
  el("fridge-status").textContent = "Select Save fridge to keep these ingredients for your next visit.";
  edited();
}
function bindDateCalendar(input) {
  const field = input.closest(".date-field");
  const panel = field.querySelector(".date-picker");
  const toggle = field.querySelector(".date-toggle");
  let month;
  function close() {
    panel.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
  }
  function choose(iso) {
    close();
    input.value = displayDate(iso);
    input.dispatchEvent(new Event("input", {bubbles: true}));
    toggle.focus();
  }
  function render() {
    const button = (text, action, label) => {
      const node = document.createElement("button");
      node.type = "button";
      node.textContent = text;
      if (label) node.setAttribute("aria-label", label);
      node.onclick = action;
      return node;
    };
    const move = delta => {
      month.setUTCMonth(month.getUTCMonth() + delta);
      render();
      panel.querySelector(delta < 0 ? "button" : ".next-month").focus();
    };
    const header = document.createElement("div");
    header.className = "calendar-header";
    const title = document.createElement("strong");
    title.textContent = month.toLocaleDateString("en-US", {month: "long", year: "numeric", timeZone: "UTC"});
    const next = button("›", () => move(1), "Next month");
    next.className = "next-month";
    header.append(button("‹", () => move(-1), "Previous month"), title, next);
    const grid = document.createElement("div");
    grid.className = "calendar-grid";
    for (const day of ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]) {
      const heading = document.createElement("span");
      heading.textContent = day;
      grid.append(heading);
    }
    for (let i = 0; i < month.getUTCDay(); i++) grid.append(document.createElement("span"));
    const selected = isoDate(input.value);
    const date = new Date(month);
    while (date.getUTCMonth() === month.getUTCMonth()) {
      const iso = date.toISOString().slice(0, 10);
      const day = button(String(date.getUTCDate()), () => choose(iso), displayDate(iso));
      if (iso === selected) day.className = "selected-day";
      grid.append(day);
      date.setUTCDate(date.getUTCDate() + 1);
    }
    const footer = document.createElement("div");
    footer.className = "calendar-header";
    footer.append(button("Clear", () => choose(null)), button("Today", () => choose(today())));
    panel.replaceChildren(header, grid, footer);
  }
  toggle.onclick = () => {
    if (!panel.hidden) return close();
    month = new Date(isoDate(input.value) || today());
    month.setUTCDate(1);
    render();
    panel.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
  };
  field.addEventListener("focusout", event => {
    if (event.relatedTarget && !field.contains(event.relatedTarget)) close();
  });
  field.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) {
      close();
      toggle.focus();
    }
  });
}
function showStorageGuidance(container, guidance) {
  const methods = {pantry: "Pantry", refrigerator: "Refrigerator", freezer: "Freezer"};
  const basis = {purchase: "From purchase", opened: "After opening", thawed: "After thawing", as_listed: "General guidance"};
  const list = document.createElement("ul");
  for (const [condition, label] of Object.entries(methods)) {
    const group = document.createElement("li");
    const heading = document.createElement("strong");
    heading.textContent = label;
    group.append(heading);
    const entries = guidance.filter(entry => entry.condition === condition);
    if (entries.length) {
      const details = document.createElement("ul");
      for (const entry of entries) {
        const item = document.createElement("li");
        const text = [entry.guidance_text, entry.tips].filter(Boolean).join(". ");
        item.textContent = `${basis[entry.stage]}: ${text}`;
        details.append(item);
      }
      group.append(details);
    } else {
      group.append(" — No guidance listed.");
    }
    list.append(group);
  }
  container.append(list);
}
function bindStorage(row) {
  const name = row.querySelector(".name");
  const panel = row.querySelector(".storage-details");
  const product = row.querySelector(".storage-product");
  const choices = product.querySelector("select");
  const status = row.querySelector(".storage-status");
  const guidance = row.querySelector(".storage-guidance");
  let requestId = 0;
  function clearGuidance() {
    requestId++;
    status.replaceChildren();
    guidance.replaceChildren();
  }
  function resetProduct() {
    clearGuidance();
    choices.replaceChildren();
    product.hidden = true;
  }
  name.addEventListener("input", resetProduct);
  name.addEventListener("change", loadProducts);
  row.querySelector(".expiry").addEventListener("input", event => {
    if (!isoDate(event.target.value)) return;
    resetProduct();
    panel.open = false;
  });
  function loadProducts() {
    if (!panel.open || panel.hidden || choices.options.length) return;
    if (!name.value.trim()) {
      status.textContent = "Enter an ingredient name to find matching FoodKeeper products.";
      return;
    }
    checkStorage("");
  }
  async function checkStorage(productId) {
    if (!validateFields([name])) return;
    clearGuidance();
    const activeRequest = requestId;
    const query = new URLSearchParams({
      food: name.value.trim(),
      product_id: productId,
    });
    status.textContent = "Checking FoodKeeper…";
    try {
      const result = await api("/api/storage?" + query);
      if (!row.isConnected || activeRequest !== requestId) return;
      const candidates = result.candidates || (!productId && result.product ? [result.product] : []);
      if (candidates.length) {
        choices.replaceChildren(new Option("Select product", ""));
        for (const item of candidates) {
          const label = [item.name, item.subtitle].filter(Boolean).join(" — ");
          choices.add(new Option(label, item.id));
        }
        product.hidden = false;
        status.textContent = "Select the product that matches your ingredient to view its storage guidance.";
        return;
      }
      if (result.status === "guidance_only") {
        const label = [result.product.name, result.product.subtitle].filter(Boolean).join(", ");
        status.textContent = `FoodKeeper guidance for ${label}. ${result.notice}`;
        showStorageGuidance(guidance, result.guidance);
      } else {
        status.textContent = result.message || "FoodKeeper guidance is unavailable for this entry.";
      }
      const source = sourceLink("FoodKeeper source", result.source?.archive || result.source?.official_catalogue);
      if (source) status.append(" ", source);
    } catch (error) {
      if (row.isConnected && activeRequest === requestId) status.textContent = error.message;
    }
  }
  panel.addEventListener("toggle", loadProducts);
  choices.addEventListener("change", () => {
    if (choices.value) checkStorage(choices.value);
    else clearGuidance();
  });
}
let rowId = 0;
function addRow(item = {}) {
  const row = el("row").content.firstElementChild.cloneNode(true);
  const unit = row.querySelector(".unit");
  config.units.forEach(value => unit.add(new Option(value, value)));
  unit.value = item.unit || "g";
  row.querySelector(".name").value = item.name || "";
  row.querySelector(".qty").value = item.quantity ?? "";
  const expiry = row.querySelector(".expiry");
  expiry.value = displayDate(item.expires_on);
  bindDateCalendar(expiry);
  const useBy = row.querySelector(".use-by");
  useBy.id = `use-by-${++rowId}`;
  row.querySelector(".use-by-heading label").htmlFor = useBy.id;
  const help = row.querySelector(".use-by-tooltip");
  help.id = `${useBy.id}-help`;
  row.querySelector(".use-by-help button").setAttribute("aria-describedby", help.id);
  useBy.value = item.expires_on ? "" : displayDate(item.use_by_on);
  bindDateCalendar(useBy);
  bindStorage(row);
  row.querySelector(".remove").onclick = () => { row.remove(); fridgeEdited(); };
  el("rows").append(row);
  markExpiry(row);
}
function populate(state) {
  el("rows").replaceChildren();
  el("servings").value = state.servings ?? 2;
  el("date").value = displayDate(state.as_of_date || today());
  (state.pantry ?? [{}]).forEach(addRow);
  el("likes").value = state.preferences.likes.join(", ");
  for (const box of el("restrictions").querySelectorAll("input, select"))
    box.checked = state.preferences.dietary_restrictions.includes(box.value);
}
function pantryFromForm() {
  return Array.from(el("rows").children, row => {
    const item = {
      name: row.querySelector(".name").value.trim(),
      quantity: row.querySelector(".qty").valueAsNumber,
      unit: row.querySelector(".unit").value,
      expires_on: isoDate(row.querySelector(".expiry").value)
    };
    const useBy = isoDate(row.querySelector(".use-by").value);
    if (!item.expires_on && useBy) item.use_by_on = useBy;
    return item;
  });
}
function requestFromForm() {
  return {
    pantry: pantryFromForm(),
    preferences: {
      dietary_restrictions: Array.from(el("restrictions").querySelectorAll(":checked"), box => box.value),
      likes: el("likes").value.split(",").map(s => s.trim()).filter(Boolean)
    },
    servings: el("servings").valueAsNumber, as_of_date: isoDate(el("date").value)
  };
}
const titles = {recommended:"Recipe recommendation", no_feasible_recipe:"No matching recipe",
  needs_clarification:"A question for you", tool_error:"Search unavailable"};
function appendList(parent, title, items, ordered = false) {
  const heading = document.createElement("h3");
  heading.textContent = title;
  parent.append(heading);
  const list = document.createElement(ordered ? "ol" : "ul");
  for (const item of items) {
    const li = document.createElement("li");
    li.append(item);
    list.append(li);
  }
  parent.append(list);
}
function sourceLink(label, value) {
  if (typeof value !== "string" || !value || /[\s\\]/.test(value)) return null;
  try {
    const url = new URL(value.startsWith("www.") ? "https://" + value : value);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    const link = document.createElement("a");
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = label || url.hostname;
    return link;
  } catch {
    return null;
  }
}
let cooking;
const cookNumber = new Intl.NumberFormat("en-US", {maximumSignificantDigits: 3});

function cookMeasure(stockUnit, amount, teaspoonsPerUnit) {
  if (teaspoonsPerUnit && config.unit_conversions?.[stockUnit]?.[0] === "g") {
    return {unit: "tsp", factor: 1 / teaspoonsPerUnit};
  }
  const units = config.unit_conversions;
  if (units?.[stockUnit]?.[0] !== "ml" || !amount) return {unit: stockUnit, factor: 1};
  const stockFactor = units[stockUnit][1];
  const ml = amount * stockFactor;
  const tablespoon = units.tbsp[1];
  if (ml > 4 * tablespoon) return {unit: stockUnit, factor: 1};
  const unit = ml >= .99 * tablespoon ? "tbsp" : "tsp";
  return {unit, factor: units[unit][1] / stockFactor};
}

function cookAmountText(amount, unit) {
  if (unit === "tsp" || unit === "tbsp") {
    const fractions = [[.125, "⅛"], [.25, "¼"], [.5, "½"], [.75, "¾"]];
    const fraction = fractions.find(([value]) => Math.abs(amount - value) < value * .01);
    if (fraction) return `${fraction[1]} ${unit}`;
  }
  return `${cookNumber.format(amount)} ${unit}`;
}

function appendCookButton(container, recipe, nameRequired = false) {
  if (!recipe?.ingredients?.length) return;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "cook-button";
  button.textContent = nameRequired ? `I cooked this · ${recipe.title}` : "I cooked this";
  button.onclick = () => openCooking(recipe, button);
  container.append(button);
}

async function openCooking(recipe, button) {
  if (busy || !validateFields(el("rows").querySelectorAll("input, select")) ||
      !validateFields([el("date")])) return;
  const pantry = pantryFromForm();
  const as_of_date = isoDate(el("date").value);
  const dialog = el("cook-dialog");
  const status = el("cook-status");
  const list = el("cook-lots");
  el("cooked-recipe").textContent = `${recipe.title} · Stock as of ${displayDate(as_of_date)}`;
  list.replaceChildren();
  const adjust = el("adjust-cook");
  adjust.textContent = "Adjust amounts";
  adjust.setAttribute("aria-expanded", "false");
  el("confirm-cook").textContent = "Save estimated usage";
  adjust.disabled = el("confirm-cook").disabled = el("cancel-cook").disabled = true;
  status.textContent = "Checking available ingredient batches…";
  let browserSnapshot;
  try {
    if (!config.account) browserSnapshot = localStorage.getItem(fridgeKey);
  } catch {
    el("status").textContent = "Could not read browser storage.";
    return;
  }
  cooking = {pantry, as_of_date, button, browserSnapshot, revision: config.pantry_revision, fields: [], adjusting: false};
  dialog.showModal();
  busy = true;
  controls();
  try {
    const {lots} = await api("/api/cook/preview", {pantry, as_of_date, ingredients: recipe.ingredients});
    for (const {index, quantity, teaspoons_per_unit: teaspoonsPerUnit} of lots) {
      const item = pantry[index];
      const row = document.createElement("div");
      row.className = "cook-lot";
      const info = document.createElement("div");
      const name = document.createElement("span"), stock = document.createElement("small");
      name.textContent = item.name;
      stock.textContent = `${cookAmountText(item.quantity, item.unit)} available` +
        (item.expires_on ? ` · Expires ${displayDate(item.expires_on)}` : "");
      info.append(name, stock);
      const spoon = cookMeasure(item.unit, quantity, teaspoonsPerUnit);
      const estimate = document.createElement("div");
      estimate.className = "cook-estimate";
      const amountLabel = document.createElement("span");
      const spoonLabel = document.createElement("small");
      estimate.append(amountLabel, spoonLabel);
      const editor = document.createElement("div");
      const label = document.createElement("label");
      const usedLabel = document.createElement("span");
      const editorHint = document.createElement("small");
      const input = document.createElement("input");
      input.type = "number";
      input.min = "0";
      input.step = "any";
      label.append(usedLabel, input);
      const changeUnit = document.createElement("button");
      changeUnit.type = "button";
      changeUnit.className = "link cook-unit";
      changeUnit.hidden = spoon.unit === item.unit;
      const skipLabel = document.createElement("label");
      skipLabel.className = "cook-skip";
      const skip = document.createElement("input");
      skip.type = "checkbox";
      skip.setAttribute("aria-label", `Skip deduction for ${item.name}`);
      skipLabel.append(skip, "Skip deduction");
      editor.append(label, editorHint, changeUnit, skipLabel);
      const remaining = document.createElement("small");
      info.append(remaining);
      row.append(info, estimate, editor);
      list.append(row);
      const field = {index, input, remaining, skip, editor, estimate, amountLabel, spoonLabel,
        editorHint, changeUnit, row, teaspoonsPerUnit, suggested: quantity, amount: quantity,
        unit: item.unit, factor: 1};
      cooking.fields.push(field);
      function showInput(unit, factor) {
        field.unit = unit;
        field.factor = factor;
        usedLabel.textContent = `Used (${unit})`;
        input.setAttribute("aria-label", `Amount of ${item.name} used in ${unit}`);
        input.max = item.quantity / factor;
        input.value = Number((field.amount / factor).toPrecision(3));
        changeUnit.textContent = `Use ${unit === item.unit ? spoon.unit : item.unit}`;
      }
      showInput(item.unit, 1);
      input.oninput = () => {
        const amount = input.value === "" && !input.validity.badInput ? 0 : input.valueAsNumber * field.factor;
        const stock = item.quantity;
        field.amount = amount > stock && amount - stock <= stock * 1e-12 ? stock : amount;
        updateCookingPreview();
      };
      changeUnit.onclick = () => {
        if (field.unit === item.unit) showInput(spoon.unit, spoon.factor);
        else showInput(item.unit, 1);
        updateCookingPreview();
      };
      skip.onchange = updateCookingPreview;
    }
    status.textContent = lots.length ? "" : "No usable stock on the planning date.";
    adjust.disabled = !lots.length;
    updateCookingPreview();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    el("cancel-cook").disabled = false;
    busy = false;
    controls();
  }
}

function updateCookingPreview() {
  let hasUsage = false, valid = true, customized = false;
  for (const field of cooking.fields) {
    const {index, input, remaining, skip, row, editor, estimate, amountLabel, spoonLabel, editorHint, changeUnit,
      teaspoonsPerUnit, suggested} = field;
    const item = cooking.pantry[index];
    const amount = skip.checked ? 0 : field.amount;
    const ok = Number.isFinite(amount) && amount >= 0 && amount <= item.quantity;
    valid &&= ok;
    hasUsage ||= ok && amount > 0;
    customized ||= amount !== suggested;
    row.hidden = !cooking.adjusting && !suggested && amount === 0;
    editor.hidden = !cooking.adjusting;
    estimate.hidden = cooking.adjusting;
    input.disabled = skip.checked;
    changeUnit.disabled = skip.checked || !ok;
    amountLabel.textContent = !ok ? "Check amount" : amount === 0 ? "No deduction"
      : `≈ ${cookAmountText(amount, item.unit)}`;
    spoonLabel.textContent = ok && amount > 0 && teaspoonsPerUnit
      ? `(≈ ${cookAmountText(amount * teaspoonsPerUnit, "tsp")})` : "";
    editorHint.textContent = field.unit === "tsp" ? "" : spoonLabel.textContent;
    remaining.textContent = ok ? `${cookAmountText(item.quantity - amount, item.unit)} left`
      : "Enter an amount within the available stock.";
  }
  const confirm = el("confirm-cook");
  confirm.textContent = customized ? "Save usage" : "Save estimated usage";
  confirm.disabled = !valid || !hasUsage;
}

el("adjust-cook").onclick = () => {
  cooking.adjusting = !cooking.adjusting;
  const button = el("adjust-cook");
  button.setAttribute("aria-expanded", String(cooking.adjusting));
  button.textContent = cooking.adjusting ? "Done adjusting" : "Adjust amounts";
  updateCookingPreview();
};

el("cook-form").onsubmit = async event => {
  event.preventDefault();
  if (busy || el("confirm-cook").disabled) return;
  const plan = cooking;
  const usage = plan.fields.filter(field => !field.skip.checked && field.amount > 0)
    .map(({index, amount}) => ({index, quantity: amount}));
  const status = el("cook-status");
  busy = true;
  controls();
  el("adjust-cook").disabled = el("confirm-cook").disabled = el("cancel-cook").disabled = true;
  for (const {input, skip, changeUnit} of plan.fields) input.disabled = skip.disabled = changeUnit.disabled = true;
  try {
    const result = await api("/api/cook", {
      pantry: plan.pantry, usage, as_of_date: plan.as_of_date, pantry_revision: plan.revision ?? null
    });
    if (config.account) {
      config.pantry_revision = result.pantry_revision;
    } else {
      if (localStorage.getItem(fridgeKey) !== plan.browserSnapshot)
        throw new Error("Your browser fridge changed in another tab. Reload before recording this meal.");
      localStorage.setItem(fridgeKey, JSON.stringify(result.pantry));
    }
    el("rows").replaceChildren();
    result.pantry.forEach(addRow);
    edited();
    el("fridge-status").textContent = "Ingredient usage saved. Your fridge is up to date.";
    plan.button.disabled = true;
    plan.button.textContent = "Cooked · usage saved";
    el("cook-dialog").close();
  } catch (error) {
    status.textContent = error.message;
    showFridgeConflict(error);
  } finally {
    for (const {skip} of plan.fields) skip.disabled = false;
    el("adjust-cook").disabled = false;
    el("cancel-cook").disabled = false;
    updateCookingPreview();
    busy = false;
    controls();
  }
};
el("cancel-cook").onclick = () => el("cook-dialog").close();
el("cook-dialog").oncancel = event => { if (busy) event.preventDefault(); };

function appendOtherRecipes(article, run) {
  if (run.result.status !== "recommended") return;
  const selected = new Set(run.result.recipe_ids);
  const search = (run.tool_trace || []).findLast(call => call.tool === "search_recipes");
  const candidates = search?.result?.candidates || [];
  const adapted = run.adapted_recipes || [];
  function appendAmounts(container, recipe) {
    appendList(container, `Ingredients for ${recipe.servings} serving(s)`, recipe.ingredients.map(
      item => `${item.name}: ${item.display_amount || `${item.quantity} ${item.unit}`}`
    ));
  }
  for (const id of selected) {
    const adjusted = adapted.find(item => item.source_recipe_id === id);
    const recipe = adjusted || candidates.find(item => item.recipe_id === id);
    if (!adjusted && recipe?.ingredients?.some(item => item.display_amount)) {
      const details = document.createElement("details");
      details.className = "run-details";
      const title = document.createElement("summary");
      title.textContent = selected.size > 1 ? `Recipe amounts · ${recipe.title}` : "Recipe amounts";
      details.append(title);
      appendAmounts(details, recipe);
      article.append(details);
    }
    appendCookButton(article, recipe, selected.size > 1);
  }
  const alternatives = candidates.filter(recipe => !selected.has(recipe.recipe_id)).slice(0, 3 - selected.size);
  for (const recipe of alternatives) {
    const details = document.createElement("details");
    details.className = "run-details";
    const title = document.createElement("summary");
    title.textContent = `Also feasible: ${recipe.title}`;
    details.append(title);
    appendAmounts(details, recipe);
    appendList(details, "Preparation", recipe.steps, true);
    if (recipe.steps_note) {
      const note = document.createElement("p");
      note.textContent = recipe.steps_note;
      details.append(note);
    }
    const source = sourceLink("Original recipe", recipe.source_url);
    if (source) details.append(source);
    appendCookButton(details, recipe);
    article.append(details);
  }
}
function runDetails(run) {
  const details = document.createElement("details");
  details.className = "run-details";
  const summary = document.createElement("summary");
  summary.textContent = "Run details";
  details.append(summary);

  const tasks = [], steps = [], sources = new Map();
  const trace = run.tool_trace || [];
  const request = run.request;
  if (run.follow_up_processed) steps.push("Interpreted your follow-up in this session.");
  if (request?.servings && request.pantry) {
    const restrictions = request.preferences.dietary_restrictions.join(", ") || "none";
    steps.push(`Current meal request: ${request.servings} serving(s), ${request.pantry.length} pantry lot(s), dietary restrictions: ${restrictions}.`);
  }
  const selected = new Set(run.result.recipe_ids);
  function cite(label, url) {
    const link = sourceLink(label, url);
    if (link && !sources.has(link.href)) sources.set(link.href, link);
  }
  for (const call of trace) {
    const result = call.result || {};
    tasks.push(call.tool);
    if (call.tool === "search_recipes") {
      const count = result.candidates?.length || 0;
      if (result.status === "found") steps.push(`Searched the catalogue and matched ${count} feasible recipe(s).`);
      else if (result.status === "no_match") steps.push("Searched the catalogue; no feasible recipe was confirmed.");
      else steps.push(`Search returned ${result.error_code || "an error"}.`);
      for (const recipe of result.candidates || []) {
        if (!selected.has(recipe.recipe_id)) continue;
        cite(recipe.title, recipe.source_url);
        for (const note of recipe.storage_guidance || [])
          cite("FoodKeeper storage guidance", note.source?.archive || note.source?.official_catalogue);
      }
    } else if (call.tool === "read_recipe") {
      steps.push(call.error_type ? "Could not read the selected recipe." : "Read the selected recipe’s source record.");
      cite(result.title, result.source_url);
    } else if (call.tool === "validate_adaptation") {
      steps.push(result.valid ? "Checked the adjusted recipe against quantities, servings and dietary restrictions."
        : "Rejected an adjustment that did not pass validation.");
    }
  }
  for (const recipe of run.adapted_recipes || []) {
    cite(recipe.source_title, recipe.source_url);
  }
  if (run.adapted_recipes?.length && !tasks.includes("validate_adaptation")) {
    steps.push("Rechecked the saved recipe adjustment against the current meal request.");
  }
  const outcomes = {recommended:"Returned the recipe recommendation.", no_feasible_recipe:"Reported no confirmed match.",
    needs_clarification:"Returned a clarification or additional details.", tool_error:"Reported a tool error."};
  steps.push(outcomes[run.result.status] || "Returned the response.");
  appendList(details, "Tools called", tasks.length ? tasks.map(name => {
    const code = document.createElement("code");
    code.textContent = name;
    return code;
  }) : ["No tools were called this turn."]);
  appendList(details, "Steps taken", steps, true);
  appendList(details, "Sources", sources.size ? [...sources.values()] : ["No source link cited for this response."]);
  if (run.result.status === "needs_clarification") {
    const related = new Map();
    for (const call of trace) {
      for (const recipe of call.result?.alternatives || []) {
        const link = sourceLink(recipe.title, recipe.source_url);
        if (link && !related.has(link.href)) related.set(link.href, link);
      }
    }
    if (related.size) appendList(details, "Related recipe records", [...related.values()]);
  }
  const metrics = document.createElement("p");
  metrics.className = "run-metrics";
  metrics.textContent = [...selected, run.metrics.model_calls + " model calls", run.metrics.elapsed_seconds + " s"].join(" · ");
  details.append(metrics);
  return details;
}
function entry(title, text) {
  el("empty")?.remove();
  const article = document.createElement("article");
  article.className = "entry";
  const heading = document.createElement("small");
  heading.textContent = title;
  const p = document.createElement("p");
  p.textContent = text;
  article.append(heading, p);
  el("history").append(article);
  el("history").scrollTop = el("history").scrollHeight;
  return {article, heading, p};
}
function appendInventoryPreview(reply, run, browserSnapshot) {
  const preview = run.inventory_preview;
  const removed = [...run.request.pantry], added = [];
  for (const lot of preview.pantry) {
    const match = removed.findIndex(previous => JSON.stringify(previous) === JSON.stringify(lot));
    if (match === -1) added.push(lot);
    else removed.splice(match, 1);
  }
  const format = lot => `${lot.quantity} ${lot.unit} ${lot.name}` +
    (lot.expires_on ? ` · expires ${displayDate(lot.expires_on)}` : "");
  const panel = document.createElement("div");
  panel.className = "run-details";
  if (removed.length) appendList(panel, "Rows to replace or remove", removed.map(format));
  if (added.length) appendList(panel, "New or updated rows", added.map(format));
  const actions = document.createElement("div");
  actions.className = "fridge-actions";
  const apply = document.createElement("button"), cancel = document.createElement("button");
  apply.type = cancel.type = "button";
  apply.textContent = "Apply fridge changes";
  cancel.textContent = "Cancel";
  actions.append(apply, cancel);
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  panel.append(actions, status);
  reply.article.append(panel);
  const revision = config.pantry_revision;
  async function resolve(accept) {
    if (busy) return;
    if (accept && dirty) {
      status.textContent = "Apply your form changes first, then ask for the fridge edit again.";
      return;
    }
    busy = true;
    apply.disabled = cancel.disabled = true;
    controls();
    try {
      if (accept && !config.account && localStorage.getItem(fridgeKey) !== browserSnapshot)
        throw new Error("Your browser fridge changed in another tab. Reload and try again.");
      const confirmed = await api("/api/inventory/confirm", {id: preview.id, accept, pantry_revision: revision ?? null});
      reply.heading.textContent = confirmed.display_title;
      reply.p.textContent = confirmed.result.message;
      actions.remove();
      status.remove();
      el("status").textContent = "";
      if (confirmed.inventory_applied) {
        populate(confirmed.request);
        ready = true;
        let saved = true;
        if (config.account) {
          config.pantry_revision = confirmed.pantry_revision;
        } else {
          try {
            if (localStorage.getItem(fridgeKey) !== browserSnapshot) throw new Error("Fridge changed");
            localStorage.setItem(fridgeKey, JSON.stringify(confirmed.request.pantry));
          } catch {
            saved = false;
          }
        }
        el("fridge-status").textContent = saved ? "Fridge changes saved."
          : "Changes applied to this session. Review them before selecting Save fridge.";
      }
    } catch (error) {
      status.textContent = error.message;
      showFridgeConflict(error);
      apply.disabled = cancel.disabled = false;
    } finally {
      busy = false;
      controls();
    }
  }
  apply.onclick = () => resolve(true);
  cancel.onclick = () => resolve(false);
}

async function submit(body) {
  if (busy) return;
  busy = true;
  controls();
  el("status").textContent = "Checking your pantry and finding recipes…";
  if (body.message) entry("You", body.message);
  const reply = entry("Meal assistant", "Checking your pantry and finding recipes…");
  let hasText = false, browserSnapshot;
  reply.article.setAttribute("aria-busy", "true");
  if (body.message && !config.account) {
    try { browserSnapshot = localStorage.getItem(fridgeKey); } catch { /* handled when saving */ }
  }
  try {
    const run = await api("/api/turn", body, event => {
      if (event.type === "progress" && !hasText) reply.p.textContent = event.data;
      if (event.type === "text") {
        if (!hasText) reply.p.textContent = "";
        hasText = true;
        reply.p.append(event.data);
        el("history").scrollTop = el("history").scrollHeight;
      }
    });
    const result = run.result;
    reply.heading.textContent = run.display_title || titles[result.status] || "Meal assistant";
    reply.p.textContent = result.message;
    appendOtherRecipes(reply.article, run);
    if (run.inventory_preview) appendInventoryPreview(reply, run, browserSnapshot);
    reply.article.append(runDetails(run));
    reply.article.removeAttribute("aria-busy");
    // A source clarification can still accept the submitted pantry. Only retain
    // dirty input when the server did not accept that request snapshot.
    if (!body.update || result.status !== "needs_clarification" || sameMealRequest(body.update, run.request)) {
      populate(run.request);
      dirty = false;
    }
    ready = run.request.pantry !== null;
    el("message").value = "";
    el("status").textContent = "";
  } catch (error) {
    reply.article.remove();
    el("status").textContent = error.message;
  } finally {
    busy = false;
    controls();
  }
}
el("add").onclick = () => { addRow(); fridgeEdited(); };
el("rows").oninput = event => {
  if (event.target.matches(".storage-product select")) return;
  const row = event.target.closest(".ingredient");
  markExpiry(row);
  fridgeEdited();
};
bindDateCalendar(el("date"));
el("date").oninput = () => {
  for (const row of el("rows").children) {
    markExpiry(row);
  }
};
el("save-fridge").onclick = async () => {
  if (!validateFields(el("rows").querySelectorAll("input, select"))) return;
  const pantry = pantryFromForm();
  const status = el("fridge-status");
  busy = true;
  controls();
  try {
    if (config.account) {
      const result = await api("/api/fridge", {pantry, pantry_revision: config.pantry_revision});
      config.pantry_revision = result.pantry_revision;
      status.textContent = "Fridge saved to your account.";
    } else {
      localStorage.setItem(fridgeKey, JSON.stringify(pantry));
      status.textContent = "Fridge saved in this browser.";
    }
  } catch (error) {
    status.textContent = config.account ? error.message : "Could not save. Check your browser storage settings.";
    showFridgeConflict(error);
  } finally {
    busy = false;
    controls();
  }
};
el("load-latest-fridge").onclick = async () => {
  if (busy || !config.account) return;
  busy = true;
  controls();
  try {
    const latest = await api("/api/kitchen");
    if (latest.account?.context !== config.account.context)
      throw new Error("Your login changed. Reload the page to continue.");
    el("rows").replaceChildren();
    (latest.saved_pantry || []).forEach(addRow);
    config.pantry_revision = latest.pantry_revision;
    el("load-latest-fridge").hidden = true;
    edited();
    el("fridge-status").textContent = "Latest fridge loaded. Review it and reapply any changes you still want.";
  } catch (error) {
    el("fridge-status").textContent = error.message;
  } finally {
    busy = false;
    controls();
  }
};
el("example").onclick = () => { populate(config.example); fridgeEdited(); };
el("kitchen").oninput = event => {
  event.target.setCustomValidity("");
  edited();
};
el("kitchen").onsubmit = event => {
  event.preventDefault();
  if (validateFields(el("kitchen").querySelectorAll("input, select"))) submit({update:requestFromForm()});
};
el("chat").onsubmit = event => { event.preventDefault(); const message = el("message").value.trim(); if (message) submit({message}); };
function readBrowserFridge() {
  const stored = localStorage.getItem(fridgeKey);
  if (stored === null) return null;
  const pantry = JSON.parse(stored);
  if (!Array.isArray(pantry) || !pantry.every(item =>
    item && typeof item.name === "string" && item.name.trim() &&
    Number.isFinite(item.quantity) && item.quantity >= 0 && config.units.includes(item.unit) &&
    (item.expires_on == null || /^\d{4}-\d{2}-\d{2}$/.test(item.expires_on)) &&
    (item.use_by_on == null || /^\d{4}-\d{2}-\d{2}$/.test(item.use_by_on))
  )) throw new Error("Invalid saved fridge");
  return pantry;
}

let accountRoute;
function openAccount(create) {
  accountRoute = create ? "/api/register" : "/api/login";
  const title = create ? "Create account" : "Log in";
  el("account-form").reset();
  el("account-title").textContent = el("submit-account").textContent = title;
  el("account-password").autocomplete = create ? "new-password" : "current-password";
  el("account-status").textContent = create ? "Use a password with at least 12 characters." : "";
  el("account-dialog").showModal();
  el("account-username").focus();
}
el("open-login").onclick = () => openAccount(false);
el("open-register").onclick = () => openAccount(true);
el("close-account").onclick = () => el("account-dialog").close();
el("account-dialog").oncancel = event => { if (busy) event.preventDefault(); };
el("account-form").onsubmit = async event => {
  event.preventDefault();
  if (busy) return;
  const status = el("account-status");
  const username = el("account-username").value.trim();
  const password = el("account-password").value;
  if (!username || !password) {
    status.textContent = "Enter your username and password.";
    return;
  }
  busy = true;
  controls();
  el("submit-account").disabled = el("close-account").disabled = true;
  try {
    await api(accountRoute, {username, password});
    location.reload();
  } catch (error) {
    status.textContent = error.message;
    el("submit-account").disabled = el("close-account").disabled = false;
    busy = false;
    controls();
  }
};
el("logout").onclick = async () => {
  if (busy) return;
  busy = true;
  controls();
  try {
    await api("/api/logout", {});
    location.reload();
  } catch (error) {
    el("status").textContent = error.message;
    busy = false;
    controls();
  }
};
el("import-fridge").onclick = () => {
  try {
    const pantry = readBrowserFridge();
    if (pantry === null) return;
    el("rows").replaceChildren();
    pantry.forEach(addRow);
    fridgeEdited();
    el("fridge-status").textContent = "Browser fridge loaded into the form. Select Save fridge to save it to your account.";
  } catch {
    el("fridge-status").textContent = "Could not load the browser fridge.";
  }
};

async function start() {
  try {
    config = await api("/api/kitchen");
    if (config.catalogue?.mode === "full_index") {
      const status = el("catalogue-status");
      status.textContent = config.catalogue.description;
      status.hidden = false;
    }
    for (const value of config.restrictions) {
      const label = document.createElement("label"), box = document.createElement("input");
      box.type = "checkbox"; box.value = value; label.append(box, document.createTextNode(value));
      el("restrictions").append(label);
    }
    const view = {...config.state};
    el("open-login").hidden = el("open-register").hidden =
      Boolean(config.account) || config.accounts_enabled === false;
    if (config.account) {
      el("account-name").textContent = config.account.username;
      el("account-name").hidden = el("logout").hidden = false;
      el("fridge-status").textContent = "Save fridge keeps your ingredients in your account.";
    }
    let browserPantry = null;
    try {
      browserPantry = readBrowserFridge();
    } catch {
      if (!config.account) el("fridge-status").textContent = "Could not load your saved fridge. Check the ingredients before saving again.";
    }
    if (config.account) el("import-fridge").hidden = browserPantry === null;
    const savedPantry = config.account ? config.saved_pantry : browserPantry;
    if (Array.isArray(savedPantry)) {
      view.pantry = savedPantry;
      view.as_of_date = today();
      dirty = !sameMealRequest(view, config.state);
      el("fridge-status").textContent = config.account ? "Fridge loaded from your account." : "Saved fridge loaded. The planning date is set to today.";
    }
    populate(view);
    ready = config.state.pantry !== null;
    busy = false;
    controls();
  } catch (error) { el("status").textContent = error.message; }
}
start();
