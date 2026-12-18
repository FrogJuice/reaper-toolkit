-- TK bridge (GLUE <-> REAPER), file-based, no network. Load once per REAPER session as an action
-- (Actions > Load ReaScript > tk_bridge.lua, then run it; run again to stop). GLUE writes
-- <dir>/req/<id>.json; this script runs the command on REAPER's main thread and writes <dir>/resp/<id>.json.
-- <dir> = $TK_BRIDGE_DIR, else %USERPROFILE%\.reaper-toolkit\bridge (not under AppData: some apps, e.g. the Claude
-- desktop app, see a private copy of AppData, so a bridge folder there would not be shared with REAPER).
--
-- Read-only commands never change the project. The only commands that edit it (set_markers, apply_fixes) are
-- non-destructive, touch only what they are given, make exactly ONE undo point, and support dry_run (report
-- what would change, change nothing). Spec: shared/spec/bridge-v1.md.
local VERSION = 1
local DIR = os.getenv("TK_BRIDGE_DIR")
if not DIR or DIR == "" then DIR = (os.getenv("USERPROFILE") or ".") .. "/.reaper-toolkit/bridge" end
DIR = DIR:gsub("\\", "/")
reaper.RecursiveCreateDirectory(DIR .. "/req", 0)
reaper.RecursiveCreateDirectory(DIR .. "/resp", 0)

