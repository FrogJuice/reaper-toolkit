-- Step 6 FLAG-MIDI test inside an isolated REAPER on a hidden desktop. Substituted by scripts/test-step6.ps1.
-- Three MIDI tracks (Lead/Bass/Keys) from planted-error .mid files, TK Flag on each, ReaSynth AFTER FLAG on Lead.
-- Checks: MIDI flags per track (exports), detected key, user-set key, key off, GLUE clash sidecar (via the GLUE CLI),
-- live rescan after a MIDI edit (+ undo), jump, and MIDI pass-through to the instrument (renders with/without FLAG).
local OUT = [[__OUT__]]
local FIX = [[__FIX__]]
local PY = [[__PY__]]
local EXP = OUT .. "/exports"
local STATUS = OUT .. "/status"
local FXNAME = "VST3: TK Flag (ReaperToolkit)"
reaper.RecursiveCreateDirectory(EXP, 0)

local log = {}
local function put(k, v) log[#log + 1] = k .. "=" .. tostring(v) end
local function finish()
  local f = io.open(OUT .. "/midi_result.txt", "w"); f:write(table.concat(log, "\n") .. "\n"); f:close()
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
  while not fn() do if reaper.time_precise() - t > timeout then return false end coroutine.yield() end
  return true
end
local function exists(p) local f = io.open(p, "rb"); if f then f:close() return true end return false end
local function read(p) local f = io.open(p, "rb"); if not f then return nil end local s = f:read("a"); f:close(); return s end
local function write(p, s) local f = io.open(p, "wb"); f:write(s); f:close() end
local function status(tr)
  local s = read(STATUS .. "/flag-status-" .. reaper.GetTrackGUID(tr):gsub("[{}]", "") .. ".json") or ""
  local t = {}
  for k, v in s:gmatch('"([%w_]+)":%s*([%d%.eE%-]+)') do t[k] = tonumber(v) end
  for k, v in s:gmatch('"([%w_]+)":%s*"([^"]*)"') do t[k] = v end
  return t
end
local function stat(tr, key) return status(tr)[key] or 0 end
local function params(tr, fx)
  local P = {}
  for i = 0, reaper.TrackFX_GetNumParams(tr, fx) - 1 do local _, n = reaper.TrackFX_GetParamName(tr, fx, i, ""); P[n] = i end
  return P
end
local _, projfn = reaper.EnumProjects(-1, "")
local stem = projfn:match("([^/\\]+)%.[Rr][Pp][Pp]$")
local dir = projfn:match("^(.*)[/\\]")

local nrender = 0
local function render(tag)
  nrender = nrender + 1
  reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", string.format("m%02d_%s", nrender, tag), true)
  reaper.Main_OnCommand(42230, 0)
end

co = coroutine.create(function()
  if not projfn:lower():find("miditest.rpp", 1, true) then error("test project not opened") end
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 48000, true)
  reaper.GetSetProjectInfo(0, "PROJECT_SRATE_USE", 1, true)
  reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 1, true)
  reaper.GetSetProjectInfo(0, "RENDER_SRATE", 48000, true)
  reaper.GetSetProjectInfo(0, "RENDER_CHANNELS", 2, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", "ZXZhdyAAAQ==", true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FILE", OUT .. "/renders", true)
  reaper.SetCurrentBPM(0, 100, false)

  local T, FX, PP = {}, {}, {}
  for i, name in ipairs({"Lead", "Bass", "Keys"}) do
    reaper.InsertTrackAtIndex(i - 1, true)
    local tr = reaper.GetTrack(0, i - 1)
    reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", name, true)
    reaper.SetOnlyTrackSelected(tr)
    reaper.SetEditCurPos(0, false, false)
    reaper.InsertMedia(FIX .. "/" .. name:lower() .. ".mid", 0)
    local fx = reaper.TrackFX_AddByName(tr, FXNAME, false, -1)
    if fx < 0 then error("TK Flag not found") end
    T[name], FX[name], PP[name] = tr, fx, params(tr, fx)
    put("items_" .. name, reaper.CountTrackMediaItems(tr))
  end
  local synth = reaper.TrackFX_AddByName(T.Lead, "ReaSynth", false, -1)
  put("reasynth_index", synth)
  reaper.Main_SaveProject(0, false)

  for name, tr in pairs(T) do
    wait_until(function() return stat(tr, "midi_notes") > 0 end, 10)
  end
  wait(1.0)
  for name, tr in pairs(T) do
    local s = status(tr)
    put("notes_" .. name, s.midi_notes)
    put("key_" .. name, s.detected_key)
    put("keyconf_" .. name, s.detected_key_confidence)
    put("n_timing_" .. name, s.n_midi_timing or 0)
    put("n_ook_" .. name, s.n_midi_out_of_key or 0)
  end

  -- exports (one per track)
  local function export(name, dest)
    local tr, fx, P = T[name], FX[name], PP[name]
    local path = dir .. "/" .. stem .. ".tk-flags." .. reaper.GetTrackGUID(tr):gsub("[{}]", "") .. ".json"
    os.remove(path)
    local n0 = stat(tr, "exports")
    reaper.TrackFX_SetParamNormalized(tr, fx, P["Export flags (0->1)"], 1)
    local ok = wait_until(function() return exists(path) and stat(tr, "exports") > n0 end, 15)
    reaper.TrackFX_SetParamNormalized(tr, fx, P["Export flags (0->1)"], 0)
    if ok then write(EXP .. "/" .. dest .. ".flags.json", read(path)) else put("export_timeout_" .. dest, 1) end
    wait(0.2)
  end
  for _, name in ipairs({"Lead", "Bass", "Keys"}) do export(name, name) end

  -- GLUE clash analysis through the sidecar: map tracks -> GUIDs and run the GLUE CLI
  local m = {}
  for _, name in ipairs({"Lead", "Bass", "Keys"}) do
    local tr = T[name]
    local item = reaper.GetTrackMediaItem(tr, 0)
    local _, ig = reaper.GetSetMediaItemInfo_String(item, "GUID", "", false)
    local _, tg = reaper.GetSetMediaItemTakeInfo_String(reaper.GetActiveTake(item), "GUID", "", false)
    m[#m + 1] = string.format('{"name":"%s","guid":"%s","mid":"%s/%s.mid","item_guid":"%s","take_guid":"%s"}',
      name, reaper.GetTrackGUID(tr), FIX, name:lower(), ig, tg)
  end
  write(OUT .. "/tracks.json", "[" .. table.concat(m, ",") .. "]")
  local side = dir .. "/" .. stem .. ".tk-analysis.json"
  local cmd = string.format('"%s" -m tk_glue.midi_analysis sidecar --map "%s/tracks.json" --out "%s" --bpm 100 --types clash --project "%s"',
    PY, OUT, side, projfn)
  local res = reaper.ExecProcess(cmd, 60000) or "nil"
  put("glue_exec", (res:gsub("%c", " | ")))
  local ok = wait_until(function() return stat(T.Lead, "n_glue_clash") > 0 and stat(T.Keys, "n_glue_clash") > 0 end, 10)
  put("clash_loaded", ok and 1 or 0)
  for name, tr in pairs(T) do put("n_glue_clash_" .. name, stat(tr, "n_glue_clash")) end

  -- user-set key (C major) on Lead, then Off, then back to Auto
  local P = PP.Lead
  local function setkey(idx) reaper.TrackFX_SetParamNormalized(T.Lead, FX.Lead, P["Key (MIDI)"], idx / 25); wait(0.8) end
  setkey(2)
  put("lead_key_set", status(T.Lead).key)
  put("n_ook_lead_cmajor", stat(T.Lead, "n_midi_out_of_key"))
  setkey(1)
  put("n_ook_lead_off", stat(T.Lead, "n_midi_out_of_key"))
  setkey(0)
  put("n_ook_lead_auto", stat(T.Lead, "n_midi_out_of_key"))

  -- live rescan: move the first on-grid lead note 40 ms late (one undo block), then undo
  local take = reaper.GetActiveTake(reaper.GetTrackMediaItem(T.Lead, 0))
  local before = stat(T.Lead, "n_midi_timing")
  local moved = -1
  local _, nn = reaper.MIDI_CountEvts(take)
  for i = 0, nn - 1 do
    local _, sel, mu, sp, ep, ch, pi, ve = reaper.MIDI_GetNote(take, i)
    local qn = reaper.TimeMap2_timeToQN(0, reaper.MIDI_GetProjTimeFromPPQPos(take, sp))
    if math.abs(qn * 4 - math.floor(qn * 4 + 0.5)) < 1e-6 then
      local dt = reaper.MIDI_GetPPQPosFromProjTime(take, reaper.MIDI_GetProjTimeFromPPQPos(take, sp) + 0.040) - sp
      reaper.Undo_BeginBlock2(0)
      reaper.MIDI_SetNote(take, i, sel, mu, sp + dt, ep + dt, ch, pi, ve, false)
      reaper.Undo_EndBlock2(0, "TK step6 move note", -1)
      moved = i
      break
    end
  end
  wait(1.5)
  put("rescan_moved_index", moved)
  put("rescan_before", before)
  put("rescan_after_edit", stat(T.Lead, "n_midi_timing"))
  reaper.Main_OnCommand(40029, 0)  -- undo
  wait(1.5)
  put("rescan_after_undo", stat(T.Lead, "n_midi_timing"))

  -- jump to flag #1 on Lead
  reaper.SetEditCurPos(30, false, false)
  reaper.TrackFX_SetParamNormalized(T.Lead, FX.Lead, P["Jump to flag #"], 1 / 9999)
  wait(0.8)
  put("jump_cursor", string.format("%.6f", reaper.GetCursorPosition()))
  reaper.TrackFX_SetParamNormalized(T.Lead, FX.Lead, P["Jump to flag #"], 0)

  -- MIDI pass-through: render with FLAG before ReaSynth, then without FLAG
  render("with_flag")
  reaper.TrackFX_Delete(T.Lead, FX.Lead)
  wait(0.3)
  render("without_flag")
  put("done", 1)
  reaper.Main_SaveProject(0, false)
  finish()
end)
reaper.defer(step)
