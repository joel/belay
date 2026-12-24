"""One update of one stack: back up, update, check, and on failure put everything back.

The live service and its copy go through this same function, so a rehearsal proves the real thing."""

import json
import pathlib

from .util import Fail, iso, now, write_private
from .util import words_of as words


class Fell(Fail):
    """The update failed. back: True = the old version is healthy again, False = it is not, None = nothing had changed."""

    def __init__(self, text, stage, back, logs=""):
        super().__init__(text)
        self.stage, self.back, self.logs = stage, back, logs


def hop(stack, pin, old, new, folder, base, stage, say, ready=600, stable=60, commands=(), spoil=None, meta=None):
    """pin(pins) sets the versions of the stack. spoil() is only for the drill: it damages the data and fails.

    Leaves its progress in the backup folder, so that recover() can finish the story after a power cut:
    backup.json = there is a way back; returned = it was used; done = the new version is healthy, never go back by itself."""
    folder = pathlib.Path(folder)
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    stage("backup")  # must be on record before anything stops

    def mark(name):
        try:
            stage(name)
        except Exception as e:
            say(f"cannot record the step: {words(e)}")

    try:
        stack.stop()
        saved = stack.save_data(folder)
        write_private(
            folder / "backup.json",
            json.dumps(
                {**(meta or {}), "old": old, "new": new, "saved": saved, "base": base, "at": iso(now())}, indent=1
            ),
        )
        say(f"backed up {len(saved)} data folder(s)" if saved else "it stores nothing; the old version is the backup")
    except Exception as e:
        try:
            stack.up()
            say(f"no backup, no update: {words(e)}")
            stack.healthy(base, ready, min(stable, 20), say)
        except Exception as e2:
            raise Fell(
                f"the backup failed: {words(e)}. It does not run well since: {words(e2)}", "backup", False
            ) from None
        raise Fell(f"the backup failed: {words(e)}", "backup", None) from None
    where = "update"
    try:
        mark("update")
        pin(new)
        for service, args in commands:
            say(f"running {' '.join(args)[:120]}")
            stack.once(service, args)
        stack.up()
        where = "check"
        mark("check")
        if spoil:
            stack.healthy(None, ready, 5, say)
            stack.stop()
            spoil()
            raise Fail("the forced failure of the drill")
        numbers = stack.healthy(base, ready, stable, say)
        (folder / "done").touch()
        return numbers
    except Exception as e:
        text, logs = words(e), ""
        say(f"failed: {text}")
        try:
            logs = stack.logs()
        except Exception as e2:
            say(f"no logs: {words(e2)}")
        mark("back")
        try:
            put_back(stack, pin, folder, say)
            stack.healthy(base, ready, min(stable, 30), say)
            say("the old version is back and healthy")
        except Exception as e2:
            say(f"going back failed: {words(e2)}")
            raise Fell(f"{text}. Going back failed too: {words(e2)}", where, False, logs) from None
        raise Fell(text, where, True, logs) from None


def put_back(stack, pin, folder, say):
    """Works from the backup folder alone. Restores the data at most once: 'returned' marks that the service may have written since."""
    folder = pathlib.Path(folder)
    b = json.loads((folder / "backup.json").read_text())
    if (folder / "done").exists():
        raise Fail("this update was finished; its backup would throw away what was written since")
    if (folder / "returned").exists():
        say("the data was already put back; only starting it")
    else:
        stack.stop()
        pin(b["old"])
        stack.restore_data(folder, b["saved"])
        say(
            f"data put back and compared with the backup: {len(b['saved'])} folder(s)"
            if b["saved"]
            else "the old version is set again"
        )
        (folder / "returned").touch()
    stack.up()
    return b
