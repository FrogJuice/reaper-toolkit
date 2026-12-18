-- Step 0 feasibility driver. Runs inside an isolated REAPER instance launched by
-- scripts/test-hello-in-reaper.ps1. Builds a throwaway project, loads TK Hello on a track,
-- triggers its GUI-thread REAPER-API probe, then checks that one undo reverts both edits.
local DIR = os.getenv("TK_TEST_DIR")
local PROBE = DIR .. "/probe_result.json"
local RESULT = DIR .. "/driver_result.txt"

local function log(s)
  local f = io.open(DIR .. "/driver.log", "a"); f:write(os.date("%H:%M:%S ") .. s .. "\n"); f:close()
end
local results = {}
local function rec(k, v) results[#results + 1] = k .. "=" .. tostring(v); log(k .. "=" .. tostring(v)) end
local function finish()
  local f = io.open(RESULT, "w"); f:write(table.concat(results, "\n") .. "\n"); f:close()
  reaper.Main_SaveProjectEx(0, DIR .. "/probe_project.rpp", 0)
  log("done; quitting")
  reaper.Main_OnCommand(40004, 0) -- File: Quit REAPER
end

log("driver started, REAPER " .. reaper.GetAppVersion())
rec("reaper_version", reaper.GetAppVersion())

reaper.InsertTrackAtIndex(0, true)
local tr = reaper.GetTrack(0, 0)
reaper.SetOnlyTrackSelected(tr)
reaper.SetEditCurPos(0, false, false)
reaper.InsertMedia(DIR .. "/tone.wav", 0)
local item = reaper.GetTrackMediaItem(tr, 0)
rec("item_inserted", item ~= nil)
if not item then finish() return end
reaper.SetMediaItemSelected(item, true)
local take = reaper.GetActiveTake(item)

local fx = reaper.TrackFX_AddByName(tr, "VST3:TK Hello", false, -1)
rec("fx_index", fx)
if fx < 0 then finish() return end
local _, fxname = reaper.TrackFX_GetFXName(tr, fx, "")
rec("fx_name", fxname)
reaper.TrackFX_Show(tr, fx, 3) -- floating window => editor exists on GUI thread

local probeParam = -1
for p = 0, reaper.TrackFX_GetNumParams(tr, fx) - 1 do
  local _, n = reaper.TrackFX_GetParamName(tr, fx, p, "")
  if n == "Run probe" then probeParam = p end
end
rec("probe_param", probeParam)

local undoBefore = reaper.Undo_CanUndo2(0)
os.remove(PROBE)
reaper.TrackFX_SetParam(tr, fx, probeParam, 1.0) -- plugin's message-thread timer picks this up

local t0 = reaper.time_precise()
local function wait()
  local f = io.open(PROBE, "r")
  if not f then
    if reaper.time_precise() - t0 > 15 then rec("probe_timeout", true) finish() return end
    reaper.defer(wait) return
  end
  local json = f:read("*a"); f:close()
  rec("probe_json", json)
  rec("markers_after_probe", reaper.GetTakeNumStretchMarkers(take))
  rec("pitch_after_probe", reaper.GetMediaItemTakeInfo_Value(take, "D_PITCH"))
  local undoDesc = reaper.Undo_CanUndo2(0)
  rec("undo_top", undoDesc)
  rec("undo_is_single_probe_step", undoDesc ~= undoBefore and undoDesc ~= nil
      and undoDesc:find("TK Hello probe") ~= nil)
  reaper.Undo_DoUndo2(0)
  rec("markers_after_undo", reaper.GetTakeNumStretchMarkers(take))
  rec("pitch_after_undo", reaper.GetMediaItemTakeInfo_Value(take, "D_PITCH"))
  rec("undo_top_after_undo", reaper.Undo_CanUndo2(0))
  finish()
end
reaper.defer(wait)
