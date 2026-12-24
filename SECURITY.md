# Security

## Reporting

Please use "Report a vulnerability" under the Security tab of this repository, not a public issue.

## What to know before you run it

- **The engine is as powerful as root**, because it uses Docker. Anybody who can write `belay.yml` or talk to its socket controls your updates.
- **The web page has no such power.** It runs without Docker, as its own user, and can only pass on the actions listed in `belay/api.py`. Somebody who
  gets through the password could start, skip or take back updates that Belay offers. They could not run a command or choose an image.
- **Keep the page in your own network or VPN.** It has one password, stored with scrypt, and it slows down guessing. It has no second factor.
- **Backups and copies hold your data.** Their folders are readable by the engine's user only. Copies are deleted right after use.
- **Updates come from your publishers.** Belay pins exact checksums, but it cannot know whether a publisher was hacked. The three days of waiting help a little.
- **Release notes are untrusted text.** The page shows them without running anything in them. The reader has no tools except reading, and its answer
  is checked against a short list.
- **The copy is separate, not a prison.** It has no network and no access to live data, but it runs on the same kernel as everything else.
