# Running dev plugins in a dedicated process (crash isolation)

**How to set it (per plugin, applies to new instances):**
1. Open the FX browser (`View > FX browser` or Add FX on any track).
2. Find the plugin (e.g. "TK Hello (ReaperToolkit)").
3. Right-click it, choose **Run as**, then **Dedicated process**.
   - *Dedicated process*: each instance runs in its own host process. A crash kills only that
     process, and REAPER keeps running so you can save.
   - *Separate process*: all plugins set to this share one bridge process. That uses less RAM,
     but one crash takes all of them down.
   - *Automatic (default)*: runs in-process with REAPER.
4. Re-insert the plugin (or reload the project) so the new mode applies.

**Also recommended:** In `Options > Preferences > Plug-ins > Compatibility`, untick
"Terminate REAPER immediately if a plugin corrupts the process heap".

Sources: reaper.blog ("run plugin as dedicated process"), MixWave REAPER troubleshooting,
homerecording.com forum. This was not verified by automation: I found no API or config key
that sets the mode, so I couldn't script it.

## Important interaction with the REAPER API (FLAG/Step 9)
**Unverified (inference):** a bridged plugin probably cannot use REAPER's native API.
`getReaperApi()` returns function pointers that live in REAPER's own address space. Another
process can't call them unless REAPER's bridge supplies proxies, and I have no evidence that
it does.

**Plan:** build and test under Dedicated process. Use FLAG's native "nudge" edits only in
Automatic (in-process) mode. Plugins already handle a missing `IReaperHostApplication` safely:
the probe reports it, and features fall back to "jump to and select the item".

**One-minute manual check (please run):** Set TK Hello to Dedicated process, insert it on a
track that has an item, open its window, and click "Run REAPER API probe". The text box shows
either `"status": "ok"` (the API works bridged) or `no IReaperHostApplication` / missing
functions (it doesn't).
