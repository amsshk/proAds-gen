#!/usr/bin/env python3
"""Render the same Studio shell for production review or a network-free preview."""
import argparse
import base64
import hashlib
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("output", type=Path)
parser.add_argument("--preview", action="store_true")
parser.add_argument("--reference-film", type=Path)
args = parser.parse_args()
if args.reference_film and not args.preview:
    parser.error("Reference film may only be included in the owner-private preview.")
src = root / "studio"
html = (src / "template.html").read_text(encoding="utf-8").replace(' nonce="%%NONCE%%"',"")
css = (src / "style.css").read_text(encoding="utf-8")
app = (src / "app.js").read_text(encoding="utf-8").replace(
    "/*PREVIEW_MODE*/ false", json.dumps(args.preview))
if args.reference_film:
    clip = base64.b64encode(args.reference_film.read_bytes()).decode()
    app = app.replace("/*PREVIEW_FILM*/ null", json.dumps("data:video/mp4;base64," + clip))
js = (src / "contract.js").read_text(encoding="utf-8") + "\n" + app
assert "</" + "script" not in js.lower()
if args.preview:
    digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    policy = ("default-src 'none'; style-src 'unsafe-inline'; img-src data: blob:; "
              "media-src data: blob:; connect-src 'none'; "
              "base-uri 'none'; form-action 'none'; script-src 'sha256-" + digest + "'")
    html = html.replace("<head>", '<head>\n<meta http-equiv="Content-Security-Policy" content="'+policy+'">', 1)
html = html.replace("/*STUDIO_CSS*/", css).replace("/*STUDIO_JS*/", js)
args.output.parent.mkdir(parents=True,exist_ok=True)
args.output.write_text(html, encoding="utf-8")