---------------------------------------------------------------- JSON (minimal, UTF-8 passthrough)
local json = {}
local function esc(s)
  return (s:gsub('[%c"\\]', function(c)
    local m = { ['"'] = '\\"', ['\\'] = '\\\\', ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t' }
    return m[c] or string.format("\\u%04x", c:byte())
  end))
end
local function is_array(t)
  if next(t) == nil then return getmetatable(t) == json.array_mt end
  local n = 0
  for k in pairs(t) do if type(k) ~= "number" then return false end n = n + 1 end
  return n == #t
end
json.array_mt = {}
function json.array(t) return setmetatable(t or {}, json.array_mt) end
function json.encode(v)
  local t = type(v)
  if v == nil or v == json.null then return "null"
  elseif t == "boolean" then return tostring(v)
  elseif t == "number" then
    if v ~= v or v == math.huge or v == -math.huge then return "null" end
    if math.type(v) == "integer" then return tostring(v) end
    return string.format("%.17g", v)
  elseif t == "string" then return '"' .. esc(v) .. '"'
  elseif t == "table" then
    local out = {}
    if is_array(v) then
      for i = 1, #v do out[i] = json.encode(v[i]) end
      return "[" .. table.concat(out, ",") .. "]"
    end
    for k, x in pairs(v) do out[#out + 1] = '"' .. esc(tostring(k)) .. '":' .. json.encode(x) end
    return "{" .. table.concat(out, ",") .. "}"
  end
  error("cannot encode " .. t)
end
json.null = setmetatable({}, { __tostring = function() return "null" end })
function json.decode(s)
  local i = 1
  local function ws() i = s:find("[^ \t\r\n]", i) or #s + 1 end
  local val
  local function str()
    i = i + 1
    local out = {}
    while true do
      local c = s:sub(i, i)
      if c == '"' then i = i + 1 break end
      if c == "\\" then
        local n = s:sub(i + 1, i + 1)
        local m = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t", ['"'] = '"', ["\\"] = "\\", ["/"] = "/" }
        if n == "u" then
          local cp = tonumber(s:sub(i + 2, i + 5), 16); out[#out + 1] = utf8.char(cp); i = i + 6
        else out[#out + 1] = m[n]; i = i + 2 end
      else
        local j = s:find('["\\]', i)
        out[#out + 1] = s:sub(i, j - 1); i = j
      end
    end
    return table.concat(out)
  end
  function val()
    ws()
    local c = s:sub(i, i)
    if c == "{" then
      i = i + 1; local o = {}; ws()
      if s:sub(i, i) == "}" then i = i + 1 return o end
      while true do
        ws(); local k = str(); ws(); i = i + 1 -- :
        o[k] = val(); ws()
        local d = s:sub(i, i); i = i + 1
        if d == "}" then return o end
      end
    elseif c == "[" then
      i = i + 1; local a = json.array(); ws()
      if s:sub(i, i) == "]" then i = i + 1 return a end
      while true do
        a[#a + 1] = val(); ws()
        local d = s:sub(i, i); i = i + 1
        if d == "]" then return a end
      end
    elseif c == '"' then return str()
    elseif s:sub(i, i + 3) == "true" then i = i + 4 return true
    elseif s:sub(i, i + 4) == "false" then i = i + 5 return false
    elseif s:sub(i, i + 3) == "null" then i = i + 4 return nil
    else
      local j = s:find("[,%]} \t\r\n]", i) or #s + 1
      local n = tonumber(s:sub(i, j - 1)); i = j
      return n
    end
  end
  return val()
end

---------------------------------------------------------------- helpers
local function read(p) local f = io.open(p, "rb"); if not f then return nil end local s = f:read("a"); f:close(); return s end
local function write_atomic(p, s)
  local tmp = p .. ".tmp"
  local f = assert(io.open(tmp, "wb")); f:write(s); f:close()
  os.remove(p); os.rename(tmp, p)
end
local function guid_track(g)
  for i = 0, reaper.CountTracks(0) - 1 do
    local tr = reaper.GetTrack(0, i)
    if reaper.GetTrackGUID(tr):upper() == g:upper() then return tr end
  end
end
local function item_guid(it) local _, g = reaper.GetSetMediaItemInfo_String(it, "GUID", "", false) return g end
local function take_guid(tk) local _, g = reaper.GetSetMediaItemTakeInfo_String(tk, "GUID", "", false) return g end
local function find_take(g)
  for i = 0, reaper.CountMediaItems(0) - 1 do
    local it = reaper.GetMediaItem(0, i)
    for k = 0, reaper.CountTakes(it) - 1 do
      local tk = reaper.GetTake(it, k)
      if tk and take_guid(tk):upper() == g:upper() then return tk, it end
    end
  end
end
local function find_item(g)
  for i = 0, reaper.CountMediaItems(0) - 1 do
    local it = reaper.GetMediaItem(0, i)
    if item_guid(it):upper() == g:upper() then return it end
  end
end

---------------------------------------------------------------- commands
local C = {}
local stop = false

function C.ping() return { version = VERSION, reaper = reaper.GetAppVersion() } end

function C.project_info()
  local _, fn = reaper.EnumProjects(-1, "")
  local ts_num, ts_den, bpm = reaper.TimeMap_GetTimeSigAtTime(0, 0)
  return { path = fn, tempo_bpm = reaper.Master_GetTempo(), time_signature = ts_num .. "/" .. ts_den,
           length_s = reaper.GetProjectLength(0), srate = reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 0, false),
           state_change_count = reaper.GetProjectStateChangeCount(0) }
end

function C.list_tracks()
  local out = json.array()
  for i = 0, reaper.CountTracks(0) - 1 do
    local tr = reaper.GetTrack(0, i)
    local _, name = reaper.GetTrackName(tr)
    local items = json.array()
    for k = 0, reaper.CountTrackMediaItems(tr) - 1 do
      local it = reaper.GetTrackMediaItem(tr, k)
      local tk = reaper.GetActiveTake(it)
      local e = { guid = item_guid(it), pos = reaper.GetMediaItemInfo_Value(it, "D_POSITION"),
                  len = reaper.GetMediaItemInfo_Value(it, "D_LENGTH"), muted = reaper.GetMediaItemInfo_Value(it, "B_MUTE") > 0.5 }
      if tk then
        e.take_guid = take_guid(tk)
        e.is_midi = reaper.TakeIsMIDI(tk)
        e.take_offset = reaper.GetMediaItemTakeInfo_Value(tk, "D_STARTOFFS")
        e.playrate = reaper.GetMediaItemTakeInfo_Value(tk, "D_PLAYRATE")
        e.pitch = reaper.GetMediaItemTakeInfo_Value(tk, "D_PITCH")
        e.stretch_markers = reaper.GetTakeNumStretchMarkers(tk)
        local src = reaper.GetMediaItemTake_Source(tk)
        e.source = src and reaper.GetMediaSourceFileName(src, "") or ""
      end
      items[#items + 1] = e
    end
    out[#out + 1] = { index = i, number = i + 1, name = name, guid = reaper.GetTrackGUID(tr),
                      muted = reaper.GetMediaTrackInfo_Value(tr, "B_MUTE") > 0.5, items = items }
  end
  return out
end

function C.tempo_map()
  local m = json.array()
  for i = 0, reaper.CountTempoTimeSigMarkers(0) - 1 do
    local _, t, measure, beat, bpm, num, den, linear = reaper.GetTempoTimeSigMarker(0, i)
    m[#m + 1] = { time = t, qn = reaper.TimeMap2_timeToQN(0, t), bpm = bpm, num = num, den = den, linear = linear }
  end
  return { markers = m, default_bpm = reaper.Master_GetTempo() }
end

function C.times_to_qn(a)
  local qn, bpm = json.array(), json.array()
  for i, t in ipairs(a.times or {}) do
    qn[i] = reaper.TimeMap2_timeToQN(0, t)
    bpm[i] = reaper.TimeMap2_GetDividedBpmAtTime(0, t)
  end
  return { qn = qn, bpm = bpm }
end

function C.midi_notes(a)
  local tk = find_take(a.take_guid)
  if not tk or not reaper.TakeIsMIDI(tk) then error("no MIDI take " .. tostring(a.take_guid)) end
  local _, n = reaper.MIDI_CountEvts(tk)
  local notes = json.array()
  local q0 = reaper.MIDI_GetPPQPosFromProjQN(tk, 0)
  local tpq = reaper.MIDI_GetPPQPosFromProjQN(tk, 1) - q0
  for i = 0, n - 1 do
    local _, sel, muted, sp, ep, ch, pitch, vel = reaper.MIDI_GetNote(tk, i)
    local ts, te = reaper.MIDI_GetProjTimeFromPPQPos(tk, sp), reaper.MIDI_GetProjTimeFromPPQPos(tk, ep)
    notes[#notes + 1] = { index = i, start_ppq = sp, end_ppq = ep, start_s = ts, end_s = te,
                          start_qn = reaper.TimeMap2_timeToQN(0, ts), end_qn = reaper.TimeMap2_timeToQN(0, te),
                          bpm = reaper.TimeMap2_GetDividedBpmAtTime(0, ts),
                          pitch = pitch, velocity = vel, channel = ch, muted = muted }
  end
  return { notes = notes, ticks_per_qn = tpq }
end

-- Render helpers: every render setting and the track selection are saved and restored.
local RENDER_NUM = { "RENDER_SETTINGS", "RENDER_BOUNDSFLAG", "RENDER_SRATE", "RENDER_CHANNELS", "RENDER_STARTPOS",
                     "RENDER_ENDPOS", "RENDER_TAILFLAG", "RENDER_TAILMS", "RENDER_ADDTOPROJ", "RENDER_DITHER" }
local RENDER_STR = { "RENDER_FILE", "RENDER_PATTERN", "RENDER_FORMAT" }
local function save_render()
  local s = { num = {}, str = {}, sel = {} }
  for _, k in ipairs(RENDER_NUM) do s.num[k] = reaper.GetSetProjectInfo(0, k, 0, false) end
  for _, k in ipairs(RENDER_STR) do s.str[k] = select(2, reaper.GetSetProjectInfo_String(0, k, "", false)) end
  for i = 0, reaper.CountTracks(0) - 1 do s.sel[i] = reaper.IsTrackSelected(reaper.GetTrack(0, i)) end
  return s
end
local function restore_render(s)
  for k, v in pairs(s.num) do reaper.GetSetProjectInfo(0, k, v, true) end
  for k, v in pairs(s.str) do reaper.GetSetProjectInfo_String(0, k, v, true) end
  for i, v in pairs(s.sel) do local tr = reaper.GetTrack(0, i); if tr then reaper.SetTrackSelected(tr, v) end end
end
local function do_render(dir, pattern, settings, srate)
  reaper.RecursiveCreateDirectory(dir, 0)
  reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", settings, true)
  reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 1, true)   -- entire project
  reaper.GetSetProjectInfo(0, "RENDER_SRATE", srate, true)
  reaper.GetSetProjectInfo(0, "RENDER_CHANNELS", 2, true)
  reaper.GetSetProjectInfo(0, "RENDER_TAILFLAG", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_DITHER", 0, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", "ZXZhdyAAAQ==", true)  -- WAV 32-bit float
  reaper.GetSetProjectInfo_String(0, "RENDER_FILE", dir, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", pattern, true)
  reaper.Main_OnCommand(42230, 0)  -- render, most recent settings, auto-close
end
local function project_srate()
  local sr = reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 0, false)
  if sr <= 0 then sr = 48000 end
  return sr
end

function C.render_settings()
  local s = save_render()
  local sel = json.array()
  for i = 0, reaper.CountTracks(0) - 1 do sel[#sel + 1] = s.sel[i] and true or false end
  return { num = s.num, str = s.str, selected = sel }
end

function C.render_stems(a)
  local saved = save_render()
  local ok, err = pcall(function()
    for i = 0, reaper.CountTracks(0) - 1 do reaper.SetTrackSelected(reaper.GetTrack(0, i), false) end
    local want = {}
    for _, g in ipairs(a.track_guids) do
      local tr = guid_track(g); if not tr then error("no track " .. g) end
      reaper.SetTrackSelected(tr, true)
      want[#want + 1] = { guid = g, number = math.floor(reaper.GetMediaTrackInfo_Value(tr, "IP_TRACKNUMBER")) }
    end
    do_render(a.dir, "tkstem_$tracknumber", 3, project_srate())   -- 3 = stems of selected tracks (2 is invalid: REAPER turns it into 0 = master; probed on 7.84)
    reaper.EnumerateFiles(a.dir, -1)
    a._listing = json.array()
    local i = 0
    while true do
      local f = reaper.EnumerateFiles(a.dir, i); if not f then break end
      a._listing[#a._listing + 1] = f; i = i + 1
    end
    a._files = json.array()
    for _, w in ipairs(want) do
      local found
      for _, f in ipairs(a._listing) do
        local n = f:match("^tkstem_0*(%d+)%.wav$")
        if n and tonumber(n) == w.number then found = a.dir .. "/" .. f end
      end
      a._files[#a._files + 1] = { guid = w.guid, file = found or "", exists = found ~= nil }
    end
  end)
  restore_render(saved)
  if not ok then error(err) end
  return { files = a._files, listing = a._listing, srate = project_srate() }
end

function C.render_mix(a)
  local saved = save_render()
  local ok, err = pcall(do_render, a.dir, "tkmix", 0, project_srate())
  restore_render(saved)
  if not ok then error(err) end
  local f = a.dir .. "/tkmix.wav"
  return { file = f, exists = reaper.file_exists(f), srate = project_srate() }
end

-- Markers/regions named "TK ..." belong to GLUE. One undo point. dry_run: list, change nothing.
local function tk_markers()
  local out = {}
  local _, nm, nr = reaper.CountProjectMarkers(0)
  for i = 0, nm + nr - 1 do
    local _, isrgn, pos, rgnend, name, idx = reaper.EnumProjectMarkers(i)
    if name:sub(1, 3) == "TK " then out[#out + 1] = { isrgn = isrgn, idx = idx, pos = pos, name = name } end
  end
  return out
end
function C.set_markers(a)
  local old = tk_markers()
  local res = { remove = #old, add = #(a.markers or {}), dry_run = a.dry_run and true or false, changes = json.array() }
  for _, m in ipairs(old) do res.changes[#res.changes + 1] = "remove " .. (m.isrgn and "region" or "marker") .. " " .. m.name end
  for _, m in ipairs(a.markers or {}) do
    res.changes[#res.changes + 1] = string.format("add %s %.3f %s", m["end"] and "region" or "marker", m.pos, m.name)
  end
  if a.dry_run then return res end
  reaper.Undo_BeginBlock2(0)
  reaper.PreventUIRefresh(1)
  for _, m in ipairs(old) do reaper.DeleteProjectMarker(0, m.idx, m.isrgn) end
  for _, m in ipairs(a.markers or {}) do
    local col = 0
    if m.color then col = reaper.ColorToNative(m.color[1], m.color[2], m.color[3]) | 0x1000000 end
    reaper.AddProjectMarker2(0, m["end"] ~= nil, m.pos, m["end"] or 0, m.name, -1, col)
  end
  reaper.PreventUIRefresh(-1)
  reaper.Undo_EndBlock2(0, a.undo_name or "TK GLUE: flag markers", -1)
  res.tk_markers_now = #tk_markers()
  return res
end
function C.list_markers()
  local out = json.array()
  local _, nm, nr = reaper.CountProjectMarkers(0)
  for i = 0, nm + nr - 1 do
    local _, isrgn, pos, rgnend, name, idx, color = reaper.EnumProjectMarkers3(0, i)
    out[#out + 1] = { isrgn = isrgn, pos = pos, ["end"] = rgnend, name = name, idx = idx, color = color }
  end
  return out
end

local function track_or_master(g)
  if g == "master" then return reaper.GetMasterTrack(0) end
  local tr = guid_track(g); if not tr then error("no track " .. tostring(g)) end
  return tr
end
-- FX parameters by name (GLUE uses this to trigger plugin host actions; it never edits audio).
function C.fx_param(a)
  local tr = track_or_master(a.track_guid)
  local fx = -1
  for i = 0, reaper.TrackFX_GetCount(tr) - 1 do
    local _, n = reaper.TrackFX_GetFXName(tr, i, "")
    if n:find(a.fx_name, 1, true) then fx = i break end
  end
  if fx < 0 then error("FX not found: " .. a.fx_name) end
  local idx = -1
  for i = 0, reaper.TrackFX_GetNumParams(tr, fx) - 1 do
    local _, n = reaper.TrackFX_GetParamName(tr, fx, i, "")
    if n == a.param then idx = i break end
  end
  if idx < 0 then error("parameter not found: " .. a.param) end
  if a.value ~= nil then reaper.TrackFX_SetParamNormalized(tr, fx, idx, a.value) end
  local _, txt = reaper.TrackFX_GetFormattedParamValue(tr, fx, idx, "")
  return { fx = fx, index = idx, value = reaper.TrackFX_GetParamNormalized(tr, fx, idx), text = txt }
end

function C.save_project() reaper.Main_SaveProject(0, false) return { saved = true } end
function C.undo() reaper.Main_OnCommand(40029, 0) return { undone = reaper.Undo_CanUndo2(0) or "" } end
-- Test control: a plain native edit (toggle the first track's mute) as one undo point, to compare what REAPER's own
-- edit+undo does to the saved project with what GLUE's fix+undo does.
function C.control_edit()
  local tr = reaper.GetTrack(0, 0)
  reaper.Undo_BeginBlock2(0)
  reaper.SetMediaTrackInfo_Value(tr, "B_MUTE", 1 - reaper.GetMediaTrackInfo_Value(tr, "B_MUTE"))
  reaper.Undo_EndBlock2(0, "TK control: toggle mute", -1)
  return { undo = reaper.Undo_CanUndo2(0) }
end
function C.redo() reaper.Main_OnCommand(40030, 0) return { redone = reaper.Undo_CanRedo2(0) or "" } end
function C.can_undo() return { undo = reaper.Undo_CanUndo2(0) or "", redo = reaper.Undo_CanRedo2(0) or "" } end
function C.quit() stop = true; return { bye = true } end

-- Step 8 adds C.apply_fixes (tk_bridge_fix.lua). Load it if present next to this file.
local here = (debug.getinfo(1, "S").source:match("^@(.*)[/\\]")) or "."
local extra = os.getenv("TK_BRIDGE_EXTRA") or (here .. "/tk_bridge_fix.lua")
if reaper.file_exists(extra) then
  local chunk = loadfile(extra)
  if chunk then chunk()(C, json, { find_take = find_take, find_item = find_item, guid_track = guid_track,
                                   item_guid = item_guid, take_guid = take_guid }) end
end

---------------------------------------------------------------- loop
local retries = {}
local function handle(path, id)
  local raw = read(path)
  -- A brand-new file can be briefly locked (antivirus/indexer): leave it for the next pass (up to ~2 s).
  if (raw == nil or raw == "") and (retries[id] or 0) < 60 then
    retries[id] = (retries[id] or 0) + 1
    return false
  end
  retries[id] = nil
  os.remove(path)
  local resp
  local ok, req = pcall(json.decode, raw or "")
  if not ok or type(req) ~= "table" then
    resp = { id = id, ok = false, error = "bad request: " .. tostring(req) }
  else
    local fn = C[req.cmd or ""]
    if not fn then resp = { id = id, ok = false, error = "unknown command " .. tostring(req.cmd) }
    else
      local ok2, res = xpcall(fn, debug.traceback, req.args or {})
      resp = ok2 and { id = id, ok = true, result = res } or { id = id, ok = false, error = tostring(res) }
    end
  end
  write_atomic(DIR .. "/resp/" .. id .. ".json", json.encode(resp))
  return true
end

local running_key = "TK_BRIDGE_RUNNING"
reaper.SetExtState("ReaperToolkit", running_key, "1", false)
write_atomic(DIR .. "/bridge.ready", tostring(VERSION))
local function loop()
  reaper.EnumerateFiles(DIR .. "/req", -1)  -- invalidate REAPER's directory cache so new requests are seen
  local i = 0
  while true do
    local f = reaper.EnumerateFiles(DIR .. "/req", i)
    if not f then break end
    if f:sub(-5) == ".json" and handle(DIR .. "/req/" .. f, f:sub(1, -6)) then
      -- handled and removed: the next file now has index i
    else
      i = i + 1
    end
    reaper.EnumerateFiles(DIR .. "/req", -1)  -- clear REAPER's directory cache
  end
  if stop then
    os.remove(DIR .. "/bridge.ready")
    reaper.SetExtState("ReaperToolkit", running_key, "0", false)
    if os.getenv("TK_BRIDGE_QUIT_REAPER") == "1" then   -- automated tests only
      reaper.Main_SaveProject(0, false)
      reaper.Main_OnCommand(40004, 0)
    end
    return
  end
  reaper.defer(loop)
end
reaper.atexit(function() os.remove(DIR .. "/bridge.ready"); reaper.SetExtState("ReaperToolkit", running_key, "0", false) end)
loop()
