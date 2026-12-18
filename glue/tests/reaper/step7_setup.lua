-- Step 7 test project, built inside the isolated hidden REAPER, then the GLUE bridge is started.
-- Substituted by scripts/test-step7.ps1: __FIX__ (fixtures), __BRIDGE__ (tk_bridge.lua), __OUT__.
local FIX = [[__FIX__]]
local BRIDGE = [[__BRIDGE__]]
local OUT = [[__OUT__]]

local function log(s) local f = io.open(OUT .. "/setup_log.txt", "a"); f:write(s .. "\n"); f:close() end
reaper.Undo_BeginBlock2(0)   -- the whole setup is one undo point, so REAPER's undo history captures it
local ok, err = pcall(function()
  local _, projfn = reaper.EnumProjects(-1, "")
  if not projfn:lower():find([[__RPPNAME__]], 1, true) then error("test project not opened: " .. projfn) end
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 48000, true)
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE_USE", 1, true)
  reaper.SetCurrentBPM(0, 100, false)
  -- a recognisable render setup, so the test can check GLUE restores it after rendering stems
  reaper.GetSetProjectInfo_String(0, "RENDER_FILE", "C:/user-render-folder", true)
  reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", "my_song_$project", true)
  reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, true)
  local tracks = {
    { "Lead", FIX .. "/lead.wav" }, { "Bass", FIX .. "/bass.wav" }, { "Drums", FIX .. "/drums.wav" },
    { "Pad", FIX .. "/pad.wav" }, { "Synth Lead", FIX .. "/midi/lead.mid", true }, { "Synth Bass", FIX .. "/midi/bass.mid", true },
    { "Keys", FIX .. "/midi/keys.mid", true },
  }
  for i, t in ipairs(tracks) do
    reaper.InsertTrackAtIndex(i - 1, true)
    local tr = reaper.GetTrack(0, i - 1)
    reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", t[1], true)
    reaper.SetOnlyTrackSelected(tr)
    reaper.SetEditCurPos(0, false, false)
    reaper.InsertMedia(t[2], 0)
    if t[3] then reaper.TrackFX_AddByName(tr, "ReaSynth", false, -1) end
    reaper.SetMediaTrackInfo_Value(tr, "D_VOL", 0.5)
  end
  -- user selection to be preserved: tracks 2 and 5 selected
  for i = 0, reaper.CountTracks(0) - 1 do reaper.SetTrackSelected(reaper.GetTrack(0, i), i == 1 or i == 4) end
  log("setup ok")
end)
reaper.Undo_EndBlock2(0, "TK test setup", -1)
reaper.Main_SaveProject(0, false)
if not ok then log("setup error: " .. tostring(err)) end
dofile(BRIDGE)
