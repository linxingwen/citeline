-- Citeline DaVinci Resolve 18.6 Free Internal Lua Bridge (Lua 5.1, zero external deps)
-- Install to:
--   %APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\citeline_resolve_bridge.lua
-- Run inside DaVinci Resolve:
--   Workspace (工作区) -> Scripts (脚本) -> Utility -> citeline_resolve_bridge

local JSON = {}

local function json_escape_str(s)
    local replacements = {
        ['\\'] = '\\\\',
        ['"']  = '\\"',
        ['\b'] = '\\b',
        ['\f'] = '\\f',
        ['\n'] = '\\n',
        ['\r'] = '\\r',
        ['\t'] = '\\t',
    }
    return '"' .. tostring(s):gsub('[\\"\b\f\n\r\t]', replacements):gsub('[\001-\031]', function(c)
        return string.format('\\u%04x', string.byte(c))
    end) .. '"'
end

local function is_array(t)
    local max_i = 0
    local count = 0
    for k, _ in pairs(t) do
        if type(k) ~= 'number' or k < 1 or math.floor(k) ~= k then
            return false
        end
        if k > max_i then max_i = k end
        count = count + 1
    end
    return max_i == count
end

function JSON.encode(val)
    local tv = type(val)
    if val == nil then
        return 'null'
    elseif tv == 'boolean' then
        return val and 'true' or 'false'
    elseif tv == 'number' then
        if val ~= val or val == math.huge or val == -math.huge then
            return 'null'
        end
        return tostring(val)
    elseif tv == 'string' then
        return json_escape_str(val)
    elseif tv == 'table' then
        local parts = {}
        if is_array(val) then
            for i = 1, #val do
                parts[#parts + 1] = JSON.encode(val[i])
            end
            return '[' .. table.concat(parts, ',') .. ']'
        else
            for k, v in pairs(val) do
                if type(k) == 'string' or type(k) == 'number' then
                    parts[#parts + 1] = json_escape_str(tostring(k)) .. ':' .. JSON.encode(v)
                end
            end
            return '{' .. table.concat(parts, ',') .. '}'
        end
    else
        return json_escape_str(tostring(val))
    end
end

local function codepoint_to_utf8(cp)
    if cp <= 0x7F then
        return string.char(cp)
    elseif cp <= 0x7FF then
        return string.char(
            0xC0 + math.floor(cp / 0x40),
            0x80 + (cp % 0x40)
        )
    elseif cp <= 0xFFFF then
        return string.char(
            0xE0 + math.floor(cp / 0x1000),
            0x80 + (math.floor(cp / 0x40) % 0x40),
            0x80 + (cp % 0x40)
        )
    elseif cp <= 0x10FFFF then
        return string.char(
            0xF0 + math.floor(cp / 0x40000),
            0x80 + (math.floor(cp / 0x1000) % 0x40),
            0x80 + (math.floor(cp / 0x40) % 0x40),
            0x80 + (cp % 0x40)
        )
    end
    return ''
end

function JSON.decode(str)
    if type(str) ~= 'string' then
        return nil, 'expected string'
    end
    local pos = 1
    local len = #str

    local function skip_ws()
        while pos <= len do
            local b = string.byte(str, pos)
            if b == 32 or b == 9 or b == 10 or b == 13 then
                pos = pos + 1
            else
                break
            end
        end
    end

    local parse_value

    local function parse_string()
        pos = pos + 1 -- skip opening quote
        local buf = {}
        while pos <= len do
            local c = string.sub(str, pos, pos)
            if c == '"' then
                pos = pos + 1
                return table.concat(buf)
            elseif c == '\\' then
                pos = pos + 1
                local esc = string.sub(str, pos, pos)
                if esc == '"' or esc == '\\' or esc == '/' then
                    buf[#buf + 1] = esc
                elseif esc == 'b' then
                    buf[#buf + 1] = '\b'
                elseif esc == 'f' then
                    buf[#buf + 1] = '\f'
                elseif esc == 'n' then
                    buf[#buf + 1] = '\n'
                elseif esc == 'r' then
                    buf[#buf + 1] = '\r'
                elseif esc == 't' then
                    buf[#buf + 1] = '\t'
                elseif esc == 'u' then
                    local hex = string.sub(str, pos + 1, pos + 4)
                    local cp = tonumber(hex, 16)
                    if not cp then
                        error('invalid unicode escape at ' .. tostring(pos))
                    end
                    pos = pos + 4
                    -- Handle UTF-16 surrogate pairs
                    if cp >= 0xD800 and cp <= 0xDBFF and string.sub(str, pos + 1, pos + 2) == '\\u' then
                        local hex2 = string.sub(str, pos + 3, pos + 6)
                        local cp2 = tonumber(hex2, 16)
                        if cp2 and cp2 >= 0xDC00 and cp2 <= 0xDFFF then
                            cp = 0x10000 + (cp - 0xD800) * 0x400 + (cp2 - 0xDC00)
                            pos = pos + 6
                        end
                    end
                    buf[#buf + 1] = codepoint_to_utf8(cp)
                else
                    error('invalid escape \\' .. tostring(esc) .. ' at ' .. tostring(pos))
                end
            else
                buf[#buf + 1] = c
            end
            pos = pos + 1
        end
        error('unterminated string')
    end

    local function parse_number()
        local start_pos = pos
        if string.sub(str, pos, pos) == '-' then pos = pos + 1 end
        while pos <= len and string.match(string.sub(str, pos, pos), '%d') do pos = pos + 1 end
        if pos <= len and string.sub(str, pos, pos) == '.' then
            pos = pos + 1
            while pos <= len and string.match(string.sub(str, pos, pos), '%d') do pos = pos + 1 end
        end
        local e = string.sub(str, pos, pos)
        if e == 'e' or e == 'E' then
            pos = pos + 1
            local sign = string.sub(str, pos, pos)
            if sign == '+' or sign == '-' then pos = pos + 1 end
            while pos <= len and string.match(string.sub(str, pos, pos), '%d') do pos = pos + 1 end
        end
        local num = tonumber(string.sub(str, start_pos, pos - 1))
        if num == nil then
            error('invalid number at ' .. tostring(start_pos))
        end
        return num
    end

    local function parse_array()
        pos = pos + 1 -- skip '['
        local arr = {}
        skip_ws()
        if string.sub(str, pos, pos) == ']' then
            pos = pos + 1
            return arr
        end
        while true do
            skip_ws()
            arr[#arr + 1] = parse_value()
            skip_ws()
            local c = string.sub(str, pos, pos)
            if c == ']' then
                pos = pos + 1
                return arr
            elseif c == ',' then
                pos = pos + 1
            else
                error('expected , or ] at ' .. tostring(pos))
            end
        end
    end

    local function parse_object()
        pos = pos + 1 -- skip '{'
        local obj = {}
        skip_ws()
        if string.sub(str, pos, pos) == '}' then
            pos = pos + 1
            return obj
        end
        while true do
            skip_ws()
            if string.sub(str, pos, pos) ~= '"' then
                error('expected string key at ' .. tostring(pos))
            end
            local key = parse_string()
            skip_ws()
            if string.sub(str, pos, pos) ~= ':' then
                error('expected : at ' .. tostring(pos))
            end
            pos = pos + 1
            skip_ws()
            obj[key] = parse_value()
            skip_ws()
            local c = string.sub(str, pos, pos)
            if c == '}' then
                pos = pos + 1
                return obj
            elseif c == ',' then
                pos = pos + 1
            else
                error('expected , or } at ' .. tostring(pos))
            end
        end
    end

    parse_value = function()
        skip_ws()
        local c = string.sub(str, pos, pos)
        if c == '"' then
            return parse_string()
        elseif c == '{' then
            return parse_object()
        elseif c == '[' then
            return parse_array()
        elseif c == 't' and string.sub(str, pos, pos + 3) == 'true' then
            pos = pos + 4
            return true
        elseif c == 'f' and string.sub(str, pos, pos + 4) == 'false' then
            pos = pos + 5
            return false
        elseif c == 'n' and string.sub(str, pos, pos + 3) == 'null' then
            pos = pos + 4
            return nil
        else
            return parse_number()
        end
    end

    local ok, res = pcall(function()
        skip_ws()
        return parse_value()
    end)
    if not ok then
        return nil, res
    end
    return res, nil
end

-- Expose JSON table for standalone self-test mode
if _G.CITELINE_BRIDGE_SELFTEST then
    local sample = {
        ok = true,
        project = "ep03_春秋假",
        count = 25,
        items = { "V1_BG", "V2_SHOTS", "V3_HIGHLIGHTS" },
    }
    local enc = JSON.encode(sample)
    local dec, err = JSON.decode(enc)
    assert(not err, tostring(err))
    assert(dec.ok == true and dec.project == "ep03_春秋假" and dec.count == 25 and dec.items[2] == "V2_SHOTS")
    local u_dec, u_err = JSON.decode('{"msg":"\\u6625\\u79cb\\u5047"}')
    assert(not u_err and u_dec.msg == "春秋假")
    print("SELFTEST_OK " .. enc)
    return
end

-- Resolve bridge runtime
local function is_windows()
    return package.config:sub(1, 1) == '\\'
end

local function sep()
    return is_windows() and '\\' or '/'
end

local function join_path(a, b)
    local s = sep()
    if a:sub(-1) == '/' or a:sub(-1) == '\\' then
        return a .. b
    end
    return a .. s .. b
end

local function mkdir_p(path)
    if bmd and bmd.createdir then
        bmd.createdir(path)
        return
    end
end

local function file_exists(path)
    local f = io.open(path, 'rb')
    if f then
        f:close()
        return true
    end
    return false
end

local function read_all(path)
    local f = io.open(path, 'rb')
    if not f then return nil end
    local data = f:read('*a')
    f:close()
    return data
end

local function write_atomic(path, content)
    local tmp = path .. '.tmp'
    local f = io.open(tmp, 'wb')
    if not f then return false end
    f:write(content)
    f:close()
    if is_windows() then
        os.remove(path)
    end
    local ok = os.rename(tmp, path)
    if not ok then
        local f2 = io.open(path, 'wb')
        if f2 then
            f2:write(content)
            f2:close()
            os.remove(tmp)
            return true
        end
        return false
    end
    return true
end

local function list_json_files(dir_path)
    local files = {}
    if not (bmd and bmd.readdir) then
        return files
    end
    local pattern = join_path(dir_path, '*.json')
    local entries = bmd.readdir(pattern)
    if type(entries) ~= 'table' then
        return files
    end
    for i = 1, #entries do
        local entry = entries[i]
        if type(entry) == 'table' and not entry.IsDir then
            local name = tostring(entry.Name or '')
            if name ~= '' and name:sub(-5) == '.json' then
                files[#files + 1] = name
            end
        end
    end
    table.sort(files)
    return files
end

local function sleep_sec(sec)
    if bmd and bmd.wait then
        bmd.wait(sec)
        return
    end
    local t0 = os.clock()
    while (os.clock() - t0) < sec do end
end

local function get_bridge_dir()
    local env_dir = os.getenv('CITELINE_RESOLVE_BRIDGE_DIR')
    if env_dir and env_dir ~= '' then
        return env_dir
    end
    if is_windows() then
        local base = os.getenv('LOCALAPPDATA') or os.getenv('TEMP') or '.'
        return join_path(join_path(base, 'citeline'), 'resolve_bridge')
    else
        local base = os.getenv('XDG_RUNTIME_DIR') or os.getenv('TMPDIR') or '/tmp'
        return join_path(join_path(base, 'citeline'), 'resolve_bridge')
    end
end

local function get_resolve()
    if _G.resolve then return _G.resolve end
    if resolve then return resolve end
    if bmd and bmd.scriptapp then
        local r = bmd.scriptapp('Resolve')
        if r then return r end
    end
    return nil
end

local function get_state_summary(res)
    local project_name = nil
    local timeline_name = nil
    local ok, err = pcall(function()
        local pm = res:GetProjectManager()
        if pm then
            local proj = pm:GetCurrentProject()
            if proj then
                project_name = proj:GetName()
                local tl = proj:GetCurrentTimeline()
                if tl then
                    timeline_name = tl:GetName()
                end
            end
        end
    end)
    return {
        project = project_name,
        timeline = timeline_name,
        state_error = (not ok) and tostring(err) or nil,
    }
end

local function handle_command(res, req)
    local cmd = req.command or ''
    local args = req.args or {}
    if cmd == 'stop_bridge' then
        return { ok = true, stopping = true }
    end
    if not res or not res.GetProjectManager then
        res = get_resolve()
    end
    if not res or not res.GetProjectManager then
        return { ok = false, error = 'Resolve handle is stale or unavailable. Please re-run Utility -> citeline_resolve_bridge.' }
    end
    local pm = res:GetProjectManager()
    if not pm then
        return { ok = false, error = 'GetProjectManager() returned nil.' }
    end

    if cmd == 'ping' or cmd == 'status' then
        local st = get_state_summary(res)
        return {
            ok = true,
            bridge_version = '1.0',
            resolve_version = (res.GetVersionString and res:GetVersionString()) or 'unknown',
            project = st.project,
            timeline = st.timeline,
        }
    end

    if cmd == 'list_projects' then
        local list = pm:GetProjectListInCurrentFolder() or {}
        local st = get_state_summary(res)
        return {
            ok = true,
            projects = list,
            current_project = st.project,
        }
    end

    if cmd == 'open_or_create_project' then
        local name = tostring(args.project_name or '')
        if name == '' then
            return { ok = false, error = 'project_name is required' }
        end
        local proj = pm:LoadProject(name)
        local created = false
        if not proj then
            proj = pm:CreateProject(name)
            created = (proj ~= nil)
        end
        if not proj then
            return { ok = false, error = 'Failed to open or create project: ' .. name }
        end
        return {
            ok = true,
            project = proj:GetName(),
            created = created,
        }
    end

    if cmd == 'import_otio' then
        local otio_path = tostring(args.otio_path or '')
        if otio_path == '' then
            return { ok = false, error = 'otio_path is required' }
        end
        local proj = pm:GetCurrentProject()
        if not proj then
            return { ok = false, error = 'No current project open in Resolve' }
        end
        local mp = proj:GetMediaPool()
        if not mp then
            return { ok = false, error = 'Failed to get MediaPool' }
        end
        local organized_bins = false
        if args.organize_bins ~= false and mp.GetRootFolder and mp.AddSubFolder and mp.SetCurrentFolder then
            local root = mp:GetRootFolder()
            if root then
                local existing = {}
                local subs = root:GetSubFolderList() or {}
                for i = 1, #subs do
                    existing[subs[i]:GetName()] = subs[i]
                end
                local bin_names = {
                    '01_TIMELINES',
                    '02_SHOTS',
                    '03_AUDIO',
                    '04_OVERLAYS_VFX',
                    '05_SUBTITLES',
                    '06_IMPORTS_ARCHIVE',
                }
                for i = 1, #bin_names do
                    local bname = bin_names[i]
                    if not existing[bname] then
                        local created = mp:AddSubFolder(root, bname)
                        if created then existing[bname] = created end
                    end
                end
                if existing['01_TIMELINES'] then
                    mp:SetCurrentFolder(existing['01_TIMELINES'])
                    organized_bins = true
                end
            end
        end
        local opts = {
            importSourceClips = (args.import_source_clips ~= false),
        }
        if args.timeline_name and tostring(args.timeline_name) ~= '' then
            opts.timelineName = tostring(args.timeline_name)
        end
        local tl = mp:ImportTimelineFromFile(otio_path, opts)
        if not tl then
            return { ok = false, error = 'ImportTimelineFromFile returned nil for: ' .. otio_path }
        end
        proj:SetCurrentTimeline(tl)

        local srt_imported = false
        local srt_path = args.srt_path and tostring(args.srt_path) or ''
        if srt_path ~= '' and file_exists(srt_path) then
            local items = mp:ImportMedia({ srt_path })
            srt_imported = (items ~= nil and #items > 0)
        end

        return {
            ok = true,
            project = proj:GetName(),
            timeline = tl:GetName(),
            video_tracks = tl:GetTrackCount('video'),
            organized_bins = organized_bins,
            audio_tracks = tl:GetTrackCount('audio'),
            subtitle_tracks = tl:GetTrackCount('subtitle'),
            srt_imported = srt_imported,
        }
    end

    if cmd == 'get_timeline_info' then
        local proj = pm:GetCurrentProject()
        if not proj then
            return { ok = false, error = 'No current project open in Resolve' }
        end
        local tl = proj:GetCurrentTimeline()
        if not tl then
            return { ok = false, error = 'No current timeline active' }
        end
        local v_count = tl:GetTrackCount('video') or 0
        local a_count = tl:GetTrackCount('audio') or 0
        local s_count = tl:GetTrackCount('subtitle') or 0
        local tracks = {}
        for i = 1, v_count do
            local items = tl:GetItemListInTrack('video', i) or {}
            tracks[#tracks + 1] = {
                type = 'video',
                index = i,
                name = tl:GetTrackName('video', i) or ('V' .. i),
                clip_count = #items,
            }
        end
        for i = 1, a_count do
            local items = tl:GetItemListInTrack('audio', i) or {}
            tracks[#tracks + 1] = {
                type = 'audio',
                index = i,
                name = tl:GetTrackName('audio', i) or ('A' .. i),
                clip_count = #items,
            }
        end
        for i = 1, s_count do
            local items = tl:GetItemListInTrack('subtitle', i) or {}
            tracks[#tracks + 1] = {
                type = 'subtitle',
                index = i,
                name = tl:GetTrackName('subtitle', i) or ('S' .. i),
                clip_count = #items,
            }
        end
        return {
            ok = true,
            project = proj:GetName(),
            timeline = tl:GetName(),
            start_frame = tl:GetStartFrame(),
            end_frame = tl:GetEndFrame(),
            video_tracks = v_count,
            audio_tracks = a_count,
            subtitle_tracks = s_count,
            tracks = tracks,
        }
    end

    if cmd == 'export_current_otio' then
        local out_path = tostring(args.out_path or '')
        if out_path == '' then
            return { ok = false, error = 'out_path is required' }
        end
        local proj = pm:GetCurrentProject()
        if not proj then
            return { ok = false, error = 'No current project open in Resolve' }
        end
        local tl = proj:GetCurrentTimeline()
        if not tl then
            return { ok = false, error = 'No current timeline active' }
        end
        local ok_exp = tl:Export(out_path, res.EXPORT_OTIO)
        if not ok_exp then
            return { ok = false, error = 'Timeline Export(EXPORT_OTIO) failed: ' .. out_path }
        end
        return {
            ok = true,
            out_path = out_path,
            timeline = tl:GetName(),
        }
    end

    if cmd == 'add_markers' then
        local proj = pm:GetCurrentProject()
        if not proj then
            return { ok = false, error = 'No current project open in Resolve' }
        end
        local tl = proj:GetCurrentTimeline()
        if not tl then
            return { ok = false, error = 'No current timeline active' }
        end
        local fps = tonumber(args.fps) or 30
        local list = args.markers or {}
        local added = 0
        for i = 1, #list do
            local m = list[i]
            local frame_id = tonumber(m.frame)
            if not frame_id and m.sec ~= nil then
                frame_id = math.floor(tonumber(m.sec) * fps + 0.5)
            end
            if frame_id ~= nil then
                local color = tostring(m.color or 'Blue')
                local mname = tostring(m.name or 'Marker')
                local note = tostring(m.note or '')
                local dur = tonumber(m.duration) or 1
                local ok_m = tl:AddMarker(frame_id, color, mname, note, dur)
                if ok_m then added = added + 1 end
            end
        end
        return {
            ok = true,
            timeline = tl:GetName(),
            added = added,
            requested = #list,
        }
    end

    if cmd == 'render_mp4' then
        local proj = pm:GetCurrentProject()
        if not proj then
            return { ok = false, error = 'No current project open in Resolve' }
        end
        local tl = proj:GetCurrentTimeline()
        if not tl then
            return { ok = false, error = 'No current timeline active' }
        end
        local target_dir = tostring(args.target_dir or '')
        if target_dir == '' then
            return { ok = false, error = 'target_dir is required' }
        end
        local custom_name = tostring(args.custom_name or tl:GetName() or 'output')
        proj:SetCurrentRenderFormatAndCodec('mp4', 'H264')
        local settings = {
            TargetDir = target_dir,
            CustomName = custom_name,
            SelectAllFrames = true,
        }
        proj:SetRenderSettings(settings)
        local job_id = proj:AddRenderJob()
        if not job_id or job_id == '' then
            return { ok = false, error = 'AddRenderJob() failed' }
        end
        local started = false
        if args.start_rendering ~= false then
            started = (proj:StartRendering(job_id) == true)
        end
        return {
            ok = true,
            job_id = tostring(job_id),
            started = started,
            timeline = tl:GetName(),
            target_dir = target_dir,
            custom_name = custom_name,
        }
    end

    if cmd == 'replace_clip' then
        local new_path = tostring(args.new_path or '')
        if new_path == '' then
            return { ok = false, error = 'new_path is required' }
        end
        local proj = pm:GetCurrentProject()
        if not proj then
            return { ok = false, error = 'No current project open in Resolve' }
        end
        local tl = proj:GetCurrentTimeline()
        if not tl then
            return { ok = false, error = 'No current timeline active' }
        end
        local clip_name = tostring(args.clip_name or '')
        local current_path = tostring(args.current_path or ''):lower():gsub('\\', '/')
        local track_type = tostring(args.track_type or 'video')
        local req_idx = tonumber(args.track_index)
        local t_count = tl:GetTrackCount(track_type) or 0
        local start_idx = req_idx or 1
        local end_idx = req_idx or t_count

        local matched_item = nil
        local matched_idx = nil
        local matched_name = nil
        for ti = start_idx, end_idx do
            if ti >= 1 and ti <= t_count then
                local items = tl:GetItemListInTrack(track_type, ti) or {}
                for j = 1, #items do
                    local it = items[j]
                    local nm = (it.GetName and it:GetName()) or ''
                    local mpi = (it.GetMediaPoolItem and it:GetMediaPoolItem()) or nil
                    local fp = ''
                    if mpi and mpi.GetClipProperty then
                        fp = tostring(mpi:GetClipProperty('File Path') or ''):lower():gsub('\\', '/')
                    end
                    local hit = false
                    if clip_name ~= '' and nm == clip_name then
                        hit = true
                    elseif current_path ~= '' and fp ~= '' and fp == current_path then
                        hit = true
                    end
                    if hit and mpi then
                        matched_item = it
                        matched_idx = ti
                        matched_name = nm
                        break
                    end
                end
            end
            if matched_item then break end
        end
        if not matched_item then
            return {
                ok = false,
                error = 'No matching TimelineItem found for clip_name=' .. clip_name .. ' current_path=' .. current_path,
            }
        end
        local mpi = matched_item:GetMediaPoolItem()
        local allow_shared = (args.allow_shared_replace == true)
        if not allow_shared then
            local matched_fp = ''
            if mpi and mpi.GetClipProperty then
                matched_fp = tostring(mpi:GetClipProperty('File Path') or ''):lower():gsub('\\', '/')
            end
            local base_name = matched_fp:match('([^/]+)$') or matched_fp
            local lower_name = tostring(matched_name or ''):lower()
            local shared_keywords = { 'avatar', 'host', 'chapter_bar', 'bg' }
            local hit_kw = nil
            for k = 1, #shared_keywords do
                local kw = shared_keywords[k]
                if lower_name:find(kw, 1, true) or base_name:find(kw, 1, true) then
                    hit_kw = kw
                    break
                end
            end
            local ref_count = 0
            for ti = 1, t_count do
                local items = tl:GetItemListInTrack(track_type, ti) or {}
                for j = 1, #items do
                    local it = items[j]
                    local nm = (it.GetName and it:GetName()) or ''
                    local it_mpi = (it.GetMediaPoolItem and it:GetMediaPoolItem()) or nil
                    local fp = ''
                    if it_mpi and it_mpi.GetClipProperty then
                        fp = tostring(it_mpi:GetClipProperty('File Path') or ''):lower():gsub('\\', '/')
                    end
                    if (matched_fp ~= '' and fp == matched_fp) or (matched_fp == '' and nm == matched_name) then
                        ref_count = ref_count + 1
                    end
                end
            end
            if hit_kw or ref_count > 1 then
                local reason = hit_kw and ('keyword=' .. hit_kw) or ('ref_count=' .. tostring(ref_count))
                return {
                    ok = false,
                    blocked = true,
                    shared_asset = true,
                    matched_keyword = hit_kw,
                    ref_count = ref_count,
                    clip_name = matched_name,
                    timeline = tl:GetName(),
                    error = 'Refusing replace_clip on shared asset (' .. reason .. '). Save an independent copy or pass allow_shared_replace=true.',
                }
            end
        end
        local ok_rep = (mpi and mpi.ReplaceClip and mpi:ReplaceClip(new_path)) == true
        return {
            ok = ok_rep,
            replaced = ok_rep,
            clip_name = matched_name,
            track_type = track_type,
            track_index = matched_idx,
            new_path = new_path,
            timeline = tl:GetName(),
        }
    end

    if cmd == 'save_project' then
        local ok_save = pm:SaveProject()
        local st = get_state_summary(res)
        return {
            ok = (ok_save == true),
            project = st.project,
        }
    end

    return { ok = false, error = 'Unknown command: ' .. tostring(cmd) }
end

local function main()
    local res = get_resolve()
    if not res then
        print('[citeline-resolve-bridge] ERROR: Resolve scripting handle unavailable.')
        return
    end

    local bridge_dir = get_bridge_dir()
    local req_dir = join_path(bridge_dir, 'requests')
    local resp_dir = join_path(bridge_dir, 'responses')
    local hb_path = join_path(bridge_dir, 'heartbeat.json')
    local stop_flag = join_path(bridge_dir, 'stop.flag')

    mkdir_p(bridge_dir)
    mkdir_p(req_dir)
    mkdir_p(resp_dir)
    os.remove(stop_flag)

    print('[citeline-resolve-bridge] Running. IPC dir: ' .. bridge_dir)
    print('[citeline-resolve-bridge] Ready to accept MCP commands from Citeline.')

    local running = true
    local cached_project = nil
    local cached_timeline = nil
    local init_st = get_state_summary(res)
    cached_project = init_st.project
    cached_timeline = init_st.timeline

    while running do
        if file_exists(stop_flag) then
            os.remove(stop_flag)
            print('[citeline-resolve-bridge] Stop flag detected. Exiting.')
            break
        end

        write_atomic(hb_path, JSON.encode({
            ts = os.time(),
            bridge_version = '1.0',
            project = cached_project,
            timeline = cached_timeline,
        }))

        local files = list_json_files(req_dir)
        for i = 1, #files do
            local fname = files[i]
            local req_path = join_path(req_dir, fname)
            local raw = read_all(req_path)
            if raw and raw ~= '' then
                local req, dec_err = JSON.decode(raw)
                local resp
                if not req then
                    resp = { ok = false, error = 'JSON decode error: ' .. tostring(dec_err) }
                else
                    local ok_call, res_or_err = pcall(handle_command, res, req)
                    if ok_call then
                        resp = res_or_err
                        if resp and resp.project ~= nil then
                            cached_project = resp.project
                        end
                        if resp and resp.timeline ~= nil then
                            cached_timeline = resp.timeline
                        end
                    else
                        resp = { ok = false, error = tostring(res_or_err) }
                    end
                    if req.command == 'stop_bridge' then
                        running = false
                    end
                end
                local resp_id = (req and req.id) or fname:gsub('%.json$', '')
                local resp_path = join_path(resp_dir, tostring(resp_id) .. '.json')
                write_atomic(resp_path, JSON.encode(resp))
                os.remove(req_path)
                if not running then break end
            end
        end

        if running then
            sleep_sec(0.45)
        end
    end

    os.remove(hb_path)
    print('[citeline-resolve-bridge] Stopped cleanly.')
end

main()
