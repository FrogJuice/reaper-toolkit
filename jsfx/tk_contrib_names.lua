-- TK Contrib: publish track names to the CONTRIB chart (optional).
-- REAPER 7.84 JSFX cannot read their own track name, so TK Contrib View shows "Track N"
-- unless the send has a typed label or this script is running. Run it once from the Action
-- list; it keeps the names current (every 0.5 s) until you run it again (toggle) or close REAPER.
-- It only writes into the TK_CONTRIB shared memory. It never changes the project.
-- Layout: shared/spec/contrib-v1.md (names table: 1024 entries x 33 slots, index = track + 1).
local HDR, NSLOT, STRIDE = 64, 128, 128
local NAMES_BASE = HDR + NSLOT * STRIDE
local NAME_STRIDE, NAME_MAX = 33, 32

local function publish()
  reaper.gmem_attach("TK_CONTRIB")
  local n = math.min(reaper.CountTracks(0), 1023)   -- entries 1..1023 (index = track + 1); entry 0 = master
  for t = 0, 1022 do
    local base = NAMES_BASE + (t + 1) * NAME_STRIDE
    local name = ""
    if t < n then
      local _, nm = reaper.GetSetMediaTrackInfo_String(reaper.GetTrack(0, t), "P_NAME", "", false)
      name = nm or ""
    end
    -- ASCII only (the JSFX draws single bytes); other characters become '?'
    name = name:gsub("[^\32-\126]", "?"):sub(1, NAME_MAX)
    reaper.gmem_write(base, #name)
    for i = 1, #name do reaper.gmem_write(base + i, name:byte(i)) end
  end
end

if TK_CONTRIB_NAMES_ONCE then publish() return end   -- used by the Step 4 test

local _, _, sec, cmd = reaper.get_action_context()
local running = true
reaper.SetToggleCommandState(sec, cmd, 1); reaper.RefreshToolbar2(sec, cmd)
local last = 0
local function loop()
  if not running then return end
  local now = reaper.time_precise()
  if now - last > 0.5 then publish(); last = now end
  reaper.defer(loop)
end
reaper.atexit(function()
  reaper.SetToggleCommandState(sec, cmd, 0); reaper.RefreshToolbar2(sec, cmd)
end)
loop()
