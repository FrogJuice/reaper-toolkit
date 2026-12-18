-- Step 9 test project (hidden REAPER): FLAG on an audio track and two MIDI tracks, TK Master on the master track,
-- then the GLUE bridge starts. Substituted by scripts/test-step9.ps1.
local FIX = [[__FIX__]]
local BRIDGE = [[__BRIDGE__]]
local OUT = [[__OUT__]]
local function log(s) local f = io.open(OUT .. "/setup_log.txt", "a"); f:write(s .. "\n"); f:close() end
reaper.Undo_BeginBlock2(0)
local ok, err = pcall(function()
  local _, projfn = reaper.EnumProjects(-1, "")
  if not projfn:lower():find("step9test.rpp", 1, true) then error("test project not opened: " .. projfn) end
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 48000, true)
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE_USE", 1, true)
  reaper.SetCurrentBPM(0, 100, false)
  local tracks = {
    { "Lead", FIX .. "/lead.wav", false, true }, { "Bass", FIX .. "/bass.wav", false, false },
    { "Synth Lead", FIX .. "/midi/lead.mid", true, true }, { "Keys", FIX .. "/midi/keys.mid", true, true },
  }
  for i, t in ipairs(tracks) do
    reaper.InsertTrackAtIndex(i - 1, true)
    local tr = reaper.GetTrack(0, i - 1)
    reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", t[1], true)
    reaper.SetOnlyTrackSelected(tr)
    reaper.SetEditCurPos(0, false, false)
    reaper.InsertMedia(t[2], 0)
    if t[4] then
      if reaper.TrackFX_AddByName(tr, "VST3: TK Flag (ReaperToolkit)", false, -1) < 0 then error("TK Flag not found") end
    end
    if t[3] then reaper.TrackFX_AddByName(tr, "ReaSynth", false, -1) end
    reaper.SetMediaTrackInfo_Value(tr, "D_VOL", 0.5)
  end
  if reaper.TrackFX_AddByName(reaper.GetMasterTrack(0), "VST3: TK Master (ReaperToolkit)", false, -1) < 0 then error("TK Master not found") end
  log("setup ok")
end)
reaper.Undo_EndBlock2(0, "TK test setup", -1)
reaper.Main_SaveProject(0, false)
if not ok then log("setup error: " .. tostring(err)) end
dofile(BRIDGE)
