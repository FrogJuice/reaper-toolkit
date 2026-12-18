-- Step 4 CONTRIB test inside an isolated REAPER on a hidden desktop. Paths substituted by
-- scripts/test-step4.ps1. Writes <OUT>/phase_*.txt dumps and contrib_result.txt (key=value).
--   A: track A = 1 kHz sine + send, track B = noise + send, view on master; long-term render.
--   B: 40 tracks (31 band sines + 9 noises) + 1 extra send on track 1 = 41 sends.
--      B1 realtime play (stale slots from A must be freed, every send must get its own slot)
--      B2 long-term render, timed (attribution with 41 instances, render speed)
--      B3 delete 5 sends while playing (their slots must be freed, the rest stay)
local OUT = [[__OUT__]]
local FIX = [[__FIX__]]
local NAMES_LUA = [[__NAMES__]]
local SEND = "JS:ReaperToolkit/tk_contrib_send.jsfx"
local VIEW = "JS:ReaperToolkit/tk_contrib_view.jsfx"
local HDR, NSLOT, STRIDE, NB = 64, 128, 128, 31
local NAMES_BASE = HDR + NSLOT * STRIDE
local SUM_BASE = NAMES_BASE + 1024 * 33

local log = {}
local function put(k, v) log[#log + 1] = k .. "=" .. tostring(v) end
local function finish()
  local f = io.open(OUT .. "/contrib_result.txt", "w"); f:write(table.concat(log, "\n") .. "\n"); f:close()
  reaper.Main_OnCommand(40004, 0)
end
local function guard(fn)
  return function()
    local ok, err = xpcall(fn, debug.traceback)
    if not ok then put("error", (tostring(err):gsub("%c", " | "))); finish() end
  end
end
local function after(sec, fn)
  local t = reaper.time_precise(); local g = guard(fn)
  local function loop() if reaper.time_precise() - t >= sec then g() else reaper.defer(loop) end end
  reaper.defer(loop)
end

reaper.gmem_attach("TK_CONTRIB")
local function dump(phase)
  local L = {}
  for s = 0, NSLOT - 1 do
    local b0 = HDR + s * STRIDE
    local own = reaper.gmem_read(b0)
    if own > 0 then
      local name = ""
      for i = 0, reaper.gmem_read(b0 + 7) - 1 do name = name .. string.char(math.floor(reaper.gmem_read(b0 + 8 + i))) end
      local bands = {}
      for b = 0, NB - 1 do bands[#bands + 1] = string.format("%.9g", reaper.gmem_read(b0 + 40 + b)) end
      L[#L + 1] = string.format("slot=%d own=%d beat=%d track=%d chain=%d sr=%d secs=%.3f total=%.9g name=%s bands=%s",
        s, own, reaper.gmem_read(b0 + 1), reaper.gmem_read(b0 + 2), reaper.gmem_read(b0 + 3), reaper.gmem_read(b0 + 4),
        reaper.gmem_read(b0 + 5), reaper.gmem_read(b0 + 6), name, table.concat(bands, ","))
    end
  end
  local S = {}
  for b = 0, NB - 1 do
    S[#S + 1] = string.format("%.9g:%d:%.6f", reaper.gmem_read(SUM_BASE + 10 + 3 * b), reaper.gmem_read(SUM_BASE + 11 + 3 * b), reaper.gmem_read(SUM_BASE + 12 + 3 * b))
  end
  L[#L + 1] = string.format("summary blocks=%d gfx=%d nact=%d mode=%d bands=%s", reaper.gmem_read(SUM_BASE), reaper.gmem_read(SUM_BASE + 1),
    reaper.gmem_read(SUM_BASE + 2), reaper.gmem_read(4), table.concat(S, ","))
  local f = io.open(OUT .. "/phase_" .. phase .. ".txt", "w"); f:write(table.concat(L, "\n") .. "\n"); f:close()
end

local function add_track(idx, wav, name)
  reaper.InsertTrackAtIndex(idx, true)
  local tr = reaper.GetTrack(0, idx)
  reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", name, true)
  reaper.SetOnlyTrackSelected(tr)
  reaper.SetEditCurPos(0, false, false)
  reaper.InsertMedia(wav, 0)
  local fx = reaper.TrackFX_AddByName(tr, SEND, false, -1)
  return tr, fx
end
local function reset_averages() reaper.gmem_write(5, reaper.gmem_read(5) + 1) end

local function render(name, t1)
  reaper.OnStopButton()
  reaper.GetSet_LoopTimeRange(true, false, 0, t1, false)
  reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 2, true)   -- time selection
  reaper.GetSetProjectInfo(0, "RENDER_SRATE", 48000, true)
  reaper.GetSetProjectInfo(0, "RENDER_CHANNELS", 2, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", "ZXZhdyAAAQ==", true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FILE", OUT, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", name, true)
  local t0 = reaper.time_precise()
  reaper.Main_OnCommand(42230, 0)
  return reaper.time_precise() - t0
end

reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 48000, true)
reaper.GetSetProjectInfo(0, "PROJECT_SRATE_USE", 1, true)
put("reaper_version", reaper.GetAppVersion())

-- ---------------- Phase A ----------------
local master = reaper.GetMasterTrack(0)
local view = reaper.TrackFX_AddByName(master, VIEW, false, -1)
put("view_fx", view)
local _, fxa = add_track(0, FIX .. "/sine_1k.wav", "Sine A")
local _, fxb = add_track(1, FIX .. "/noise.wav", "Noise B")
put("send_a_fx", fxa); put("send_b_fx", fxb)
if view < 0 or fxa < 0 or fxb < 0 then put("error", "JSFX did not load"); finish(); return end
reaper.TrackFX_SetParam(master, view, 0, 1)     -- Averaging: long-term
TK_CONTRIB_NAMES_ONCE = true; dofile(NAMES_LUA)
for t = 0, 1 do
  local nb = NAMES_BASE + (t + 1) * 33; local s = ""
  for i = 1, reaper.gmem_read(nb) do s = s .. string.char(math.floor(reaper.gmem_read(nb + i))) end
  put("names_table_track" .. t, s)
end
local rtA = render("phaseA", 10)
put("phaseA_render_sec", string.format("%.3f", rtA))
dump("A")
reset_averages()
render("phaseA2", 10)
dump("A2")

-- ---------------- Phase B ----------------
for i = reaper.CountTracks(0) - 1, 0, -1 do reaper.DeleteTrack(reaper.GetTrack(0, i)) end
local tracks = {}
for b = 0, 30 do tracks[#tracks + 1] = add_track(b, string.format("%s/band_%02d.wav", FIX, b), string.format("Band %02d", b)) end
for k = 0, 8 do tracks[#tracks + 1] = add_track(31 + k, string.format("%s/noise_%d.wav", FIX, k), "Noise " .. k) end
local extra = reaper.TrackFX_AddByName(reaper.GetTrack(0, 0), SEND, false, -1)   -- 2nd send on track 1
put("extra_send_fx", extra)
TK_CONTRIB_NAMES_ONCE = true; dofile(NAMES_LUA)
reaper.TrackFX_SetParam(master, view, 0, 0)     -- live averaging for the realtime phases
reaper.TrackFX_Show(master, view, 3)            -- floating view window (hidden desktop): runs @gfx
put("sends_total", 41)

local function play_pos() return reaper.GetPlayPosition() end
-- start playback and run fn once the transport has really played `sec` seconds (retries Play if
-- the transport did not start, e.g. while REAPER's evaluation reminder was up)
local function play_for(sec, fn)
  reaper.SetEditCurPos(0, false, false)
  reaper.OnPlayButton()
  local t0, tries = reaper.time_precise(), 1
  local g = guard(fn)
  local function loop()
    if reaper.GetPlayState() & 1 == 1 and play_pos() >= sec then g() return end
    if reaper.time_precise() - t0 > 2 and play_pos() < 0.05 then
      if tries >= 10 then put("error", "transport would not start"); finish() return end
      reaper.OnStopButton(); reaper.SetEditCurPos(0, false, false); reaper.OnPlayButton()
      tries = tries + 1; t0 = reaper.time_precise(); put("play_retries", tries)
    end
    reaper.defer(loop)
  end
  reaper.defer(loop)
end
play_for(7.0, function()
  put("B1_play_pos", string.format("%.2f", play_pos()))
  dump("B1")
  reaper.OnStopButton()
  reaper.TrackFX_SetParam(master, view, 0, 1)   -- long-term
  reset_averages()
  local rt = render("phaseB2", 20)
  put("B2_render_sec", string.format("%.3f", rt)); put("B2_render_audio_sec", 20)
  dump("B2")
  reaper.TrackFX_SetParam(master, view, 0, 0)
  play_for(1.5, function()
    for i = 35, 39 do reaper.TrackFX_Delete(reaper.GetTrack(0, i), 0) end   -- tracks 36..40 lose their send
    put("B3_deleted_tracks", "35,36,37,38,39")
    reaper.TrackFX_SetParam(master, view, 1, 1)   -- Display: level + share (for the window captures)
    after(6.0, function()
      put("B3_play_pos", string.format("%.2f", play_pos()))
      dump("B3")
      reaper.OnStopButton()
      put("done", 1)
      finish()
    end)
  end)
end)
