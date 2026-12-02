# Recipe data

## Checked-in files

- `recipes_recipenlg.json`: three annotated records from the locally downloaded RecipeNLG/Gathered CSV: 68810, 33232 and 55429. Original ingredients, steps, explicit yields, source links and original indexed-payload SHA-256 hashes are retained. All are side dishes. Compatibility flags can be true, false or null; null requires clarification.
- `examples/example_request_real.json`: input for a quantity-checked real-source tool example.
- `tests/fixtures/recipes.json` and `tests/fixtures/example_request.json`: hand-authored fixtures for regression tests, explicitly not RecipeNLG records.

US customary mass and volume definitions are used for same-dimension conversions. The local `ingredient_measures.json` table supports selected cross-dimension conversions for matching, display and cooking deductions.

To add a measure, use the canonical ingredient name as the key and record the specific form, gram weight, volume, unit and direct source URL. Keep forms such as ground pepper and whole peppercorns as separate entries. These are approximate household measures. Entries can be added without changing conversion code. If a cross-dimension measure is missing, the recipe cannot be quantity-checked on that basis. A recipe with matching units can still be recommended.

## Obtain the full dataset separately

Original project: https://github.com/Glorf/recipenlg
Original download page: https://recipenlg.cs.put.poznan.pl/dataset
Mirror used locally when the original page was unavailable: https://huggingface.co/datasets/SandhyaKilari/RecipeNLG_dataset/tree/main

The downloaded file is `RecipeNLG_dataset.csv`, 2,294,981,083 bytes. Columns include an index, title, ingredients, directions, link, source, and NER. This is provenance to a third-party mirror, not a claim of byte identity with an authenticated original release. Consult the original dataset's applicable terms and recipe-source rights; no new license is asserted here. The original project describes noncommercial research/educational use conditions.

Place the file in `data/`, then run from the project root:

```sh
python -m agent.tools.recipenlg_store --build
```

If the original download supplies `full_dataset.csv`, use `--csv` and set `FRIDGE_RECIPE_CSV` to the same file when running tools. CSV and SQLite files are ignored by Git.

No full dataset, API keys, machine-specific absolute paths, live benchmark results, or private user pantry records are included.
