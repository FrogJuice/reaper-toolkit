-- Step 5 FLAG test inside an isolated REAPER on a hidden desktop. Paths substituted by scripts/test-step5.ps1.
-- For every fixture: new track + item + TK Flag, set the project tempo, render (FLAG analyses the render pass),
-- trigger "Export flags", copy the export to <OUT>/exports/<name>.flags.json.
-- Then, on lead_s1: jump-to-flag, GLUE sidecar loading, state round trip (FX copy), a realtime playback pass,
-- a partial replay (must replace, not duplicate), undo history check; and lead_s1 again at 44.1 kHz.
-- Writes <OUT>/flag_result.txt (key=value).
local OUT = [[__OUT__]]
local FIX = [[__FIX__]]
local CASES = [[__CASES__]]   -- "name:bpm,name:bpm,..."
local EXP = OUT .. "/exports"
local FXNAME = "VST3: TK Flag (ReaperToolkit)"
reaper.RecursiveCreateDirectory(EXP, 0)

local log = {}
local function put(k, v) log[#log + 1] = k .. "=" .. tostring(v) end
local function finish()
  local f = io.open(OUT .. "/flag_result.txt", "w"); f:write(table.concat(log, "\n") .. "\n"); f:close()
  reaper.Main_OnCommand(40004, 0)
end
local co
local function step()
  local ok, err = coroutine.resume(co)
  if not ok then put("error", (tostring(err) .. " | " .. debug.traceback(co)):gsub("%c", " | ")); finish(); return end
  if coroutine.status(co) ~= "dead" then reaper.defer(step) end
end
local function wait(sec) local t = reaper.time_precise(); while reaper.time_precise() - t < sec do coroutine.yield() end end
local function wait_until(fn, timeout)
  local t = reaper.time_precise()
  while not fn() do
    if reaper.time_precise() - t > timeout then return false end
    coroutine.yield()
  end
  return true
end
local function exists(p) local f = io.open(p, "rb"); if f then f:close() return true end return false end
local function read(p) local f = io.open(p, "rb"); if not f then return nil end local s = f:read("a"); f:close(); return s end
local function write(p, s) local f = io.open(p, "wb"); f:write(s); f:close() end

local RPP = OUT .. "/flagtest.rpp"
local function setup_project(srate)
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE", srate, true)
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE_USE", 1, true)
  reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 1, true)
  reaper.GetSetProjectInfo(0, "RENDER_SRATE", srate, true)
  reaper.GetSetProjectInfo(0, "RENDER_CHANNELS", 2, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", "ZXZhdyAAAQ==", true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FILE", OUT .. "/renders", true)
end

local function clear_tracks()
  for i = reaper.CountTracks(0) - 1, 0, -1 do reaper.DeleteTrack(reaper.GetTrack(0, i)) end
end

local function params(tr, fx)
  local P = {}
  for i = 0, reaper.TrackFX_GetNumParams(tr, fx) - 1 do
    local _, n = reaper.TrackFX_GetParamName(tr, fx, i, "")
    P[n] = i
  end
  return P
end
local STATUS = OUT .. "/status"
-- counts come from the plugin's test-only status file (TK_FLAG_STATUS_DIR); FLAG never writes parameters
local function status(tr)
  local s = read(STATUS .. "/flag-status-" .. reaper.GetTrackGUID(tr):gsub("[{}]", "") .. ".json") or ""
  local t = {}
  for k, v in s:gmatch('"([%w_]+)":%s*([%d%.eE%-]+)') do t[k] = tonumber(v) end
  return t
end
local function stat(tr, key) return status(tr)[key] or -1 end

local function setup(name, bpm)
  clear_tracks()
  reaper.SetCurrentBPM(0, bpm, false)
  reaper.InsertTrackAtIndex(0, true)
  local tr = reaper.GetTrack(0, 0)
  reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", name, true)
  reaper.SetOnlyTrackSelected(tr)
  reaper.SetEditCurPos(0, false, false)
  reaper.InsertMedia(FIX .. "/" .. name .. ".wav", 0)
  local fx = reaper.TrackFX_AddByName(tr, FXNAME, false, -1)
  if fx < 0 then error("TK Flag not found") end
  local P = params(tr, fx)
  for _, need in ipairs({"Export flags (0->1)", "Clear live flags (0->1)", "Jump to flag #", "Show GLUE flags"}) do
    if not P[need] then error("missing parameter " .. need) end
  end
  return tr, fx, P
end

