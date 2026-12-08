"""Putting a value into the page: as HTML text, or as JSON inside a <script>.

ONE OWNER FOR EACH, because there were four `esc()` helpers and they disagreed.
chemistry.py and panels.py printed None as nothing; scenes_ui.py printed it as
the word "None"; schedule_ui.py was `html.escape` itself, which raises on None
and on a number. The same value could reach the page as "", "None" or a
traceback depending on which tab drew it. seams.py now refuses a fifth copy.

AND JSON IN A SCRIPT ELEMENT IS NOT JUST JSON. Inside `<script>` the HTML
parser ends the element at the first `</`, whatever the `type` says, so a saved
pool shape holding the string `</script>` closed the data block early: the JSON
check in render.check_page raised and BOTH builds refused to render. panels.py
already escaped the dose ledger this way; the saved shape did not. `\\/` is a
legal JSON escape for `/`, so the parsed value is unchanged.
"""

import html
import json


def esc(v):
    """A value as HTML text, attribute-safe. None is absent, not the word."""
    return html.escape("" if v is None else str(v), quote=True)


def script_json(obj, **kw):
    """`obj` as JSON that cannot end the <script> element it is written into."""
    return json.dumps(obj, **kw).replace("</", "<\\/")
