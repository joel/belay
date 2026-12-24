"""Messages to the owner. A message that cannot be sent never stops an update."""

import json
import pathlib

from .util import Fail, fetch


def telegram(c, text):
    if c.get("token_file"):
        token = pathlib.Path(c["token_file"]).read_text().strip()
    elif c.get("token_json"):  # a JSON file that another program owns, and the path inside it
        token = json.loads(pathlib.Path(c["token_json"]).read_text())
        for k in c["token_path"]:
            token = token[k]
    else:
        raise Fail("no token_file")
    fetch(
        f"https://api.telegram.org/bot{token}/sendMessage",
        {"Content-Type": "application/json"},
        json.dumps({"chat_id": str(c["chat"]), "text": text[:3900]}).encode(),
    )


def ntfy(c, text):
    headers = {"Title": "Belay"}
    if c.get("token_file"):
        headers["Authorization"] = "Bearer " + pathlib.Path(c["token_file"]).read_text().strip()
    fetch(c["url"], headers, text.encode())


def webhook(c, text):
    fetch(c["url"], {"Content-Type": "application/json"}, json.dumps({"text": text}).encode())


WAYS = {"telegram": telegram, "ntfy": ntfy, "webhook": webhook}


def send(conf, text, say):
    ok = True
    for way, c in conf.items():
        try:
            WAYS[way](c, text)
        except Exception as e:  # the text of the error can hold the token
            say(f"the {way} message was not sent: {type(e).__name__}")
            ok = False
    return ok