local nrender = 0
local function render(tag)
  nrender = nrender + 1
  reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", string.format("r%02d_%s", nrender, tag), true)
  local t = reaper.time_precise()
  reaper.Main_OnCommand(42230, 0)
  return reaper.time_precise() - t
end

local function export_path(tr)
  local g = reaper.GetTrackGUID(tr):gsub("[{}]", "")
  return OUT .. "/flagtest.tk-flags." .. g .. ".json"
end

local function export(tr, fx, P, dest)
  local path = export_path(tr)
  os.remove(path)
  local n0 = stat(tr, "exports")
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Export flags (0->1)"], 1)
  local ok = wait_until(function() return exists(path) and stat(tr, "exports") > n0 end, 20)
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Export flags (0->1)"], 0)
  if not ok then put("export_timeout_" .. dest, 1) return nil end
  wait(0.2)
  local s = read(path)
  write(EXP .. "/" .. dest .. ".flags.json", s)
  return s
end

local function play_range(sec)
  reaper.SetEditCurPos(0, false, false)
  reaper.OnPlayButton()
  local t0, tries = reaper.time_precise(), 1
  while true do
    if reaper.GetPlayState() & 1 == 1 and reaper.GetPlayPosition() >= sec then break end
    if reaper.time_precise() - t0 > 2 and reaper.GetPlayPosition() < 0.05 then
      if tries >= 10 then error("transport would not start") end
      reaper.OnStopButton(); reaper.SetEditCurPos(0, false, false); reaper.OnPlayButton()
      tries = tries + 1; t0 = reaper.time_precise()
    end
    coroutine.yield()
  end
  reaper.OnStopButton()
  put("play_tries_" .. string.format("%.0f", sec), tries)
end

