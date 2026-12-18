-- Writes the active audio device mode/name, then quits.
local dir = os.getenv("TK_TEST_DIR")
local _, mode = reaper.GetAudioDeviceInfo("MODE", "")
local _, out = reaper.GetAudioDeviceInfo("IDENT_OUT", "")
local f = io.open(dir .. "/audio_mode.txt", "w")
f:write(tostring(mode) .. "\t" .. tostring(out) .. "\n"); f:close()
reaper.Main_OnCommand(40004, 0)
