# Interface

The workspace keeps Flask templates and the existing API. No frontend build step or additional runtime is required.

## Layout

- Collection, Activity, and Manage destinations stay visible in a narrow icon rail on desktop. At widths up to 900px, the menu opens a drawer; hidden links are excluded from keyboard navigation.
- Library search lives with the collection, above a filter bar for publisher, status, view and sort order. Covers use a responsive grid. Selecting one or more series opens an editor that changes them together. Search updates after a short typing pause and ignores superseded responses.
- The series page keeps refresh, auto download, and link search in its toolbar. A side panel holds details, automatic downloads, renaming, conversion, file matching, and removal.
- Issue rows show status text, and selecting one opens its actions in the side panel. Auto download queues matching downloads, while Find links lists results in the panel's Links tab.
- Show sections directly and hide them when empty, instead of folding them behind an expand toggle.
- Add comics shows the best match first, in groups: title matches, similar titles, volumes that aren't in English, and other results. A year, publisher, volume or issue number in the search is used for ranking. Filters with only one value are hidden.
- Settings categories appear above each settings page, with a category picker on phones. Save changes stays visible as the form scrolls.
- Dialogs contain keyboard focus, make the background inert, and restore focus when closed, including after resizing and loading-state transitions.
- Empty collections, searches without matches, and failed library requests have distinct recovery paths. Bulk deletion explains whether files will be retained.

## Styling

`frontend/static/css/workspace.css` is the shared visual layer, loaded after component styles. It owns workspace colors, navigation, headings, toolbar presentation, cover layout, and responsive overrides. Component files retain their behavior-dependent selectors and form/table structure. Use the existing `--ui-font` system font stack and blue action tokens; reserve color in the library for covers and meaningful status.

## Validation

Run:

```sh
node --test tests/frontend/frontend.test.cjs
python -m unittest discover -s tests -p '*.py'
git diff --check
```

Check every frontend JavaScript file with `node --check`. Use a separate database and download folder for browser testing. Exercise desktop and 390px mobile views, both themes, a populated and empty library, no-match recovery, cover/list switching, bulk selection, settings categories, and volume dialogs. External Comic Vine searches and downloads need configured services; sample-library UI checks do not verify those integrations.
