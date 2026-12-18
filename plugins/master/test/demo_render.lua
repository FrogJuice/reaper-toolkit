-- MASTER v1 demo inside REAPER: track + test mix + TK Master; Learn -> Apply -> Refine -> final render.
-- Paths are substituted by scripts/test-step3-demo.ps1. Writes demo_result.txt (key=value lines).
local OUT = [[__OUT__]]
local MIX = [[__MIX__]]
local log = {}
local function put(k, v) log[#log + 1] = k .. "=" .. tostring(v) end
local function finish()
  local f = io.open(OUT .. "/demo_result.txt", "w"); f:write(table.concat(log, "\n") .. "\n"); f:close()
  reaper.Main_OnCommand(40004, 0) -- quit
end
local function guard(fn)
  return function()
    local ok, err = xpcall(fn, debug.traceback)
    if not ok then put("error", (tostring(err):gsub("%c", " | "))); finish() end
  end
end

reaper.InsertTrackAtIndex(0, true)
local tr = reaper.GetTrack(0, 0)
reaper.SetOnlyTrackSelected(tr)
reaper.SetEditCurPos(0, false, false)
reaper.InsertMedia(MIX, 0)
local fx = reaper.TrackFX_AddByName(tr, "VST3: TK Master (ReaperToolkit)", false, -1)
if fx < 0 then fx = reaper.TrackFX_AddByName(tr, "TK Master", false, -1) end
put("fx_index", fx)
if fx < 0 then put("error", "TK Master not found"); finish(); return end

local P = {}
local names = {}
for i = 0, reaper.TrackFX_GetNumParams(tr, fx) - 1 do
  local _, name = reaper.TrackFX_GetParamName(tr, fx, i, "")
  P[name] = i
  names[#names + 1] = name
end
put("params", table.concat(names, ";"))
for _, need in ipairs({"Profile #", "Learn input", "Apply match", "Refine loudness", "Ceiling", "A/B bypass", "Level-match for A/B", "Status"}) do
  if not P[need] then put("error", "missing parameter " .. need); finish(); return end
end
local function set(name, v) reaper.TrackFX_SetParamNormalized(tr, fx, P[name], v) end
local function status() return math.floor(reaper.TrackFX_GetParamNormalized(tr, fx, P["Status"]) * 3 + 0.5) end

reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 48000, true)    -- process at the file's rate (no resampling)
reaper.GetSetProjectInfo(0, "PROJECT_SRATE_USE", 1, true)
reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, true)      -- master mix
reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 1, true)    -- entire project
reaper.GetSetProjectInfo(0, "RENDER_SRATE", 48000, true)
reaper.GetSetProjectInfo(0, "RENDER_CHANNELS", 2, true)
reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", "ZXZhdyAAAQ==", true)  -- WAV 32-bit float
reaper.GetSetProjectInfo_String(0, "RENDER_FILE", OUT, true)
local function render(name)
  reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", name, true)
  reaper.Main_OnCommand(42230, 0)  -- render with most recent settings, auto-close
end

set("Profile #", 0)          -- profiles sorted by file name: 0 = test-bright-wide
set("Ceiling", (-1.0 + 6) / 6)  -- -1 dBTP on a -6..0 range
local stage, t0 = "learn", reaper.time_precise()
local function wait_status(want, nextfn)
  local function loop()
    if status() >= want then guard(nextfn)() return end
    if reaper.time_precise() - t0 > 20 then put("error", "timeout waiting for status " .. want .. " (have " .. status() .. ")"); finish() return end
    reaper.defer(loop)
  end
  t0 = reaper.time_precise(); reaper.defer(loop)
end
local function after(sec, fn)
  local t = reaper.time_precise()
  local g = guard(fn)
  local function loop() if reaper.time_precise() - t >= sec then g() else reaper.defer(loop) end end
  reaper.defer(loop)
end

after(0.5, function()
  set("Learn input", 1)
  after(0.3, function()
    render("pass1_learn")
    set("Learn input", 0)
    wait_status(1, function()
      put("learned", 1)
      set("Apply match", 1)
      wait_status(2, function()
        put("matched", 1)
        after(1.0, function()     -- let the convolution engine swap in the new IRs
          set("Refine loudness", 1)
          after(0.3, function()
            render("pass2_refine")
            set("Refine loudness", 0)
            wait_status(3, function()
              put("refined", 1)
              after(0.3, function()
                render("demo_mastered")
                set("A/B bypass", 1)
                after(0.3, function()
                  render("demo_bypass")
                  set("A/B bypass", 0)
                  set("Level-match for A/B", 1)
                  after(0.3, function()
                    render("demo_levelmatched")
                    put("latency_samples", reaper.TrackFX_GetNamedConfigParm and select(2, reaper.TrackFX_GetNamedConfigParm(tr, fx, "pdc")) or "")
                    put("done", 1)
                    finish()
                  end)
                end)
              end)
            end)
          end)
        end)
      end)
    end)
  end)
end)
