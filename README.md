# Canada winter road trip

Trip guide for Dec 18–29: Louisville → Ann Arbor → Toronto → Montreal, back through Ottawa and Toronto.
The guide is one page, `index.html`, served by GitHub Pages: a route map, the day plan, and a card for
every place the group saved (Instagram reels and the planning doc) to vote Must / Want / Maybe / Skip on.

Votes are saved in each person's browser.

## Updating

| What changed | Run |
|---|---|
| The planning Google Doc | `python tools/fetch_doc.py` (prints what changed; saves `Winter Break (doc).md`) |
| New reels in the group chat or shared collection | `$PY -I tools/ig.py sync` (see the top of `tools/ig.py` for setup) |
| The route (stops in `LEGS`) | `python tools/build_route.py` (writes `route.json`) |

Places and the day plan live in the data arrays at the top of the script in `index.html`
(`CITIES`, `P`, `DAYS`). `notes/instagram_scrape.md` lists every reel with what was found in it.

To preview locally: `python -m http.server`, then open http://localhost:8000.

Maps © OpenStreetMap contributors; route from the OSRM demo server.
