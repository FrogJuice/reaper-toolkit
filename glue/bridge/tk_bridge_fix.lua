-- TK bridge, Step 8: apply_fixes. Loaded by tk_bridge.lua. Non-destructive edits on the given takes only:
--   stretch_marker   timing (audio): a stretch marker at the onset, moved by shift_s, with fixed anchors either side
--                    so only that note's neighbourhood is stretched. Takes that already have stretch markers are
--                    skipped (their source mapping is not handled in v1).
--   pitch_envelope   pitch (audio, several notes in the item): take pitch envelope bump over [t0, t1]
--   take_pitch       pitch (audio, the note fills the item): item take pitch
--   midi_note_move   MIDI: move one note by delta_ppq (checked against its expected pitch/position first)
--   midi_note_pitch  MIDI: transpose one note by delta_semitones (checked the same way)
-- All ops are validated before anything changes. dry_run = validate + describe only. Otherwise ONE undo point.
return function(C, json, H)
  local function item_x(item, t) return t - reaper.GetMediaItemInfo_Value(item, "D_POSITION") end

  local function validate(op)
    local k = op.kind
    if k == "midi_note_move" or k == "midi_note_pitch" then
      local tk = H.find_take(op.take_guid or "")
      if not tk then return nil, "take not found" end
      if not reaper.TakeIsMIDI(tk) then return nil, "not a MIDI take" end
      local ok, sel, mu, sp, ep, ch, pi, ve = reaper.MIDI_GetNote(tk, op.index)
      if not ok then return nil, "note index out of range" end
      if pi ~= op.expect_pitch or math.abs(sp - op.expect_start_ppq) > 0.5 then
        return nil, string.format("note %d changed since analysis (pitch %d, ppq %.1f)", op.index, pi, sp)
      end
      return { take = tk, note = { sel, mu, sp, ep, ch, pi, ve } }
    end
    local item = H.find_item(op.item_guid or "")
    if not item then return nil, "item not found" end
    local tk = H.find_take(op.take_guid or "")
    if not tk then return nil, "take not found" end
    if reaper.TakeIsMIDI(tk) then return nil, "MIDI take: audio fix not applicable" end
    local len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
    if k == "stretch_marker" then
      if reaper.GetTakeNumStretchMarkers(tk) > 0 and not op._ours then return nil, "take already has stretch markers" end
      local x = item_x(item, op.onset_s)
      if x <= 0.01 or x >= len - 0.01 then return nil, "onset outside the item" end
      return { item = item, take = tk, x = x, len = len }
    elseif k == "pitch_envelope" or k == "take_pitch" then
      local x0, x1 = item_x(item, op.t0), item_x(item, op.t1)
      if x1 <= 0 or x0 >= len then return nil, "note outside the item" end
      return { item = item, take = tk, x0 = math.max(0, x0), x1 = math.min(len, x1), len = len }
    end
    return nil, "unknown kind " .. tostring(k)
  end

  local function describe(op)
    if op.kind == "stretch_marker" then return string.format("stretch marker at %.3f s: move %+.1f ms", op.onset_s, op.shift_s * 1000)
    elseif op.kind == "pitch_envelope" then return string.format("pitch envelope %.3f-%.3f s: %+.3f st", op.t0, op.t1, op.semitones)
    elseif op.kind == "take_pitch" then return string.format("take pitch %+.3f st", op.semitones)
    elseif op.kind == "midi_note_move" then return string.format("MIDI note #%d: move %+.0f ticks", op.index, op.delta_ppq)
    elseif op.kind == "midi_note_pitch" then return string.format("MIDI note #%d: %+d semitones", op.index, op.delta_semitones) end
    return op.kind
  end

  local function pitch_env(item, take)
    local env = reaper.GetTakeEnvelopeByName(take, "Pitch")
    if env then return env end
    -- create it with REAPER's own action on this item only, then restore the item selection
    local sel = {}
    for i = 0, reaper.CountMediaItems(0) - 1 do local it = reaper.GetMediaItem(0, i); sel[it] = reaper.IsMediaItemSelected(it) end
    reaper.SelectAllMediaItems(0, false)
    reaper.SetMediaItemSelected(item, true)
    reaper.SetActiveTake(take)
    reaper.Main_OnCommand(41612, 0)  -- Take: Toggle take pitch envelope
    for it, s in pairs(sel) do reaper.SetMediaItemSelected(it, s) end
    return reaper.GetTakeEnvelopeByName(take, "Pitch")
  end

  function C.apply_fixes(a)
    local res = { dry_run = a.dry_run and true or false, ops = json.array(), applied = 0, skipped = 0 }
    local plan = {}
    for _, op in ipairs(a.ops or {}) do
      local r = { id = op.id, kind = op.kind, accept = op.accept ~= false }
      if not r.accept then
        r.status = "rejected"; res.skipped = res.skipped + 1
      else
        local v, err = validate(op)
        if not v then r.status = "invalid"; r.error = err; res.skipped = res.skipped + 1
        else r.status = a.dry_run and "would_apply" or "pending"; r.change = describe(op); plan[#plan + 1] = { op = op, v = v, r = r } end
      end
      res.ops[#res.ops + 1] = r
    end
    if a.dry_run or #plan == 0 then return res end

    reaper.Undo_BeginBlock2(0)
    reaper.PreventUIRefresh(1)
    local sort_takes, touched = {}, {}
    for _, p in ipairs(plan) do
      local op, v, r = p.op, p.v, p.r
      local ok, err = pcall(function()
        if op.kind == "stretch_marker" then
          local O = reaper.GetMediaItemTakeInfo_Value(v.take, "D_STARTOFFS")
          local R = reaper.GetMediaItemTakeInfo_Value(v.take, "D_PLAYRATE")
          local w = math.min(op.window_s or 0.12, v.x - 0.005, v.len - v.x - 0.005)
          local a0, a1 = v.x - w, v.x + w
          reaper.SetTakeStretchMarker(v.take, -1, a0, O + a0 * R)
          reaper.SetTakeStretchMarker(v.take, -1, a1, O + a1 * R)
          reaper.SetTakeStretchMarker(v.take, -1, v.x + op.shift_s, O + v.x * R)
        elseif op.kind == "take_pitch" then
          reaper.SetMediaItemTakeInfo_Value(v.take, "D_PITCH", reaper.GetMediaItemTakeInfo_Value(v.take, "D_PITCH") + op.semitones)
        elseif op.kind == "pitch_envelope" then
          local env = pitch_env(v.item, v.take)
          if not env then error("could not create the take pitch envelope") end
          local ramp = 0.004
          reaper.InsertEnvelopePoint(env, math.max(0, v.x0 - ramp), 0, 0, 0, false, true)
          reaper.InsertEnvelopePoint(env, v.x0, op.semitones, 0, 0, false, true)
          reaper.InsertEnvelopePoint(env, v.x1, op.semitones, 0, 0, false, true)
          reaper.InsertEnvelopePoint(env, math.min(v.len, v.x1 + ramp), 0, 0, 0, false, true)
          reaper.Envelope_SortPoints(env)
        elseif op.kind == "midi_note_move" then
          local n = v.note
          local d = math.floor(op.delta_ppq + 0.5)
          reaper.MIDI_SetNote(v.take, op.index, n[1], n[2], n[3] + d, n[4] + d, n[5], n[6], n[7], true)
          sort_takes[v.take] = true
        elseif op.kind == "midi_note_pitch" then
          local n = v.note
          reaper.MIDI_SetNote(v.take, op.index, n[1], n[2], n[3], n[4], n[5], n[6] + op.delta_semitones, n[7], true)
          sort_takes[v.take] = true
        end
      end)
      if ok then r.status = "applied"; res.applied = res.applied + 1
      else r.status = "error"; r.error = tostring(err); res.skipped = res.skipped + 1 end
      local it = v.item or (v.take and reaper.GetMediaItemTake_Item(v.take))
      if it then touched[it] = true end
    end
    for tk in pairs(sort_takes) do reaper.MIDI_Sort(tk) end
    for it in pairs(touched) do reaper.UpdateItemInProject(it) end
    reaper.PreventUIRefresh(-1)
    reaper.Undo_EndBlock2(0, a.undo_name or ("TK GLUE: fix " .. res.applied .. " flags"), -1)
    return res
  end

  -- state snapshots for tests and for GLUE's own before/after checks
  function C.item_chunks()
    local out = {}
    for i = 0, reaper.CountMediaItems(0) - 1 do
      local it = reaper.GetMediaItem(0, i)
      local _, ch = reaper.GetItemStateChunk(it, "", false)
      out[H.item_guid(it)] = ch
    end
    local _, m = reaper.GetTrackStateChunk(reaper.GetMasterTrack(0), "", false)
    return { items = out, master = m }
  end
end
