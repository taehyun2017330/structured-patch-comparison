"""Render the slide deck locally (1920x1080 per slide) to check layout and overflow.
Usage: python render_slides.py <deck project dir with deck.json, deck.css, slides/> <out dir> <slide_figs dir>
Needs playwright + chromium (PLAYWRIGHT_BROWSERS_PATH)."""
import json, pathlib, sys
from playwright.sync_api import sync_playwright
A = pathlib.Path(sys.argv[1]); OUT = pathlib.Path(sys.argv[2]); FIG = pathlib.Path(sys.argv[3])
blobs = {"68f636fccd6fd8247f971bb9aeea1f85": "fig_method.png", "0ea1c56cda89c727bf71bd5a2ee6727f": "fig_heldout.png",
         "421265006a8b35477d06b7d826e6bd6d": "fig_models.png", "91ba00acaa38760b37969d5967f6501c": "fig_failures.png"}
deck = json.loads((A / "deck.json").read_text()); css = (A / "deck.css").read_text()
base = "body{margin:0}section{width:1920px;height:1080px;box-sizing:border-box;position:relative;overflow:hidden}h1,h2,h3,p,ul{margin:0}aside{display:none}"
OUT.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1920, "height": 1080})
    for i, sid in enumerate(deck["order"], 1):
        html = (A / "slides" / f"{sid}.html").read_text()
        for k, v in blobs.items():
            html = html.replace(f"/_blob/{k}", (FIG / v).as_uri())
        f = OUT / f"s{i:02d}_{sid}.html"
        f.write_text(f'<!DOCTYPE html><html><head><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@300..800&display=swap"><style>{css}{base}</style></head><body>{html}</body></html>')
        pg.goto(f.as_uri()); pg.wait_for_timeout(700)
        over = pg.evaluate("""() => { const s=document.querySelector('section'); const r=s.getBoundingClientRect(); let o=[];
          s.querySelectorAll('*').forEach(e=>{const q=e.getBoundingClientRect(); if(q.width&&(q.bottom>r.bottom-0.5||q.right>r.right+0.5)) o.push(e.tagName)}); return o.slice(0,4)}""")
        pg.screenshot(path=str(OUT / f"s{i:02d}_{sid}.png"))
        print(i, sid, "OVERFLOW " + str(over) if over else "ok")
    b.close()
