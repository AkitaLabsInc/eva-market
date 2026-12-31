# Cooklang Recipes for Eva

Cooklang Recipes lets Eva read your **[Cooklang](https://cooklang.org/) recipes**: the plain-text
`.cook` recipes and `.menu` meal plans that CookCLI and the Cooklang apps use. The recipes stay on
your machine. The plugin reads them read-only and offline: it never writes them and never uses the
network.

Useful for questions such as "what can I cook with what's in the pantry?", "give me the lasagne for
6", "make a shopping list for this week's menu" or "which of my recipes use chickpeas?".

The plugin uses Python's standard library only (`tomllib`, `fractions`, `unicodedata`), so it works
the same on **NetBSD**, **FreeBSD** and **Linux**. It is not affiliated with the Cooklang project.
It parses recipes following the [Cooklang specification](https://github.com/cooklang/spec) and its
[conventions](https://github.com/cooklang/spec/blob/main/conventions.md) for every rule that decides
an amount.

## Install and configure

```bash
eva plugins install cooklang-recipes --enable
```

No dependencies and no environment variables. Point the plugin at the folders that hold your
recipes with `plugins.entries.cooklang-recipes.settings.collections` (a list of folders; subfolders
are read too). The same setting is on the plugin's page in Eva's Settings UI:

```bash
eva config set --force plugins.entries.cooklang-recipes.settings.collections '["~/Recipes"]'
```

Or in `config.yaml`:

```yaml
plugins:
  entries:
    cooklang-recipes:
      settings:
        collections:                 # folders of .cook and .menu files; subfolders are read too
          - ~/Recipes
```

- Each folder is a collection named after it. A recipe's id is the collection's name and its path
  inside it, without `.cook` (`Recipes/Soups/Borsch`); menus keep `.menu`. The tools also accept a
  recipe's path, title or file name.
- Shopping lists and pantry matching use the collection's `aisle.conf` and `pantry.conf`, found in
  its `config/` folder (where CookCLI keeps them), its `.cooklang/` folder, or the folder itself.
- Files and folders whose names start with `.` are skipped, and links that lead out of the folder
  are not followed.
- The tools are offered to the model only while at least one collection is configured, and only
  after Eva's read policy (`services.policy.check_read`) allows every configured path. A refused
  path is reported as a tool error, never read. `~` is expanded. Each profile has its own settings,
  so one profile's recipe folders never serve another's.

## Tools

Toolset `cooklang_recipes`:

| Tool | What it does |
|---|---|
| `cook_search` | Lists recipes and menus with their id, title, tags, servings and times, and the configured collections. `query` words must all appear in the title, path, tags, course, cuisine, description or ingredients; `ingredients`, `tag` and `kind` narrow it down. With `have` (ingredients on hand) and/or `use_pantry`, it answers "what can I cook?": recipes are sorted by what is missing, and each lists its missing ingredients and those the pantry holds too little of. |
| `cook_recipe` | One recipe or menu, optionally scaled by `servings` or `scale`: its metadata, the ingredient list added up, cookware, and the sections with numbered steps written out with their amounts, timers and notes. Links in notes to other recipes, and recipe references, give the other recipe's id. |
| `cook_shopping_list` | A shopping list for one or more recipes and menus, each optionally scaled: ingredients added up across them, referenced recipes and menus expanded, grouped by your `aisle.conf` in its order, with what your `pantry.conf` holds of each. Optional ingredients are listed apart unless `include_optional` is set. |

## How amounts follow the Cooklang specification

- **Parsing**: ingredients `@`, cookware `#` and timers `~`, one-word and `{}`-ended names, amounts
  `{quantity%unit}`, preparations `@onion{1}(diced)`, optional `@?`, locked `{=1%tsp}`, sections
  `== Name ==`, notes `>` (with their emphasis and links), comments `--` and `[- -]`, escapes `\`,
  hard line breaks, YAML front matter and the older `>> key: value` lines. A quantity is a range
  (`2-3`, `2–3`), else a number (`3`, `1.5`, `.5`, `1/2`, `1 1/2`), else text (`a pinch`). Numbers
  are exact fractions, so a third of a cup times three is one cup.
- **Scaling**: a recipe is written for its `servings` (the leading number counts; a recipe without
  one counts as 1 serving). Quantities scale with the servings, a range scales both ends, a
  quantity locked with `=` stays as written, and timers and cookware never scale.
- **Adding up**: the same ingredient adds up per unit; a range adds end to end and a plain number
  adds to both ends, so `@garlic{2}` and `@garlic{1-2}` need 3–4 garlic. Amounts in different
  units, and text amounts, are listed separately. Optional amounts are kept apart from required
  ones.
- **Recipe references** (`@./sauces/Hollandaise{150%g}`): the path is relative to the collection,
  or failing that to the recipe's own folder, never outside it. `{2}` makes twice the recipe,
  `{4%servings}` scales it to 4 servings, `{150%g}` scales it by its `yield` in grams. An optional
  reference makes all of the referenced recipe's ingredients optional. A reference loop is
  reported and not followed again.
- **Menus** are Cooklang files whose sections are days and whose steps are recipe references, so
  they scale and expand the same way.
- **Shopping lists** group by `aisle.conf`: `[category]` lines, then ingredient names, with
  synonyms joined by `|` (`garlic|garlic clove`) listed under the first name.
- **Pantry** (`pantry.conf`, TOML): items under `[location]` tables, as `"500%g"` or
  `{ quantity = "1%kg", expire = "..." }`. A recipe whose only absent ingredients are optional is a
  full match, and a range is compared against its upper end, so `@garlic{2-3%cloves}` is covered
  only by 3 cloves. Amounts are compared when the units agree; otherwise having the item counts.
- **Links in notes**: `http:`, `https:` and `mailto:` links are given as URLs, a link to another
  recipe in the collection as its id, and any other link (`javascript:`, `file:`, a path outside the
  collection) only as its text.

## What it does on your machine (disclosure)

- **Reads only the folders you configure.** It lists them to find `.cook` and `.menu` files and
  reads those and the two configuration files. Each configured path is checked with
  `services.policy.check_read` before anything is opened; a refusal or a broken policy check fails
  closed.
- **Never writes.** The tests compare every file's bytes and modification time before and after
  running the tools. Shopping lists are returned, not saved; nothing is written, moved, renamed or
  deleted.
- **No network, no credentials, no shell commands, no environment variables, no telemetry and no
  background work.** The test suite refuses to open any socket while all three tools run.
- **Nothing kept between calls.** Each call reads the recipes again, so another profile never sees
  them.
- **Bounded reading.** A recipe file over 1 MB is not read, a folder tree is read 32 levels deep
  and up to 20,000 recipe files, and recipe references are followed 8 levels deep.
- **Recipe text is returned to the model as content.** Recipe folders are personal data that goes to
  the model provider you use like anything else in a conversation.

## Limits

- No unit conversion: 250 ml and 1 cup of milk are listed side by side, as the specification
  leaves conversion to applications.
- The `.shopping-list` and `.shopping-checked` files of CookCLI are not read or written.
- Pictures next to recipes are not reported.
- Nothing is cached, so every call reads the recipes again. The parser runs in linear time: a 1 MB
  file built to be slow (unclosed braces, thousands of nested emphasis markers or link openers) is
  read in under 5 s.

## Tests

The tests run offline through the SDK's `TestHost` and `FakeServices` with temporary recipe
collections (`.cook`, `.menu`, `pantry.conf`, `aisle.conf`, recipe references, a reference loop and
a path escaping the collection).

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/cooklang-recipes/tests -q
```

On NetBSD, use the install venv's site-packages on `PYTHONPATH` and ask uv only for pytest:

```bash
SP=$(ls -d /srv/eva-home/installs/*/environments/*/venv/lib/python3.14/site-packages | head -1)
cd /srv/eva-agent
PYTHONPATH=/srv/eva-agent:$SP uv run --python /usr/pkg/bin/python3.14 --with pytest \
  pytest -q /srv/eva-market/plugins/cooklang-recipes/tests
```

The suite includes the Cooklang specification's own canonical tests (all 99 of version 10,
`tests/canonical.json`, from [cooklang/spec](https://github.com/cooklang/spec) at `585b139`, MIT).
One of them, `testMetadataBreak`, expects `hello ---` to keep its dashes, which the grammar itself
rules out (`--` starts a comment); the parser follows the grammar, as cooklang-rs does. Set
`COOKLANG_RECIPES_REAL` to recipe folders (separated by the OS path separator) to also run every
tool on every recipe of your own collections.

## License and credit

MIT — see [LICENSE](LICENSE). `tests/canonical.json` is the Cooklang specification's test suite,
MIT, Copyright (c) 2021 Cooklang contributors (`tests/CANONICAL-LICENSE`).

Adapted from
[`nftpoetrist/hermes-cooklang-recipes`](https://github.com/nftpoetrist/hermes-cooklang-recipes)
(MIT), Copyright (c) 2026 nftpoetrist, converted to a first-party Eva SDK plugin. The Cooklang
parser, scaling maths, menu expansion, pantry/aisle handling and search are unchanged.