co = coroutine.create(function()
  setup_project(48000)
  local _, projfn = reaper.EnumProjects(-1, "")
  put("project_file", projfn)
  if not projfn:lower():find("flagtest.rpp", 1, true) then error("test project not opened from " .. RPP) end
  wait(1.0)

  -- 1. every fixture, render pass
  local lead_bpm
  for item in CASES:gmatch("[^,]+") do
    local name, bpm = item:match("([^:]+):([%d%.]+)")
    bpm = tonumber(bpm)
    if name == "lead_s1" then lead_bpm = bpm end
    local tr, fx, P = setup(name, bpm)
    wait(0.3)
    local rt = render(name)
    put("render_sec_" .. name, string.format("%.3f", rt))
    export(tr, fx, P, name)
    put("shown_" .. name, stat(tr, "shown"))
  end

  -- 2. functional checks on lead_s1
  local tr, fx, P = setup("lead_s1", lead_bpm)
  wait(0.3)
  render("lead_func")
  local s = export(tr, fx, P, "lead_s1.func")
  local times = {}
  for v in (s or ""):gmatch('"time_start_s":%s*([%d%.eE%-]+)') do times[#times + 1] = tonumber(v) end
  put("func_flags", #times)
  -- jump to flag #3 via the host parameter (same code path as clicking row 3 in the list)
  reaper.SetEditCurPos(0, false, false)
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Jump to flag #"], 3 / 9999)
  wait_until(function() return math.abs(reaper.GetCursorPosition()) > 1e-9 end, 3)
  put("jump_expected", string.format("%.6f", times[3] or -1))
  put("jump_cursor", string.format("%.6f", reaper.GetCursorPosition()))
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Jump to flag #"], 7 / 9999)
  wait_until(function() return math.abs(reaper.GetCursorPosition() - (times[3] or 0)) > 1e-9 end, 3)
  put("jump2_expected", string.format("%.6f", times[7] or -1))
  put("jump2_cursor", string.format("%.6f", reaper.GetCursorPosition()))
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Jump to flag #"], 0)

  -- GLUE sidecar: 2 flags for this track, 1 for another track
  local shown0 = stat(tr, "shown")
  local g = reaper.GetTrackGUID(tr)
  local side = OUT .. "/flagtest.tk-analysis.json"
  write(side, [[{"format":"tk.analysis","version":1,"generated":"2026-11-20T00:00:00Z","generator":"step5-test",
"project":{"path":"flagtest.rpp"},"flags":[
{"id":"g001","track_guid":"]] .. g .. [[","time_start_s":2.0,"time_end_s":2.4,"type":"pitch","source":"audio_mono",
 "deviation":{"value":-31,"unit":"cents"},"confidence":0.9,"suggested_fix":{"kind":"take_pitch","amount":0.31,"unit":"semitones"}},
{"id":"g002","track_guid":"]] .. g .. [[","time_start_s":5.5,"time_end_s":5.52,"type":"timing","source":"audio_mono",
 "deviation":{"value":22,"unit":"ms"},"confidence":0.8,"suggested_fix":{"kind":"stretch_marker","amount":-0.022,"unit":"s"}},
{"id":"g003","track_guid":"{11111111-2222-3333-4444-555555555555}","time_start_s":1.0,"time_end_s":1.1,"type":"timing",
 "deviation":{"value":-18,"unit":"ms"},"confidence":0.7,"suggested_fix":{"kind":"none"}}]}]])
  local got = wait_until(function() return stat(tr, "sidecar") == 2 end, 8)
  put("sidecar_loaded", got and 1 or 0)
  wait(0.3)
  put("sidecar_shown_before", shown0)
  put("sidecar_shown_with", stat(tr, "shown"))
  put("sidecar_other", stat(tr, "sidecar_other"))
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Show GLUE flags"], 0)
  wait(0.5)
  put("sidecar_shown_hidden", stat(tr, "shown"))
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Show GLUE flags"], 1)
  reaper.TrackFX_Show(tr, fx, 3)   -- floating window on the hidden desktop, captured to PNG by the runner
  wait(3.5)
  reaper.TrackFX_Show(tr, fx, 2)
  os.remove(side)
  local gone = wait_until(function() return stat(tr, "sidecar") == 0 end, 8)
  put("sidecar_removed", gone and 1 or 0)
  wait(0.3)

  -- state round trip: copying the FX serialises and restores it (getState/setState)
  reaper.InsertTrackAtIndex(1, true)
  local trc = reaper.GetTrack(0, 1)
  reaper.TrackFX_CopyToTrack(tr, fx, trc, 0, false)
  wait(1.5)
  put("state_orig_shown", stat(tr, "shown"))
  put("state_copy_shown", stat(trc, "shown"))
  put("state_copy_notes", stat(trc, "notes"))
  put("state_orig_notes", stat(tr, "notes"))
  reaper.DeleteTrack(trc)

  -- realtime playback pass (no render), then a partial replay of the first 5 s
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Clear live flags (0->1)"], 1)
  wait(0.5)
  put("clear_notes_after", stat(tr, "notes"))
  reaper.TrackFX_SetParamNormalized(tr, fx, P["Clear live flags (0->1)"], 0)
  local len = reaper.GetMediaItemInfo_Value(reaper.GetTrackMediaItem(tr, 0), "D_LENGTH")
  wait(1.0)
  -- A named undo point right before playback: if FLAG made any parameter edit (= undo point) during the
  -- pass, it would no longer be the latest one.
  wait(2.0)   -- let REAPER commit the undo point of the test's own parameter changes above
  reaper.Undo_BeginBlock2(0)
  reaper.GetSetMediaTrackInfo_String(tr, "P_EXT:tk_step5", tostring(reaper.time_precise()), true)
  reaper.Undo_EndBlock2(0, "TK step5 marker", -1)
  wait(0.5)
  local undo_before = reaper.Undo_CanUndo2(0)
  play_range(len - 0.3)
  wait(2.5)   -- same settle time the control below needs to see a parameter-edit undo point
  local undo_after = reaper.Undo_CanUndo2(0)
  -- control: a parameter edit through the FX does replace the marker
  local idx = P["Show low-confidence flags"]
  reaper.TrackFX_SetParamNormalized(tr, fx, idx, 1); wait(0.3)
  reaper.TrackFX_SetParamNormalized(tr, fx, idx, 0); wait(2.5)
  put("undo_control", tostring(reaper.Undo_CanUndo2(0)))
  export(tr, fx, P, "lead_s1.realtime")
  play_range(5.0)
  wait(1.0)
  export(tr, fx, P, "lead_s1.replay")
  put("undo_before", tostring(undo_before))
  put("undo_after", tostring(undo_after))

  -- 3. lead_s1 with the project at 44.1 kHz (REAPER resamples the 48 kHz item; FLAG runs at 44.1 kHz)
  setup_project(44100)
  local tr2, fx2, P2 = setup("lead_s1", lead_bpm)
  wait(0.3)
  render("lead_44k")
  export(tr2, fx2, P2, "lead_s1.44k")
  put("done", 1)
  reaper.Main_SaveProject(0, false)   -- the test project only; avoids a save prompt on quit
  finish()
end)
reaper.defer(step)
