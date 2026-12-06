# Working on freeloop

Keep the loop small enough to explain. Prefer a clear event and a regression test over a new service, a hidden retry, or another layer of prompting. Make routine work quiet, failures visible, and the user's next action obvious. Type can be playful when idle; never disguise a failure, charge, or approval behind a joke.

## Map

- `src/freeloop/agent.py` owns the run loop. `backends.py`, `openrouter.py` and `chatgpt.py` adapt provider requests. Never silently change models or billing routes.
- `session.py`, `transcript.py` and `rpc.py` own durable state and the JSON-lines contract. Keep stdout machine-readable in RPC mode. Preserve resume, cancellation, and lock semantics.
- `tui/src/` renders events and collects input. Treat narrow panes, keyboard-only use, paste, and interrupted work as ordinary paths. Confirm a decision only after intentional user input.
- `skills/office/` is optional and user-invoked. Keep team orchestration out of the default prompt. Serialize edits/landings when work overlaps.
- `site/public/` is a static site: an interactive expression pad, local assets, no tracking or provider calls. Keep the kaomoji and keycap colors aligned with `docs/brand.md`. `site/wrangler.jsonc` targets only `freeloop.oktami.com`.
- `package.json`, `bin/freeloop` and `scripts/check-package.sh` define the installable CLI. Keep packaged files allowlisted; don't include user configuration, credentials or build caches.

## Working agreement

1. Inspect the code and tests for the affected behavior; describe what a user would notice. Keep the patch focused and preserve existing local work.
2. Use temporary homes, workdirs and the scripted local providers under `tests/`. Don't use a real subscription, private transcript, production account or secret in a test. New default Python features should use the standard library.
3. Run focused regressions, then the README's Python, TUI and package checks. For UI changes, exercise a narrow pane and a normal terminal. Keep help and `docs/guide.md` aligned with reality.
4. Review the diff, the packed tarball's file list, and third-party notices before release. Never publish upstream, alter DNS, push tags or overwrite a live release without explicit authorization. For a release, see [the checklist](docs/release.md).
