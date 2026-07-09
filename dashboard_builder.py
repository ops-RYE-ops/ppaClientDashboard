"""
dashboard_builder.py — pour the data into the locked HTML template.

Deterministic: template.html is fixed (design + logic), and we inject a single
JSON blob plus the client name. No LLM here, so every dashboard is identical in
look and correct by construction.
"""

import json
import pathlib

TEMPLATE = pathlib.Path(__file__).parent / "template.html"


def build_html(rye_data):
    """rye_data: the dict from compute.build_rye_data(). Returns HTML string."""
    html = TEMPLATE.read_text()
    html = html.replace("/*__RYE_DATA__*/{}", json.dumps(rye_data))
    html = html.replace("{{CLIENT}}", rye_data.get("client", "Client"))
    return html
